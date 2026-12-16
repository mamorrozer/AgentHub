"""Parse single-file worker edits against an immutable input snapshot."""
import json

from .lean_transport import OUTPUT_BYTES, TransportError


FILE, END = "<<<FILE>>>", "<<<END>>>"
SEARCH, MID, REPLACE = "<<<<<<< SEARCH", "=======", ">>>>>>> REPLACE"
MARKERS = {FILE, END, SEARCH, MID, REPLACE}


def instruction(original):
    if not original:
        return ("Return raw complete file only, with exact delimiter lines as shown. "
                "No markdown, JSON or tools. End with the last marker.\n"
                "<<<FILE>>>\nfile contents\n<<<END>>>")
    return ("Return only minimal plain text edits to the current file. No JSON, markdown or tools. "
            "Copy unique complete original lines exactly including indentation. "
            "Use additional unchanged context if ambiguous. Repeat this block for each "
            "non-overlapping edit. End the entire response with one <<<END>>> line.\n"
            "<<<<<<< SEARCH\noriginal lines\n=======\nreplacement lines\n>>>>>>> REPLACE\n<<<END>>>")


def _apply(lines, original):
    # Search original lines only. An earlier replacement cannot create a match.
    source = original.splitlines(keepends=True)
    text = [line.removesuffix("\n").removesuffix("\r") for line in source]
    changes = []
    index = 0
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        if lines[index] != SEARCH:
            raise ValueError("expected SEARCH")
        middle = lines.index(MID, index + 1)
        end = lines.index(REPLACE, middle + 1)
        old, new = lines[index + 1:middle], lines[middle + 1:end]
        if not any(s.strip() for s in old) or MARKERS.intersection(old + new):
            raise ValueError("invalid edit block")
        matches = [i for i, line in enumerate(text)
                   if line == old[0] and text[i:i + len(old)] == old]
        if len(matches) != 1:
            raise ValueError("SEARCH must match exactly once")
        start = matches[0]
        stop = start + len(old)
        newline = "\r\n" if source[start].endswith("\r\n") else "\n"
        suffix = newline if new and source[stop - 1].endswith("\n") else ""
        changes.append((start, stop, newline.join(new) + suffix))
        index = end + 1
    boundary = len(source)
    for start, stop, replacement in sorted(changes, reverse=True):
        if stop > boundary:
            raise ValueError("overlapping edits")
        source[start:stop] = [replacement]
        boundary = start
    return "".join(source)


def parse(raw, original):
    if len(raw.encode("utf8")) > OUTPUT_BYTES:
        raise TransportError("truncated")
    lines = raw.replace("\r\n", "\n").strip().split("\n")
    marker = SEARCH if original else FILE
    if marker not in lines:
        if original:
            raise ValueError("expected SEARCH")
        legacy = json.loads(raw)
        content = legacy.get("content") if isinstance(legacy, dict) else None
    else:
        start = lines.index(marker)
        if END not in lines:
            raise TransportError("truncated")
        stop = lines.index(END)
        if stop <= start or MARKERS.intersection(lines[:start] + lines[stop + 1:]):
            raise ValueError("unexpected delimiter")
        if original:
            content = _apply(lines[start:stop], original)
        else:
            body = lines[start + 1:stop]
            if MARKERS.intersection(body):
                raise ValueError("unexpected marker")
            content = "\n".join(body) + "\n"
    if not isinstance(content, str) or not content.strip() or "\x00" in content:
        raise ValueError("invalid file")
    return {"content": content}


def section(source, bounds):
    """Return immutable prefix, editable lines, immutable suffix."""
    if source is None or not isinstance(bounds, list) or len(bounds) != 2 or any(
            type(n) is not int for n in bounds):
        raise ValueError("edit range requires original and two line numbers")
    lines = source.splitlines(keepends=True)
    start, stop = bounds
    if not 1 <= start <= stop <= len(lines):
        raise ValueError("range outside file")
    return "".join(lines[:start-1]), "".join(lines[start-1:stop]), "".join(lines[stop:])


def splice(raw, parts):
    before, old, after = parts
    replacement = parse(raw, None)["content"].rstrip("\r\n")
    newline = "\r\n" if "\r\n" in old else "\n"
    replacement = newline.join(replacement.splitlines())
    if old.endswith("\n"):
        replacement += newline
    return {"content":before + replacement + after}
