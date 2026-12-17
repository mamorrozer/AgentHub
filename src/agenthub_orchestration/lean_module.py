"""One bounded implementation request per feature, including tests and scoped edits."""
from . import lean_edit
from .lean_transport import OUTPUT_BYTES, TransportError


def excerpts(results, spans):
    visible = {}
    for name, text in results.items():
        if name in spans:
            before, _, after = spans[name]
            if not text.startswith(before) or not text.endswith(after):
                raise ValueError("outside edit range")
            text = text[len(before):len(text)-len(after)]
        visible[name] = text
    return visible


def parse_bundle(raw, targets, spans):
    if len(raw.encode("utf8")) > OUTPUT_BYTES:
        raise TransportError("truncated")
    body = {}
    active = None
    lines = []
    for line in raw.splitlines():
        if line.startswith("<<<FILE ") and line.endswith(">>>"):
            name = line[8:-3]
            if active or name not in targets or name in body:
                raise ValueError("unexpected module path")
            active = name
        elif line == lean_edit.END and active:
            data = "\n".join([lean_edit.FILE, *lines, lean_edit.END])
            parsed = (lean_edit.splice(data, spans[active]) if active in spans
                      else lean_edit.parse(data, None))
            body[active] = parsed["content"]
            active, lines = None, []
        elif active:
            lines.append(line)
        elif line.strip():
            raise ValueError("unexpected module text")
    if active:
        raise TransportError("truncated")
    if set(body) != set(targets):
        raise ValueError("incomplete module")
    return body


def implement(pool, goal, leader, plan, inputs, hidden, spans, results, targets, feedback, *, reserve=1):
    if any(name in inputs and name not in spans for name in plan):
        raise ValueError("module edits require explicit edit_ranges")
    context = {p: v for p, v in inputs.items() if p not in hidden and p not in plan}
    context.update({p: parts[1] for p, parts in spans.items()})
    context.update(excerpts(results, spans))
    request = dict(goal=goal, leader_plan=leader, tasks=plan, inputs=context,
                   path=targets[0], outputs=targets, feedback=feedback,
                   excerpts=sorted(spans), instruction=(
                       "Own the module. Infer the design from inputs. Include tests as requested. "
                       "Return only one block per path in outputs. For excerpts return the complete "
                       "replacement of ONLY the supplied excerpt, retaining all existing behavior. "
                       "No markdown or commentary. Literal format repeated for each output:\n"
                       "<<<FILE relative/path>>>\ncomplete code\n<<<END>>>"))
    return pool.ask("complex", request, lambda obj: set(obj) == set(targets),
                    parser=lambda raw: parse_bundle(raw, targets, spans), reserve=reserve)
