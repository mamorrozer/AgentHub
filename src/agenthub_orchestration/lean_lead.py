"""Local presentation only. Keep the machine receipt and review requirements intact."""
import hashlib
import json
from pathlib import Path
import re


def _takeover(folder):
    """Offer only checked, worker-owned files, never a review key or automatic write."""
    job = json.loads((folder/"request.json").read_bytes())["job"]
    if job.get("mode")!="SINGLE" or job.get("scope") or job.get("managed"):
        return None
    state = json.loads((folder/"native.json").read_bytes())
    hashes = state.get("hashes", {})
    if not hashes or set(hashes)!=set(job["tasks"]):
        return None
    candidate = folder/"candidate"
    for name, expected in hashes.items():
        path = candidate/name
        if (not re.fullmatch(r"(?:src|tests|include)/(?:[\w-]+/)*[\w-]+\.(?:py|c|cpp|hpp|h)",name)
                or path.resolve()!=path or hashlib.sha256(path.read_bytes()).hexdigest()!=expected):
            return None
    return dict(unapproved_files=list(hashes),folder=str(candidate),action="review and repair locally, rerun all checks")


def render(report, root=None):
    run=report.get("run","")
    if not re.fullmatch(r"run-[\w-]+",run):
        return json.dumps(report,ensure_ascii=False)
    folder=(root or Path.home()/".agenthub-lean")/run
    if report.get("status")=="FAILED":
        row=dict(report)
        try:
            hint=_takeover(folder)
        except (KeyError,ValueError,OSError,TypeError):
            hint=None
        if hint:
            row["takeover"]=hint
        return json.dumps(row,ensure_ascii=False)
    if (report.get("status")!="CHECK_EXIT_ZERO" or not report.get("patches_verified")
            or report.get("mode")!="SINGLE" or report.get("fix_proof")!="ASSERTION_TO_PASS"
            or not report.get("review_id") or report.get("ctest")):
        return json.dumps(report,ensure_ascii=False)
    # Only display a freshly reverified receipt. Full diffs are never abbreviated.
    from .lean_submit import receipt
    try:
        patch=(folder/"review.patch").read_bytes().decode("utf8")
        checked=receipt(folder,json.loads((folder/"summary.json").read_bytes()),review_text=patch)
        if checked!=report:
            raise ValueError("stale receipt")
    except (ValueError,KeyError,TypeError,OSError,RuntimeError):
        return json.dumps(dict(run=run,status="BLOCKED",reason="recheck receipt and artifacts"))
    keys=("run","review_id","review_scope","final_review","repairs","fix_proof","tests",
          "matched_failures","new_test_lines","skipped","status","passed_checks")
    header={k:checked[k] for k in keys if k in checked}
    test=checked.get("test_review",{})
    if checked.get("review_scope")=="focused" and test.get("snippet"):
        header["test_review"]={k:v for k,v in test.items() if k!="snippet"}
        patch=checked["production"]+"\nReported test excerpt:\n"+test["snippet"]
    elif len(patch)>(12000 if checked.get("passed_checks") else 7000):
        header["required_read"]=str(folder/"review.patch")
        patch=""
    else:
        header["test_line"]=test.get("reported_line")
        header["complete_review"]=True
    return json.dumps(header,ensure_ascii=False,separators=(",",":"))+"\n"+patch


def render_apply(row):
    """Short only on verified success. The full check is retained by handoff."""
    check = row.get("check", {})
    if (row.get("status") == "APPLIED" and check.get("status") == "PASS"
            and check.get("exit_code") == 0 and type(check.get("tests")) is int
            and check["tests"] > 0 and all(check.get(k) == 0 for k in ("errors","failures","skipped"))
            and check.get("sha256") and row.get("run") and row.get("review_id")):
        return f"APPLIED {row['run']} {row['review_id']} PASS {check['tests']} tests"
    return json.dumps(row, ensure_ascii=False, separators=(",",":"))
