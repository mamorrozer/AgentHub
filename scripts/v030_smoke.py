# -*- coding: utf-8 -*-
"""v0.3.0 console API smoke test (external, no model call).

Uses only the local HTTP console: obtains the session cookie from ``/``,
reads the one-time state token from ``/api/l05/bootstrap`` and then queries all
eight views plus the N-series read-only endpoints.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import sys
import urllib.request

VIEWS = ["home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"]


def _open(url, opener):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with opener.open(req, timeout=20) as resp:
        return resp.status, resp.read()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8791")
    args = parser.parse_args(argv)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    _open(args.base + "/", opener)
    _, raw = _open(args.base + "/api/l05/bootstrap", opener)
    boot = json.loads(raw)
    token = ((boot.get("data") or {}).get("security") or {}).get("state_token")
    if not token:
        print("FAIL bootstrap has no state token: %s" % boot)
        return 2
    headers = {"X-L05-Token": token, "Accept": "application/json"}
    results = {}
    for view in VIEWS:
        req = urllib.request.Request(args.base + "/api/l05/" + view, headers=headers)
        try:
            with opener.open(req, timeout=30) as resp:
                body = json.loads(resp.read())
                doc = body.get("data") or body
        except Exception as exc:  # noqa: BLE001
            results[view] = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
            continue
        blocks = sorted((doc.get("blocks") or {}).keys())
        results[view] = {"ok": bool(body.get("ok")), "mode": doc.get("mode"),
                         "blocks": blocks,
                         "v030": [b for b in blocks if b.startswith("v030")]}
    for key in ("runtime", "clients", "tasks", "workflows", "cost"):
        req = urllib.request.Request(args.base + "/api/l05/v030/" + key, headers=headers)
        try:
            with opener.open(req, timeout=40) as resp:
                doc = json.loads(resp.read())
            results["api_" + key] = {"ok": bool(doc.get("ok")),
                                     "state": (doc.get("data") or {}).get("state")}
        except Exception as exc:  # noqa: BLE001
            results["api_" + key] = {"ok": False,
                                     "error": "%s: %s" % (type(exc).__name__, exc)}
    print(json.dumps(results, ensure_ascii=False, indent=2))
    bad = [k for k, v in results.items() if not v.get("ok")]
    print("SMOKE: %s (%d checks, %d failed)" % ("FAIL" if bad else "PASS",
                                               len(results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
