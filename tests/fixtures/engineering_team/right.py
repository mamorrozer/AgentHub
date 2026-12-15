"""Migrate JSON top-level keys, retaining the values."""
import json


def run(context):
    work = context["assignment"]
    intent = json.loads(work["objective"])
    result = {}
    for name in work["paths"]:
        value = json.loads(context["files"][name])
        value[intent["new"]] = value.pop(intent["old"])
        result[name] = json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    return result
