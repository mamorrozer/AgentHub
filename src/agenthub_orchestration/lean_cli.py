"""Drain CLI pipes concurrently with bounded event storage and closed diagnostics."""
from collections import Counter
from contextvars import ContextVar
import json
import re
import subprocess
import sys
import threading
import time

from .lean_verify import _stop

# Set only for the lifetime of a charged invocation, never shared between tasks.
timing_sink = ContextVar("lean_cli_timing", default=None)
progress_sink = ContextVar("lean_cli_progress", default=None)
MARKS = ("created", "first_event", "first_assistant", "first_tool", "last_tool",
         "result", "exit_observed", "drained", "max_tool_gap")

MAX_LINE = 1024 * 1024
SUBTYPES = {"init","success","error_during_execution","error_max_turns",
            "error_max_budget_usd","error","failure","invalid_arguments"}
CODES = {"invalid_arguments","invalid_request","invalid_request_error","invalid_params",
         "model_not_found","permission_denied","authentication_error","unauthorized",
         "rate_limit_exceeded","timeout","internal_error","invalid_api_key","network_error"}
TOOLS = {"Bash","Read","Write","Edit","MultiEdit","Glob","Grep","TodoWrite","Task",
         "WebSearch","WebFetch","PowerShell","Shell","LS","ToolSearch"}


class NativeFailure(RuntimeError):
    def __init__(self, reason, diagnostics=None):
        self.diagnostics = diagnostics or {}
        detail = " "+json.dumps(diagnostics,separators=(",",":")) if diagnostics else ""
        super().__init__(reason+detail)


class NativeTimeout(NativeFailure):
    pass


class NativeAuth(NativeFailure):
    pass


class Events:
    def __init__(self, requested):
        self.requested=requested
        self.observed=None
        self.auth=False
        self.counts=Counter()
        self.result=None
        self.events=0
        self.subtype=None
        self.error=None
        self.oversize=False
        self.io_error=False

    def accept(self,line):
        try:
            row=json.loads(line)
        except (ValueError,UnicodeError,RecursionError):
            return
        if not isinstance(row,dict) or row.get("type") not in ("system","assistant","user","result","error","stream_event"):
            return
        self.events+=1
        kind=row["type"]
        if kind=="system" and row.get("subtype")=="init":
            self.observed=row.get("model")
        if kind in ("result","error") or row.get("is_error"):
            subtype=row.get("subtype")
            self.subtype=subtype if isinstance(subtype,str) and subtype in SUBTYPES else "other"
            err=row.get("error")
            if not err and isinstance(row.get("result"),dict):
                err=row["result"].get("error")
            if not err and isinstance(row.get("errors"),list):
                err=next((v for v in row["errors"] if isinstance(v,dict) and "code" in v),None)
            if isinstance(err,dict):
                code=err.get("code")
                self.error=code if isinstance(code,str) and code in CODES else "other"
            if self.requested:
                self.auth |= bool(re.search(r"authentication|not logged|login required|登录|认证失败",
                    str(row.get("errors",""))+str(row.get("result",""))+str(err),re.I))
        if kind=="assistant":
            message=row.get("message")
            parts=message.get("content") if isinstance(message,dict) else None
            if isinstance(parts,list):
                for part in parts:
                    if isinstance(part,dict) and part.get("type")=="tool_use":
                        name=part.get("name")
                        self.counts[name if isinstance(name,str) and name in TOOLS else "other"]+=1
        if kind=="result":
            self.result=row
        return kind

    def diagnostic(self,code):
        return dict(exit_code=code,events=self.events,subtype=self.subtype,error_code=self.error,
                    oversized=self.oversize)

    def finish(self,code):
        diag=self.diagnostic(code)
        if self.io_error or self.oversize:
            raise NativeFailure("native CLI stream incomplete",diag)
        result=self.result
        if code or not result or result.get("is_error") or result.get("subtype")!="success":
            if self.auth:
                raise NativeAuth("WorkBuddy native authentication required",diag)
            label="no events" if not self.events else "failed" if result else "missing result"
            raise NativeFailure("native CLI "+label,diag)
        if self.requested and self.observed!=self.requested:
            raise NativeFailure("native CLI model mismatch or missing model",diag)
        answer=result.get("result",{})
        value=answer.get("content","") if isinstance(answer,dict) else answer
        return str(value).strip(),dict(self.counts)


def summarize(stream,code,requested=None):
    state=Events(requested)
    for line in stream:
        state.accept(line)
    return state.finish(code)


def process(work,args,payload,timeout,requested=None):
    # Millisecond offsets from before Popen. Pipe reads can lag process exit.
    start=time.monotonic()
    marks={}
    progress = progress_sink.get()
    lock = threading.Lock()
    def mark(key):
        with lock:
            first = key not in marks
            now = round((time.monotonic()-start)*1000)
            if key == "last_tool" and not first:
                marks["max_tool_gap"] = max(marks.get("max_tool_gap", 0), now - marks[key])
            marks[key] = now
            if progress and first and key!="last_tool":
                try:
                    progress({k:marks.get(k) for k in MARKS})
                except OSError:
                    pass  # Telemetry must not break pipe draining or trigger a retry.
    try:
        return _process(work,args,payload,timeout,requested,mark)
    finally:
        sink=timing_sink.get()
        if sink is not None:
            sink.update({key:marks.get(key) for key in MARKS})


def _process(work,args,payload,timeout,requested,mark):
    state=Events(requested)
    proc=subprocess.Popen(args,cwd=work,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,start_new_session=sys.platform!="win32")
    deadline=time.monotonic()+timeout
    mark("created")

    def pump(pipe,kind):
        assistant_seen = tool_seen = False
        try:
            with pipe:
                if kind=="write":
                    pipe.write(payload)
                elif kind=="discard":
                    while pipe.read(65536):
                        pass
                else:
                    for line in iter(lambda:pipe.readline(MAX_LINE+1),b""):
                        if len(line)>MAX_LINE:
                            state.oversize=True
                        if not state.oversize:
                            before = state.events
                            count = sum(state.counts.values())
                            event = state.accept(line)
                            if not before and state.events:
                                mark("first_event")
                            if event == "assistant" and not assistant_seen:
                                mark("first_assistant")
                                assistant_seen = True
                            if sum(state.counts.values()) > count:
                                if not tool_seen:
                                    mark("first_tool")
                                    tool_seen = True
                                mark("last_tool")
                            if event == "result":
                                mark("result")
        except (OSError,ValueError,RecursionError):
            if kind!="write":
                state.io_error=True

    threads=[threading.Thread(target=pump,args=(pipe,kind),daemon=True)
             for pipe,kind in ((proc.stdout,"events"),(proc.stderr,"discard"),(proc.stdin,"write"))]
    for thread in threads:
        thread.start()
    try:
        proc.wait(timeout=max(0,deadline-time.monotonic()))
        mark("exit_observed")
    except subprocess.TimeoutExpired:
        _stop(proc)
        for thread in threads:
            thread.join(.5)
        raise NativeTimeout("native CLI timeout",state.diagnostic(proc.returncode)) from None
    for thread in threads:
        thread.join(max(0,deadline-time.monotonic()))
    if any(t.is_alive() for t in threads):
        raise NativeTimeout("native CLI drain timeout",state.diagnostic(proc.returncode))
    if not state.io_error:
        mark("drained")
    return state.finish(proc.returncode)
