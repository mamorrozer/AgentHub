"""Edit Python identifier tokens while retaining comments and literals."""
from io import StringIO
import json
import tokenize


def run(context):
    work = context["assignment"]
    intent = json.loads(work["objective"])
    result = {}
    for name in work["paths"]:
        source = context["files"][name]
        tokens = tokenize.generate_tokens(StringIO(source).readline)
        result[name] = tokenize.untokenize([
            t._replace(string=intent["new"])
            if t.type == tokenize.NAME and t.string == intent["old"] else t for t in tokens])
    return result
