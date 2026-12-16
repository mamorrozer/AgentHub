# -*- coding: utf-8 -*-
"""TEST_ONLY synthetic async worker.

This is a real child process in a real kill-on-close Job Object.  It performs
no network access and makes no model/provider request.  It exists to exercise
the durable submit -> supervisor -> launch -> artifact -> verify path with real
bytes and real termination evidence, not to stand in for a model.

Usage:
    python -I -S async_worker.py <request.json> <expected_self_sha256>
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

SCHEMA = "agenthub.async-unit-request/1"


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-%x" % os.getpid())
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
    os.replace(temporary, path)


def fail(request: dict, code: str, detail: str, exit_code: int = 3, *, mismatch=None) -> int:
    write_json(Path.cwd() / "result.json", {
        "schema": "agenthub.async-unit-result/1",
        "status": "FAILED",
        "reason_code": code,
        "detail": detail[:500],
        **({"review_failure": mismatch} if mismatch else {}),
        "job_id": request.get("job_id"),
        "run_id": request.get("run_id"),
        "attempt_id": request.get("attempt_id"),
        "unit_id": request.get("unit_id"),
        "artifacts": [],
        "usage": {"state": "MEASURED", "model_requests": 0,
                  "provider_requests": 0, "total_tokens": None},
        "execution_tier": "SYNTHETIC",
        "test_only": True,
    })
    return exit_code


def artifact_body(request: dict, rel: str) -> bytes:
    if rel.lower().endswith(".json"):
        return (json.dumps({
            "schema": "agenthub.synthetic-artifact/1",
            "job_id": request["job_id"],
            "unit_id": request["unit_id"],
            "artifact": rel,
            "prompt_sha256": sha256_text(request["prompt"]),
            "dependencies": request.get("dependencies") or [],
            "inputs": [{"path": item["path"], "sha256": item["sha256"]}
                       for item in request.get("inputs") or []],
            "test_only": True,
        }, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return (
        "AGENTHUB SYNTHETIC ARTIFACT\n"
        "job_id=%s\nunit_id=%s\nartifact=%s\nprompt=%s\n"
        "prompt_sha256=%s\ntest_only=true\n"
        % (request["job_id"], request["unit_id"], rel, request["prompt"],
           sha256_text(request["prompt"]))
    ).encode("utf-8")


def package_output(request: dict) -> bytes:
    """Pure file transformations. Never import or execute the submitted modules."""
    from io import BytesIO
    from zipfile import ZIP_STORED, ZipFile, ZipInfo

    sources = {}
    for item in request["inputs"]:
        data = (Path("inputs") / item["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("snapshot changed")
        sources[item["path"]] = data
    mode = request["mode"]
    if mode == "python_bundle":
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            for name, data in sorted(sources.items()):
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data)
        return stream.getvalue()
    if mode == "python_check":
        manifest = []
        for name, data in sorted(sources.items()):
            compile(data, name, "exec", dont_inherit=True)
            manifest.append({"path": name, "sha256": hashlib.sha256(data).hexdigest(),
                             "size": len(data)})
        return canonical(manifest).encode("utf-8")

    # The reviewer has its own input snapshot and validates both producers.
    directory = Path("dependencies")
    manifest = json.loads((directory / "check/manifest.json").read_bytes())
    expected = sorted(request["inputs"], key=lambda item: item["path"])
    if canonical(manifest) != canonical(expected):
        raise ValueError("manifest differs from approved inputs")
    path = directory / "bundle/sources.zip"
    with ZipFile(path) as archive:
        if archive.namelist() != sorted(sources):
            raise ValueError("unexpected archive members or order")
        for member in archive.infolist():
            original = sources[member.filename]
            if (member.compress_type != ZIP_STORED or member.file_size != len(original)
                    or archive.read(member) != original):
                raise ValueError("archive content mismatch")
            compile(original, member.filename, "exec", dont_inherit=True)
    return canonical({"schema": "agenthub.python-source-acceptance/1",
                      "test_only": True, "files": manifest,
                      "archive_sha256": sha256_file(path),
                      "checks": ["membership", "bytes", "sha256", "compile"],
                      "dependencies": request["dependencies"]}).encode("utf-8")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 64
    request_path = Path(argv[1])
    expected_self = argv[2]
    if not request_path.is_file():
        return 65
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 66
    if request.get("schema") != SCHEMA:
        return 67
    if sha256_file(Path(__file__).resolve()) != expected_self:
        return fail(request, "WORKER_SCRIPT_HASH_MISMATCH",
                    "worker script changed after admission", 68)

    cwd = Path.cwd()
    for item in request.get("inputs") or []:
        path = cwd / "inputs" / item["path"]
        if not path.is_file() or sha256_file(path) != item["sha256"]:
            return fail(request, "INPUT_HASH_MISMATCH",
                        "input missing or changed: %s" % item["path"], 69)

    for item in request.get("dependencies") or []:
        path = cwd / "dependencies" / item["name"]
        if (not path.is_file() or path.stat().st_size != item["size"]
                or sha256_file(path) != item["sha256"]):
            return fail(request, "DEPENDENCY_HASH_MISMATCH", item["name"], 69)
    mode = request.get("mode") or "ok"
    if mode == "sleep":
        time.sleep(max(0, int(request.get("sleep_ms") or 0)) / 1000.0)
    if mode == "tree":
        try:
            subprocess.Popen([sys.executable, "-I", "-S", "-c",
                              "import time;time.sleep(30)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass
        time.sleep(max(0, int(request.get("sleep_ms") or 0)) / 1000.0)
    if mode == "crash":
        os._exit(9)
    if mode == "fail":
        return fail(request, "SYNTHETIC_WORKER_FAILED", "requested failure mode", 3)

    generated = None
    if mode == "host_team":
        helper = Path(__file__).resolve().with_name("team_runner.py")
        spec = json.loads(request["prompt"])
        if spec["worker_sha256"] != expected_self or sha256_file(helper) != spec["runner_sha256"]:
            return fail(request, "TEAM_REJECTED", "host changed")
        sys.path.insert(0, str(helper.parent))
        import team_runner
        try:
            generated = team_runner.execute(request, cwd)
            if sorted(generated) != sorted(request["expected_artifacts"]):
                return fail(request, "TEAM_REJECTED", "artifact set mismatch")
        except team_runner.BusinessMismatch as exc:
            return fail(request, "TEAM_REJECTED", str(exc), mismatch=exc.evidence)
        except team_runner.Rejected as exc:
            return fail(request, "TEAM_REJECTED", str(exc))
        except Exception as exc:
            return fail(request, "TEAM_REJECTED", type(exc).__name__)
    if mode.startswith("repair_"):
        # -I -S excludes the working directory. Load only the pinned host module.
        helper = Path(__file__).resolve().with_name("repair_goal.py")
        fingerprints = [expected_self, sha256_file(helper)]
        if mode.startswith("repair_repo_"):
            fingerprints.extend(sha256_file(helper.with_name(name))
                                for name in ("repo_repair.py", "semantic_repair.py"))
        fingerprint = ":".join(fingerprints)
        if (not request["prompt"].endswith(f"[{fingerprint}]")
                or sha256_file(helper) != request.get("repair_sha256")):
            return fail(request, "REPAIR_SCRIPT_HASH_MISMATCH", "host module changed")
        sys.path.insert(0, str(helper.parent))
        import repair_goal
        try:
            if mode.startswith("repair_repo_"):
                import repo_repair
                generated = repo_repair.execute(request, cwd)
            else:
                generated = repair_goal.execute(request, cwd)
            if sorted(generated) != sorted(request["expected_artifacts"]):
                raise ValueError("artifact set mismatch")
        except (OSError, ValueError, SyntaxError, RecursionError) as exc:
            return fail(request, "REPAIR_REJECTED", str(exc))

    outputs = cwd / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    expected = list(request.get("expected_artifacts") or [])
    written = expected[:1] if mode == "partial" else expected
    artifacts = []
    for rel in written:
        target = outputs / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if generated is not None:
            payload = generated[rel]
        elif mode.startswith("python_"):
            try:
                payload = package_output(request)
            except (OSError, ValueError, SyntaxError, RecursionError) as exc:
                return fail(request, "PACKAGE_REJECTED", type(exc).__name__)
        else:
            payload = artifact_body(request, rel)
        target.write_bytes(payload)
        declared = hashlib.sha256(payload).hexdigest()
        if mode == "mismatch":
            declared = "0" * 64
        artifacts.append({
            "name": "%s/%s" % (request["unit_id"], rel),
            "rel_path": rel,
            "sha256": declared,
            "size": len(payload),
        })
    write_json(cwd / "result.json", {
        "schema": "agenthub.async-unit-result/1",
        "status": "COMPLETED",
        "run_id": request["run_id"],
        "attempt_id": request["attempt_id"],
        "dependencies": request.get("dependencies") or [],
        "reason_code": "OK",
        "job_id": request["job_id"],
        "unit_id": request["unit_id"],
        "artifacts": artifacts,
        "usage": {"state": "MEASURED", "model_requests": 0,
                  "provider_requests": 0, "total_tokens": None},
        "execution_tier": "SYNTHETIC",
        "test_only": True,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))