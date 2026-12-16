"""Text-only, one-attempt transports for the local economy worker."""
import http.client
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
import threading


OUTPUT_TOKENS = 4096
wb_ceiling = ContextVar("wb_ceiling", default=OUTPUT_TOKENS)
# Conservative byte guard for local text handling, independent of tokenizer.
OUTPUT_BYTES = 12288


_usage = threading.local()


def reset_usage():
    _usage.counts = {}


def last_usage():
    """Last provider-reported counts in this thread; absence is not zero."""
    return dict(getattr(_usage, "counts", {}))


def _record_usage(usage):
    if not isinstance(usage, dict):
        return
    for src, dst in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
        count = usage.get(src)
        if type(count) is int and count >= 0:
            _usage.counts[dst] = count


class TransportError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__("invalid: truncated" if code == "truncated" else code)


def check_refusal(text):
    if re.match(r"(?i)^\s*(?:sorry[,， ]+)?(?:I (?:cannot|can.t|won.t) (?:help|assist|comply)|(?:抱歉[，, ]*)?(?:我)?(?:无法|不能)(?:协助|提供|完成|帮助)|该请求违反)", text):
        raise TransportError("refused")


def _error(value):
    message = str(value).lower()
    if re.search(r"content[_ ]filter|safety[_ ]policy|policy[_ ]violation|content_policy|安全策略|内容违规",message):
        return TransportError("refused")
    if any(word in message for word in ("providermodelnotfounderror","model_not_found","model not found")):
        return TransportError("model_not_found")
    if re.search(r"\b429\b|quota|rate.limit|free usage limit|too many requests|限流|额度不足", message):
        return TransportError("429")
    if re.search(r"\b(401|403)\b|unauthorized|authentication|unauthenticated", message):
        return TransportError("auth")
    return TransportError("unavailable")


def _decode(body):
    reset_usage()
    text = body.decode("utf-8-sig").strip()
    stream = text.startswith(("data:", "event:", ":"))
    records = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")] if stream else [text]
    parts = []
    complete = False
    for record in records:
        if record == "[DONE]":
            complete = True
            break
        if not record:
            continue
        obj = json.loads(record)
        _record_usage(obj.get("usage"))
        if obj.get("error") or obj.get("code") not in (None, 0, 200):
            raise _error(obj)
        if not obj.get("choices"):
            continue
        choice = obj["choices"][0]
        reason = choice.get("finish_reason")
        if reason in ("content_filter","safety","blocked"):
            raise TransportError("refused")
        if reason in ("length", "max_tokens", "max_output_tokens"):
            raise TransportError("truncated")
        if reason and reason != "stop":
            raise TransportError("invalid")
        complete |= reason == "stop"
        message = choice.get("delta") or choice.get("message") or {}
        if message.get("refusal"):
            raise TransportError("refused")
        parts.append(message.get("content") or "")
    if stream and not complete:
        raise TransportError("truncated")
    return "".join(parts)


def _chat(channel, model, prompt, timeout, endpoint=None):
    # WB display labels may contain a free-tier annotation absent from /v1/models.
    if channel == "intl" and not endpoint and model in (
            "hy4flash-free (intl, free)", "deepseek-v4.1-flash (intl, free)"):
        model = model.removesuffix(" (intl, free)")
    # The proxy includes reasoning in max_tokens. Keep the final text byte cap.
    ceiling = wb_ceiling.get() if channel in ("cn","intl") and not endpoint else OUTPUT_TOKENS
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "stream": False, "max_tokens": ceiling}, ensure_ascii=False).encode()
    deadline = time.monotonic() + timeout
    headers = {"Content-Type": "application/json"}
    path = "/v1/chat/completions"
    if endpoint:
        parsed = urlsplit(endpoint["url"])
        path = parsed.path
        if "key_env" in endpoint:
            key = os.environ.get(endpoint["key_env"])
            if not key:
                raise TransportError("auth")
            headers["Authorization"] = "Bearer " + key
        client = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = client(parsed.hostname, parsed.port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection("127.0.0.1", {"cn": 8790, "intl": 8788}[channel], timeout=timeout)
    try:
        conn.request("POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            details = response.read(4096).decode("utf8","replace") if response.status in (400,403,422) else ""
            raise _error(str(response.status)+" "+details)
        raw = bytearray()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError("timeout")
            if conn.sock:
                conn.sock.settimeout(remaining)
            chunk = response.read1(65536)
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > 2 * 1024 * 1024:
                raise TransportError("invalid")
        return _decode(raw)
    finally:
        conn.close()


def _opencode(model, prompt, timeout):
    if not re.fullmatch(r"opencode/[a-z0-9.-]+-free", model):
        raise TransportError("invalid")
    exe = shutil.which("opencode")
    if not exe:
        raise TransportError("unavailable")
    if os.name == "nt" and not exe.lower().endswith(".exe"):
        exe = str(Path(exe).parent / "node_modules/opencode-ai/bin/opencode.exe")
    with tempfile.TemporaryDirectory() as root:
        work = Path(root) / "work"
        work.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
                "LOCALAPPDATA", "APPDATA", "HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}}
        for name in ("CONFIG", "DATA", "STATE", "CACHE"):
            env[f"XDG_{name}_HOME"] = str(Path(root) / name.lower())
        env.update(OPENCODE_DISABLE_PROJECT_CONFIG="1", OPENCODE_DISABLE_AUTOUPDATE="true",
                   OPENCODE_CONFIG_CONTENT=json.dumps({"permission": {"*": "deny"}, "mcp": {},
                                                       "plugin": [], "share": "disabled", "autoupdate": False}))
        proc = subprocess.run([exe, "--pure", "--print-logs", "--log-level", "ERROR",
                               "run", "--title", "AgentHub worker", "--format", "json", "--model", model],
                              input=prompt.encode(), cwd=work, env=env, capture_output=True, timeout=timeout)
    if proc.returncode:
        raise _error(proc.stdout + proc.stderr)
    parts = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get("type") == "error":
            raise _error(item)
        if item.get("type") == "step_finish" and item.get("part", {}).get("reason") == "length":
            raise TransportError("truncated")
        if item.get("type") == "text":
            parts.append(item["part"]["text"])
    return "".join(parts)


def send(channel, model, prompt, timeout, *, endpoint=None):
    """Return final text only. Never propagate provider responses on errors."""
    reset_usage()
    try:
        if channel == "opencode":
            text = _opencode(model, prompt, timeout)
        else:
            text = _chat(channel, model, prompt, timeout, endpoint)
        if len(text) < 512 and not text.lstrip().startswith(("{","<<<")) and re.search(
                r"quota exceeded|free usage limit|too many requests|额度不足|额度已用完|积分不足|请求过于频繁", text, re.I):
            raise TransportError("429")
        if not text.strip():
            raise TransportError("invalid")
        return text.strip()
    except (TimeoutError, subprocess.TimeoutExpired):
        raise TransportError("timeout") from None
    except (OSError, http.client.HTTPException):
        raise TransportError("unavailable") from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        raise TransportError("invalid") from None
