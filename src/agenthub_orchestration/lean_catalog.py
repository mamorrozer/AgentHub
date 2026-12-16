"""User-wide worker catalog. Jobs can narrow a catalog, never define endpoints."""
import argparse
import json
import re
from urllib.parse import urlsplit

from agenthub_workers.storage import atomic_write_json, path_lock, read_json

ROLES = ("simple", "complex", "review", "plan")
DS = "deepseek-v4.1-flash"
BUILTINS = {
    "wb-cn-native": ("wb-cn", DS),
    "wb-intl-native": ("wb-intl", DS),
    "doubao-dsflash": ("doubao", "person-deepseek-v4-1-flash-261017"),
    "doubao-seed": ("doubao", "seed-2-2-preview"),
    "intl-flash": ("intl", "hy4flash-free"),
    "intl-deepseek": ("intl", DS),
    "cn-flash": ("cn", "hy4flash"),
    "cn-deepseek": ("cn", DS),
    "agy": ("agy", "auto"),
    "opencode": ("opencode", "opencode/deepseek-v4.1-flash-free"),
}


def validate(name, row):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,39}", name):
        raise ValueError("invalid worker id")
    if not isinstance(row, dict) or set(row) - {"model","url","key_env","priority","roles","enabled"}:
        raise ValueError("invalid worker settings")
    priority = row.get("priority", 50)
    if type(priority) is not int or not 0 <= priority <= 100 or type(row.get("enabled",True)) is not bool:
        raise ValueError("invalid priority or enabled flag")
    roles = row.get("roles", list(ROLES))
    if not isinstance(roles, list) or not roles or not set(roles) <= set(ROLES):
        raise ValueError("invalid roles")
    if name in BUILTINS:
        if {"model","url","key_env"}.intersection(row):
            raise ValueError("register a new id for a new endpoint")
        return
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,179}", row.get("model","")):
        raise ValueError("invalid model")
    if "key_env" in row and not re.fullmatch("AGENTHUB_WORKER_[A-Z0-9_]+", row["key_env"]):
        raise ValueError("use a dedicated AGENTHUB_WORKER_* variable name")
    url = row.get("url","")
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
            or parsed.port == 0 or not url.isascii() or any(ord(c)<=32 for c in url)
            or not parsed.path.endswith("/chat/completions")
            or not (parsed.scheme == "https" or parsed.scheme == "http" and
                    parsed.hostname in ("127.0.0.1","localhost","::1"))):
        raise ValueError("use full HTTPS or loopback chat/completions URL without credentials")


class Catalog:
    def __init__(self, path):
        data = read_json(path, {})
        if not isinstance(data, dict):
            raise ValueError("invalid workers.json")
        self.rows = {**dict.fromkeys(BUILTINS, {}), **data}
        for name, row in self.rows.items():
            validate(name, row)
        self.custom = {"ext-"+n:r for n,r in self.rows.items() if n not in BUILTINS}

    def name(self, pair):
        if pair[0].startswith("ext-"):
            return pair[0][4:]
        if pair[0] == "agy":
            return "agy"
        return next(n for n,v in BUILTINS.items() if pair == v)

    def candidates(self, role, pairs, allowed=None):
        pairs = list(pairs) + [(c,r["model"]) for c,r in self.custom.items()]
        def eligible(pair):
            name = self.name(pair)
            row = self.rows[name]
            return (row.get("enabled",True) and role in row.get("roles", ROLES)
                    and (allowed is None or name in allowed))
        return [p for p in pairs if eligible(p)]

    def rank(self, pairs, role, preference, discount, agy, *, schedule=None):
        def key(pair, degraded=False):
            name = self.name(pair)
            channel, model = pair
            if channel == "agy" and agy and agy != "auto":
                return (-1,0)
            tier = {"agy":70,"opencode":90}.get(channel, 30)
            sub = 0
            if preference != "history":
                if channel == ("intl" if preference == "free_first" else "cn"):
                    tier = 10
                if channel == "intl":
                    want_ds = role in ("complex","review","plan")
                    sub = int((model == DS) != want_ds)
                elif channel == "cn" and discount:
                    sub = int(model != DS)
            if degraded and tier <= 30:
                # Default routes move behind healthy peers, ahead of auto fallbacks.
                tier += 30
            return (self.rows[name].get("priority",tier),sub)
        if schedule is not None:
            return schedule.order(role, pairs, priority=key)
        return sorted(pairs,key=key)


def main(argv, root):
    p = argparse.ArgumentParser()
    p.add_argument("action",choices=["list","add","set","disable","enable","remove","reset"])
    p.add_argument("name",nargs="?")
    p.add_argument("--url")
    p.add_argument("--model")
    p.add_argument("--key-env")
    p.add_argument("--priority",type=int)
    p.add_argument("--roles",nargs="+",choices=ROLES)
    args = p.parse_args(argv)
    path = root / "workers.json"
    root.mkdir(parents=True,exist_ok=True)
    with path_lock(path):
        catalog = Catalog(path)
        name = args.name
        if args.action == "list":
            listing = {n:dict(model=BUILTINS[n][1] if n in BUILTINS else r["model"],
                              enabled=r.get("enabled",True),roles=r.get("roles",ROLES),
                              priority=r.get("priority","default")) for n,r in catalog.rows.items()}
            print(json.dumps(listing,separators=(",",":")))
            return 0
        if not name:
            p.error("worker id required")
        if (name in catalog.rows) == (args.action == "add"):
            p.error("unknown worker or duplicate id")
        data = read_json(path,{})
        fields = {k:v for k,v in vars(args).items() if k not in ("name","action") and v is not None}
        if fields and args.action not in ("add","set"):
            p.error("settings require add or set")
        row = dict(data.get(name,{}))
        if args.action in ("remove","reset"):
            if (name in BUILTINS) != (args.action=="reset"):
                p.error("disable/reset builtins; remove custom workers")
            data.pop(name,None)
        else:
            row.update(fields)
            if args.action in ("disable","enable"):
                row["enabled"] = args.action == "enable"
            try:
                validate(name,row)
            except ValueError as exc:
                p.error(str(exc))
            data[name] = row
        atomic_write_json(path,data)
    print(json.dumps(dict(worker=name,action=args.action,ok=True)))
    return 0
