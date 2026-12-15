"""Probe the installed package's Worker MCP through its shipped .cmd wrapper."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(sys.argv[1])
PY = sys.argv[2]
DATA_ROOT = sys.argv[3]

env = dict(os.environ)
env["AGENTHUB_DATA_DIR"] = DATA_ROOT

proc = subprocess.Popen(["cmd", "/c", str(ROOT / "agenthub-mcp.cmd")], cwd=str(ROOT), env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8", errors="replace", bufsize=1)
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "d07-installed", "version": "1"}}}) + "\n")
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
proc.stdin.flush()
lines = []
deadline = time.time() + 60
while len(lines) < 2 and time.time() < deadline:
    line = proc.stdout.readline()
    if not line:
        break
    lines.append(json.loads(line))
proc.stdin.close()
try:
    proc.wait(timeout=10)
except subprocess.TimeoutExpired:
    proc.kill()
summary = {"server": lines[0]["result"].get("serverInfo") if lines else None,
           "protocol": lines[0]["result"].get("protocolVersion") if lines else None,
           "tool_count": len(lines[1]["result"]["tools"]) if len(lines) > 1 else None,
           "tools": sorted(t["name"] for t in lines[1]["result"]["tools"]) if len(lines) > 1 else []}
print(json.dumps(summary, ensure_ascii=False))