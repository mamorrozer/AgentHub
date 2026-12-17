"""Install the shared local skill without replacing unrelated user changes."""
from pathlib import Path
import argparse
import hashlib
import json

SOURCE = Path(__file__).resolve().parents[1] / "skills/agenthub"
CLIENTS = (".agents/skills", ".gemini/config/skills", ".gemini/skills", ".claude/skills",
           ".config/opencode/skills", ".workbuddy/skills", ".dsh/skills", ".cursor/skills")
PREVIOUS = "2e4c5dde201c25625637953b50044afe236926694f154d8c3d05faa1138e6287"


def render(name, launcher=None):
    data = (SOURCE/name).read_bytes()
    if launcher is None:
        return data
    launcher = Path(launcher).resolve(strict=True)
    if not launcher.is_file() or launcher.name.lower() != "ah.cmd":
        raise ValueError("expected a local AH.cmd launcher")
    path = launcher.as_posix()
    if not all(c.isalnum() or c in ":/._-" for c in path):
        path = "& '" + path.replace("'", "''") + "'"
    return data.replace(b"AH.cmd", path.encode("utf8"), 1 if name == "SKILL.md" else -1)


def install(home, launcher=None):
    state = home/".agenthub-lean"/"skill-install.json"
    last = json.loads(state.read_text(encoding="utf8")) if state.exists() else {}
    if launcher is None and last.get("launcher"):
        launcher = Path(last["launcher"])
    files = {n:render(n,launcher) for n in ("SKILL.md", "workers.md", "engineering.md")}
    targets = []
    for base in CLIENTS:
        parent = home/base
        if not parent.is_dir() and base != CLIENTS[0]:
            continue
        target = parent/"agenthub"
        targets.append(target)
        for name in ("SKILL.md", "workers.md", "engineering.md"):
            dest = target/name
            if dest.exists() and dest.read_bytes() not in (files[name], (SOURCE/name).read_bytes()):
                previous = hashlib.sha256(dest.read_bytes()).hexdigest()
                if previous == last.get("digests",{}).get(name):
                    continue
                if name == "workers.md" and previous == "ca0e8e13284faa1982641019491838f540890fb162fbf9bb9519332d71506e46":
                    continue
                if name == "engineering.md" and previous in (
                    "ec2d2e992de58888f45c70b00575ead807f6d7e2d02cee2bb3fca5cd505b590e",
                    "037c7ca7f69bbfae0b5c70a20a5c59e6cab44f27a01120874d0183b5c3226ce5",
                    "c86bd751e88ad14a974de648ff446942bd062911b7b0b2ff59f7305f0977ace8",
                    "450c0346d39d80996f5b1ab1a384b9aaa96a75ecf01b4823028c7b71889da6e1",
                    "6dd8109c1a46ab815fb31eaceaa916a48d85567949f284192ed5f4e3313e46fe",
                    "f455020d1459c2d1b6b1e86ae76466cf8f9c56ef52ffa16a396851ca945b2238",
                    "8ad6267a6da36513908b15bbb8697e4a056255bdab7a73e05011b26fb48ed662",
                ):
                    continue
                if name != "SKILL.md" or previous not in (
                    "68e607f1d3586e4ff0365c30b537af00f99bf86af88a0c44cf0609b2d18d117d",
                    "a547abdce600a5b5a62dd46f586b8172686a854d71ee20c1ea21ec60ccaa302c",
                    "c75c11bc8865341096ba61b9b383b5e711989ab50593e35f288d5c2885c48bf9",
                    "d1dd63a309e4cb75008d40c2754c74f0cd03204edac5fa447197603b59cd554e",
                    "e1338a58abf014a227e7bb2dbc351eb4ee64c45594a106b3a5a2e70c1fa8eb41",
                    "48a6dbd3bdb0a375aa620ec8f3fd38f2dfc467f99e04300f9695d13f9c5cfd36",
                    "32208011f7120e606beaeec193ed93983d66ff45c6de3a6b97785517e1baea9d",
                    "44e8708fee5472a708fd05e56834655eab10a8e3d4b0c601d8018241313652de",
                    "21050a302a08f6e7096bda20c4de1f839a2619b04599fbc4bf0b7429e50b12a1",
                    "310a8e6ee6a6f7b4f177e31eda60967ba93edc50b8cf8f43243b947f88ac5990",
                    "1800eae510cc0939d8f493edb8b28e09fc6ddffb54c66c6107d7bf1726421423",
                    "9f1a84c8dd1bcea59f8b3cd9e42a8434ed6806d8534dcd148cff85d20e262a10",
                    "5e809a9bbbc6e161a573e2aec92728725f242e22343b8df03d2336203a472f4c",
                    "bda359689fb49cb28729066562562fee89cfce89d4b6fb71cc66dc42b3d41805",
                    "e40a22328744001b5ae12a94e6838a54a9ccc6f1635773aaf634d1069490d6ff",
                    "735cca79023accf317865eaa5c514ce637b1a81356c4df93b295c0e872ce2eab",
                    "7d7c3ec11840c3325c79988c2ebfd0dd73cc1b727bf2681ffa64feec4230768c",
                    PREVIOUS, "8bc01907a060de26a779e708b4f400002712a65ca61c9ebd9830b3595c833ae4",
                    "cd56693808684b9105d02fc668d5eb20dcb84d7b54607a8f9095ab8b1e9d1fc5",
                ):
                    raise ValueError(f"preserved user changes in {dest}")
    # Check every destination before changing the first one.
    for target in targets:
        target.mkdir(parents=True, exist_ok=True)
        for name in ("SKILL.md", "workers.md", "engineering.md"):
            dest = target/name
            data = files[name]
            if not dest.exists() or dest.read_bytes() != data:
                dest.write_bytes(data)
            if dest.read_bytes() != data:
                raise OSError(dest)
        print(target)
    state.parent.mkdir(parents=True, exist_ok=True)
    record = dict(launcher=str(Path(launcher).resolve()) if launcher else None,
                  digests={name:hashlib.sha256(data).hexdigest() for name,data in files.items()})
    state.write_text(json.dumps(record,indent=2)+"\n",encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--launcher",type=Path,help="absolute path to local AH.cmd for Windows clients")
    install(Path.home(),parser.parse_args().launcher)
