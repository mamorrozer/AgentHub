"""DeepSeek Chat Completions model-only boundary. No network or credential access."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agenthub_ext import domestic_resources
from agenthub_orchestration.contracts import ContractValidationError


def _descriptor(service_id, model):
    rows = domestic_resources.to_e02_descriptors(domestic_resources.load())["resources"]
    for row in rows:
        if (row["descriptor_id"] == service_id and row["model_id"] == model
                and row["resource_id"] == "deepseek-official-api"
                and row["resource_class"] == "MODEL_SERVICE"
                and row["capabilities"]["file_edit"] is False
                and row["capabilities"]["shell"] is False):
            return row
    raise ContractValidationError("RESOURCE_NOT_READY", "unbound official API channel")


def chat_request(task, binding):
    """Build the text-only JSON mode request from the exact E06 channel."""
    target = task["target"]
    descriptor = _descriptor(binding["binding_key"], target["model_id"])
    if (target.get("service_id") != descriptor["descriptor_id"]
            or target["client_id"] != descriptor["client_id"]
            or binding["execution_class"] != "MODEL_ONLY"
            or binding["supports_agent_file_edit"] is not False
            or task["payload"].get("expected_artifacts")):
        raise ContractValidationError("MODEL_ONLY_FILE_EDIT_FORBIDDEN", "text-only binding required")
    return {"model": descriptor["model_id"], "stream": False, "max_tokens": 512,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": "Return one JSON object, e.g. {\"ok\":true}."},
                         {"role": "user", "content": task["payload"]["prompt"]}]}


class DeepSeekFixturePort:
    """Replay an in-memory host fixture only. Never selected by the product host."""

    def __init__(self, evidence_root, fixture):
        self.root = Path(evidence_root).resolve()
        self.fixture = fixture

    def execute(self, task, binding):
        if task["authority"]["execution_tier"] != "TEST_ONLY":
            raise ContractValidationError("PERMISSION_DENIED", "fixture requires TEST_ONLY")
        request = chat_request(task, binding)
        raw = self.fixture
        choice = raw["choices"][0]
        message = choice["message"]
        if raw.get("model") != request["model"]:
            raise ContractValidationError("MODEL_MISMATCH", "unexpected response model")
        if choice.get("finish_reason") != "stop" or message.get("tool_calls"):
            raise ContractValidationError("MODEL_ONLY_RESULT_INVALID", "incomplete or tool response")
        try:
            output = json.loads(message.get("content") or "")
        except (ValueError, TypeError):
            output = None
        if not isinstance(output, dict):
            raise ContractValidationError("MODEL_ONLY_RESULT_INVALID", "expected a JSON object")
        usage = raw.get("usage") or {}
        counts = {key: usage[key] for key in (
            "prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
            if type(usage.get(key)) is int and usage[key] >= 0}
        document = {"model": raw["model"], "usage": counts, "output": output, "test_only": True}
        data = json.dumps(document, sort_keys=True, ensure_ascii=False).encode("utf-8")
        path = self.root / (hashlib.sha256(task["identity"]["attempt_id"].encode()).hexdigest() + ".json")
        with path.open("xb") as stream:
            stream.write(data)
        return dict(schema="agenthub.model-only-result/1", status="RESULT_READY", reason_code="OK",
                    client_id=task["target"]["client_id"], requested_model=request["model"],
                    reported_model=raw["model"], test_only=True, model_requests=0,
                    http_requests_sent=0, structured_output=output, usage=counts,
                    artifacts=[dict(path=str(path), bytes=len(data), sha256=hashlib.sha256(data).hexdigest())])

