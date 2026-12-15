"""权威执行证据 (Execution Evidence) 的签发与验证。

信任边界
========

本模块把「普通数据结构校验」和「权威事实验证」严格分开：

* ``agenthub_orchestration.contracts`` 只做结构校验：字段类型、枚举、必填、
  redaction、usage 诚实性。它**不能**证明真实执行发生过。
* 本模块负责权威事实验证：一条 ``REAL_VERIFIED`` 声明只有在携带由宿主
  authority key (Ed25519) 签名、且 all-fields-bound 的 attestation 时才可信。

关键设计
========

1. **不建立第二套授权系统**：签名/验签复用已有
   ``agenthub_workers.host_trust`` / ``key_provider`` 的 authority key，
   与 owner lease / trust root 使用同一把 DPAPI/local-sealed 权威密钥。
   ``authority_key_id`` 必须与当前可信 trust manifest 一致。
2. **域分离**：签名 domain 固定为 ``AH-R17-EXECUTION-EVIDENCE-v1``，与
   LAUNCH_GRANT / LAUNCH_FACT / OUTCOME_FACT 等其它域隔离，防止签名交叉复用。
3. **all-fields-bound**：attestation body 绑定 task_id/plan_id/step_id/
   run_id/attempt_id/client_id、project_root、execution_tier、approval_epoch、
   结果 status、artifact 列表 (path+sha256+bytes) 与 request_digest。
   调用方无法在签名后修改任何受保护字段。
4. **TEST_ONLY 合成路径保留**：测试环境显式签发 synthetic attestation，
   verification 仍为 SYNTHETIC，``execution_verified`` 恒为 False。合成测试
   能力完整保留，但绝不能升级为 REAL_VERIFIED。
5. **fail-closed**：缺签名、错 key、错身份、跨项目、过期 epoch、缺 epoch
   (非 TEST_ONLY) 一律拒绝，reason_code 见下。

对外 API
========

* :func:`issue_execution_attestation` — 由宿主在受控执行后签发 (需要 trust)。
* :func:`verify_execution_attestation` — 由契约验证层调用，返回规范化声明或
  抛 :class:`ExecutionEvidenceError`。
* :func:`verification_from_attestation` — 把已验证的 attestation 转成
  ``verification`` 块；这是把 ``execution_verified=True`` 写入结果的唯一入口。
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agenthub_workers import host_trust
from agenthub_workers.key_provider import _import_broker_crypto

from .contracts import ContractValidationError

ATTESTATION_SCHEMA_V1 = "agenthub.execution-evidence/1"
ATTESTATION_SCHEMA = "agenthub.execution-evidence/2"
ATTESTATION_SCHEMAS = (ATTESTATION_SCHEMA_V1, ATTESTATION_SCHEMA)
SIGNING_DOMAIN_V1 = "AH-R17-EXECUTION-EVIDENCE-v1"
SIGNING_DOMAIN = "AH-R17-EXECUTION-EVIDENCE-v2"
SIGNATURE_FIELD = "signature"
IDENTITY_KEYS = (
    "task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id",
)
BODY_KEYS_V1 = (
    "schema", "identity", "project_root", "execution_tier", "approval_epoch",
    "result_status", "artifacts_digest", "issued_at",
)
# v2 adds the model and the execution channel; a token that cannot name them
# cannot back a REAL_VERIFIED result for a specific model/service.
BODY_KEYS = BODY_KEYS_V1 + ("model_id", "service_id")

EVIDENCE_REQUIRED = "EVIDENCE_REQUIRED"
EVIDENCE_SIGNATURE_INVALID = "EVIDENCE_SIGNATURE_INVALID"
EVIDENCE_KEY_MISMATCH = "EVIDENCE_KEY_MISMATCH"
EVIDENCE_IDENTITY_MISMATCH = "EVIDENCE_IDENTITY_MISMATCH"
EVIDENCE_PROJECT_MISMATCH = "EVIDENCE_PROJECT_MISMATCH"
EVIDENCE_EPOCH_REQUIRED = "EVIDENCE_EPOCH_REQUIRED"
EVIDENCE_EXPIRED = "EVIDENCE_EXPIRED"
EVIDENCE_ARTIFACT_MISMATCH = "EVIDENCE_ARTIFACT_MISMATCH"
EVIDENCE_SCHEME_INVALID = "EVIDENCE_SCHEME_INVALID"
EVIDENCE_MODEL_MISMATCH = "EVIDENCE_MODEL_MISMATCH"
EVIDENCE_CHANNEL_MISMATCH = "EVIDENCE_CHANNEL_MISMATCH"

# attestation 有效期上限（秒）；防止无限期复用旧证据。
MAX_ATTESTATION_AGE_SECONDS = 24 * 3600

# manifest 中记载的权威 key id 字段。
_AUTHORITY_KEY_ID_FIELD = "authority_key_id"
_TRUST_ROOT_DOMAIN = "AH-R17-TRUST-ROOT-v1"


class ExecutionEvidenceError(ContractValidationError):
    """权威事实验证失败，携带稳定 reason_code。"""

    def __init__(self, reason_code: str, detail: str):
        super().__init__(reason_code, detail)


def _canonical_body_bytes(body: dict[str, Any]) -> bytes:
    """与 launch_broker.canonical 一致的规范化 JSON (sort_keys + compact)。"""
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _signing_bytes(body: dict[str, Any]) -> bytes:
    domain = SIGNING_DOMAIN_V1 if body.get("schema") == ATTESTATION_SCHEMA_V1 else SIGNING_DOMAIN
    return domain.encode("ascii") + b"\x00" + _canonical_body_bytes(body)


def expected_body_keys(schema: Any) -> tuple[str, ...] | None:
    if schema == ATTESTATION_SCHEMA_V1:
        return BODY_KEYS_V1
    if schema == ATTESTATION_SCHEMA:
        return BODY_KEYS
    return None


def _b64url_encode(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    import base64
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _artifacts_digest(artifacts: list[dict[str, Any]] | None) -> str:
    """对产物证明列表生成稳定摘要：只取 path/sha256/bytes 三元组。"""
    rows: list[dict[str, Any]] = []
    for item in artifacts or []:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        sha = item.get("sha256")
        size = item.get("bytes")
        if isinstance(path, str) and path and isinstance(sha, str) and sha:
            rows.append({"path": path, "sha256": sha, "bytes": size})
    rows.sort(key=lambda r: (r["path"], r["sha256"]))
    raw = _canonical_body_bytes(rows)
    return hashlib.sha256(raw).hexdigest()


def _authority_signing_key() -> tuple[str, Any, dict[str, Any]]:
    """从当前可信宿主 manifest 加载 authority signing key。

    返回 ``(authority_key_id, signing_key_adapter, trust_doc)``。
    signing_key_adapter 暴露 ``sign(bytes) -> bytes`` 与 ``key_id``。
    """
    trust = host_trust.verify_host_trust(None)
    if not trust.get("ok"):
        raise ExecutionEvidenceError(
            EVIDENCE_KEY_MISMATCH,
            f"host trust not provisioned: {trust.get('code') or trust.get('detail')}",
        )
    kp_kind = str(trust.get("key_provider_kind") or "")
    key_dir = Path(str(trust["key_dir"]))
    from agenthub_workers import key_provider as kp

    provider = kp.key_provider_for_kind(kp_kind, key_dir)
    auth_key = provider.load_signing_key("authority", str(trust["host_instance_id"]))
    expected_id = str(trust.get(_AUTHORITY_KEY_ID_FIELD) or "")
    if auth_key.key_id != expected_id:
        raise ExecutionEvidenceError(
            EVIDENCE_KEY_MISMATCH, "authority key id mismatch with trust manifest"
        )
    # key_provider 的 SigningKey 只暴露 private_bytes，通过底层 Ed25519 原语签名。
    _PublicKey, SigningKey = _import_broker_crypto()
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if isinstance(auth_key, SigningKey):
        signing = auth_key
    else:
        # 兼容不同 key provider 实现：统一用 private_bytes 重建。
        signing = SigningKey.from_hex(
            auth_key.private_bytes.hex(),
            mode=getattr(auth_key, "mode", "LOCAL_TRUSTED_OWNER"),
        )

    class _Adapter:
        key_id = signing.key_id

        @staticmethod
        def sign(message: bytes) -> bytes:
            return Ed25519PrivateKey.from_private_bytes(signing.private_bytes).sign(message)

    return expected_id, _Adapter, trust


# 合成测试注入点：设置为 (key_id, public_key_adapter) 后，跳过真实 trust manifest。
# 仅用于 TEST_ONLY 合成测试，生产代码不得设置。
_TEST_PUBLIC_KEYS: list[tuple[str, Any]] | None = None


def public_key_adapter(signing_key: Any) -> Any:
    """把合成签名密钥转成带 ``key_id`` / ``verify`` 的公钥适配器。"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    pub_bytes = signing_key.public_key.public_bytes
    key_id = getattr(signing_key, "key_id", "synthetic")

    class _Adapter:
        def __init__(self):
            self.key_id = key_id
            self.public_bytes = pub_bytes

        @staticmethod
        def verify(message: bytes, signature: bytes) -> bool:
            try:
                Ed25519PublicKey.from_public_bytes(pub_bytes).verify(signature, message)
                return True
            except Exception:
                return False

    return _Adapter()


def _set_test_public_keys(keys: list[tuple[str, Any]] | None) -> None:
    """仅供合成测试注入权威公钥；设置 None 恢复生产 trust manifest 路径。"""
    global _TEST_PUBLIC_KEYS
    _TEST_PUBLIC_KEYS = keys


def _authority_public_keys() -> list[tuple[str, Any]]:
    """返回所有当前可信 authority public key (key_id, verify_adapter)。

    验证端允许 key rotate：只要求签名 key id 出现在当前 trust manifest 中。
    """
    if _TEST_PUBLIC_KEYS is not None:
        return list(_TEST_PUBLIC_KEYS)
    trust = host_trust.verify_host_trust(None)
    if not trust.get("ok"):
        raise ExecutionEvidenceError(
            EVIDENCE_KEY_MISMATCH,
            f"host trust not provisioned: {trust.get('code') or trust.get('detail')}",
        )
    kp_kind = str(trust.get("key_provider_kind") or "")
    key_dir = Path(str(trust["key_dir"]))
    from agenthub_workers import key_provider as kp

    provider = kp.key_provider_for_kind(kp_kind, key_dir)
    pub = provider.load_public_key("authority")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    class _Adapter:
        key_id = pub.key_id

        @staticmethod
        def verify(message: bytes, signature: bytes) -> bool:
            try:
                Ed25519PublicKey.from_public_bytes(pub.public_bytes).verify(signature, message)
                return True
            except Exception:
                return False

    return [(str(pub.key_id), _Adapter)]


def issue_execution_attestation(
    *,
    identity: dict[str, Any],
    project_root: str | Path,
    execution_tier: str,
    approval_epoch: str | None,
    result_status: str,
    artifacts: list[dict[str, Any]] | None = None,
    model_id: str | None = None,
    service_id: str | None = None,
    trust: dict[str, Any] | None = None,
    signing_key: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """由宿主在受控执行后签发 attestation。

    这是生成可信 REAL_VERIFIED 证据的**唯一**生产入口。调用方必须能访问
    trust 或显式注入 signing_key（仅用于合成测试）。签名覆盖全部 body 字段。
    """
    ident = {k: identity.get(k) for k in IDENTITY_KEYS}
    if any(not isinstance(v, str) or not v for v in ident.values()):
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "identity fields required for attestation")
    if execution_tier == "TEST_ONLY" and not approval_epoch:
        approval_epoch = "synthetic"
    if execution_tier != "TEST_ONLY" and (not isinstance(approval_epoch, str) or not approval_epoch.strip()):
        raise ExecutionEvidenceError(EVIDENCE_EPOCH_REQUIRED, "non-test attestation requires approval_epoch")
    # ``model_id`` / ``service_id`` are optional at this layer but a v2 token
    # that records them can only back a result for the same model/channel; the
    # runtime always supplies both.  A token issued without them cannot be used
    # to verify a model-bound result (contract rejects the downgrade).
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    body: dict[str, Any] = {
        "schema": ATTESTATION_SCHEMA,
        "identity": ident,
        "project_root": str(Path(project_root).resolve()),
        "execution_tier": execution_tier,
        "approval_epoch": approval_epoch,
        "result_status": result_status,
        "artifacts_digest": _artifacts_digest(artifacts),
        "issued_at": ts.isoformat().replace("+00:00", "Z"),
        "model_id": model_id,
        "service_id": service_id,
    }
    if signing_key is None:
        key_id, adapter, _ = _authority_signing_key()
    else:
        key_id = getattr(signing_key, "key_id", "synthetic")
        if hasattr(signing_key, "sign"):
            adapter = signing_key
        else:
            # 合成测试可注入 launch_broker.SigningKey（只暴露 _sign/private_bytes）。
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

            class _InjectedSigner:
                @staticmethod
                def sign(message: bytes) -> bytes:
                    if hasattr(signing_key, "_sign"):
                        return signing_key._sign(message)
                    return Ed25519PrivateKey.from_private_bytes(
                        signing_key.private_bytes
                    ).sign(message)

            adapter = _InjectedSigner
    signed = dict(body)
    signed["authority_key_id"] = key_id
    signed[SIGNATURE_FIELD] = _b64url_encode(adapter.sign(_signing_bytes(body)))
    return signed


def _parse_issued_at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def verify_execution_attestation(
    attestation: Any,
    *,
    identity: dict[str, Any],
    project_root: str | Path,
    approval_epoch: str | None,
    execution_tier: str,
    result_status: str,
    artifacts: list[dict[str, Any]] | None = None,
    model_id: str | None = None,
    service_id: str | None = None,
    now: datetime | None = None,
    trusted_key_ids: set[str] | None = None,
    public_key: Any | None = None,
    return_signed: bool = False,
) -> dict[str, Any]:
    """验证 attestation 的签名与全部绑定字段。

    成功返回规范化 body；失败抛 :class:`ExecutionEvidenceError`。
    ``trusted_key_ids`` / ``public_key`` 允许合成测试注入权威 key 模拟 rotate，
    生产路径始终从 host trust manifest 读取。
    """
    if not isinstance(attestation, dict):
        raise ExecutionEvidenceError(EVIDENCE_REQUIRED, "execution attestation missing")
    sig = attestation.get(SIGNATURE_FIELD)
    if not isinstance(sig, str) or not sig:
        raise ExecutionEvidenceError(EVIDENCE_SIGNATURE_INVALID, "signature missing")
    body = {k: v for k, v in attestation.items() if k not in (SIGNATURE_FIELD, "authority_key_id")}
    keys = expected_body_keys(body.get("schema"))
    if keys is None or tuple(sorted(body)) != tuple(sorted(keys)):
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "attestation schema or fields invalid")

    # 身份与项目绑定：任何一处不等同即拒绝。
    att_ident = body.get("identity")
    if not isinstance(att_ident, dict) or any(att_ident.get(k) != identity.get(k) for k in IDENTITY_KEYS):
        raise ExecutionEvidenceError(EVIDENCE_IDENTITY_MISMATCH, "attestation identity mismatch")
    try:
        att_project = str(Path(str(body.get("project_root"))).resolve())
        req_project = str(Path(project_root).resolve())
    except (TypeError, ValueError):
        raise ExecutionEvidenceError(EVIDENCE_PROJECT_MISMATCH, "invalid project_root")
    if not hmac.compare_digest(att_project, req_project):
        raise ExecutionEvidenceError(EVIDENCE_PROJECT_MISMATCH, "cross-project attestation")
    if body.get("execution_tier") != execution_tier:
        raise ExecutionEvidenceError(EVIDENCE_IDENTITY_MISMATCH, "execution_tier mismatch")
    if execution_tier != "TEST_ONLY":
        if not isinstance(body.get("approval_epoch"), str) or not body["approval_epoch"].strip():
            raise ExecutionEvidenceError(EVIDENCE_EPOCH_REQUIRED, "attestation epoch missing")
        if not isinstance(approval_epoch, str) or not approval_epoch.strip():
            raise ExecutionEvidenceError(EVIDENCE_EPOCH_REQUIRED, "approval epoch missing")
        if not hmac.compare_digest(body["approval_epoch"], approval_epoch):
            raise ExecutionEvidenceError(EVIDENCE_EPOCH_REQUIRED, "approval epoch mismatch (stale approval)")
    if body.get("result_status") != result_status:
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "result_status mismatch")
    if body.get("artifacts_digest") != _artifacts_digest(artifacts):
        raise ExecutionEvidenceError(EVIDENCE_ARTIFACT_MISMATCH, "artifact set changed after attestation")
    if body.get("schema") == ATTESTATION_SCHEMA_V1 and (model_id is not None or service_id is not None):
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID,
                                     "v1 attestation cannot bind model/channel")
    if body.get("model_id") != model_id:
        raise ExecutionEvidenceError(EVIDENCE_MODEL_MISMATCH, "attestation model mismatch")
    if body.get("service_id") != service_id:
        raise ExecutionEvidenceError(EVIDENCE_CHANNEL_MISMATCH, "attestation channel mismatch")

    issued = _parse_issued_at(body.get("issued_at"))
    if issued is None:
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "issued_at invalid")
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age = (now_dt - issued).total_seconds()
    if age < 0 or age > MAX_ATTESTATION_AGE_SECONDS:
        raise ExecutionEvidenceError(EVIDENCE_EXPIRED, f"attestation outside validity window: {age:.0f}s")

    # 验证签名：仅信任当前 manifest 中的 authority key id。
    key_id = str(attestation.get("authority_key_id") or "")
    if public_key is None:
        candidates = _authority_public_keys()
        matched = [(kid, adapter) for kid, adapter in candidates if kid == key_id]
        if not matched:
            raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "untrusted authority key id")
        if trusted_key_ids is not None and key_id not in trusted_key_ids:
            raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "authority key not in trusted set")
        key_id, adapter = matched[0]
    else:
        # 合成注入公钥时同样校验 key id，防止伪造权威身份。
        expected_key_id = getattr(public_key, "key_id", None)
        if expected_key_id is not None and key_id != expected_key_id:
            raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "authority key id mismatch")
        adapter = public_key
    message = _signing_bytes(body)
    signature = _b64url_decode(sig)
    try:
        if hasattr(adapter, "verify_b64"):
            ok = adapter.verify_b64(message, sig)
        elif hasattr(adapter, "verify"):
            ok = adapter.verify(message, signature)
        else:
            # 注入对象只有 public_bytes（如 launch_broker.PublicKey 的投影）。
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

            Ed25519PublicKey.from_public_bytes(adapter.public_bytes).verify(signature, message)
            ok = True
    except Exception:
        ok = False
    if not ok:
        raise ExecutionEvidenceError(EVIDENCE_SIGNATURE_INVALID, "Ed25519 signature verification failed")
    if return_signed:
        # 返回含签名的完整对象，供 verification_from_attestation 自包含复验，
        # 防止调用方截取 body 后绕过绑定上下文。
        signed = dict(copy.deepcopy(body))
        signed["authority_key_id"] = key_id
        signed[SIGNATURE_FIELD] = sig
        return signed
    return copy.deepcopy(body)


def verification_from_attestation(
    attestation: dict[str, Any],
    *,
    public_key: Any | None = None,
    trusted_key_ids: set[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """把**签名且已通过绑定验签**的 attestation 转成 verification 块。

    这是写入 REAL_VERIFIED 的唯一入口。它内部对签名做自包含复验
    （body 内字段彼此绑定 + 签名有效 + 有效期 + 权威 key id 可信），
    因此调用方无法截取无签名的 body 伪造权威事实。
    身份/project/epoch 的绑定由 ``verify_execution_attestation(..., return_signed=True)``
    在生成该 token 时完成；此处复验签名与时效。
    """
    if not isinstance(attestation, dict):
        raise ExecutionEvidenceError(EVIDENCE_REQUIRED, "signed attestation required")
    sig = attestation.get(SIGNATURE_FIELD)
    if not isinstance(sig, str) or not sig:
        raise ExecutionEvidenceError(EVIDENCE_SIGNATURE_INVALID, "signature missing")
    body = {k: v for k, v in attestation.items() if k not in (SIGNATURE_FIELD, "authority_key_id")}
    keys = expected_body_keys(body.get("schema"))
    if keys is None or tuple(sorted(body)) != tuple(sorted(keys)):
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "attestation schema or fields invalid")
    key_id = str(attestation.get("authority_key_id") or "")
    issued = _parse_issued_at(body.get("issued_at"))
    if issued is None:
        raise ExecutionEvidenceError(EVIDENCE_SCHEME_INVALID, "issued_at invalid")
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age = (now_dt - issued).total_seconds()
    if age < 0 or age > MAX_ATTESTATION_AGE_SECONDS:
        raise ExecutionEvidenceError(EVIDENCE_EXPIRED, f"attestation outside validity window: {age:.0f}s")

    message = _signing_bytes(body)
    signature = _b64url_decode(sig)
    try:
        if public_key is not None:
            expected_key_id = getattr(public_key, "key_id", None)
            if expected_key_id is not None and key_id != expected_key_id:
                raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "authority key id mismatch")
            if hasattr(public_key, "verify_b64"):
                ok = public_key.verify_b64(message, sig)
            elif hasattr(public_key, "verify"):
                ok = public_key.verify(message, signature)
            else:
                from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

                Ed25519PublicKey.from_public_bytes(public_key.public_bytes).verify(signature, message)
                ok = True
        else:
            candidates = _authority_public_keys()
            matched = [(kid, adapter) for kid, adapter in candidates if kid == key_id]
            if not matched:
                raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "untrusted authority key id")
            if trusted_key_ids is not None and key_id not in trusted_key_ids:
                raise ExecutionEvidenceError(EVIDENCE_KEY_MISMATCH, "authority key not in trusted set")
            ok = matched[0][1].verify(message, signature)
    except ExecutionEvidenceError:
        raise
    except Exception:
        ok = False
    if not ok:
        raise ExecutionEvidenceError(EVIDENCE_SIGNATURE_INVALID, "Ed25519 signature verification failed")
    return {
        "execution_verified": True,
        "auto_executable": True,
        "production_eligible": False,
        "evidence_tier": "REAL_VERIFIED",
    }


__all__ = [
    "ATTESTATION_SCHEMA",
    "ATTESTATION_SCHEMA_V1",
    "ATTESTATION_SCHEMAS",
    "BODY_KEYS",
    "BODY_KEYS_V1",
    "IDENTITY_KEYS",
    "SIGNING_DOMAIN",
    "SIGNING_DOMAIN_V1",
    "ExecutionEvidenceError",
    "EVIDENCE_REQUIRED",
    "EVIDENCE_SIGNATURE_INVALID",
    "EVIDENCE_KEY_MISMATCH",
    "EVIDENCE_IDENTITY_MISMATCH",
    "EVIDENCE_PROJECT_MISMATCH",
    "EVIDENCE_EPOCH_REQUIRED",
    "EVIDENCE_EXPIRED",
    "EVIDENCE_ARTIFACT_MISMATCH",
    "EVIDENCE_SCHEME_INVALID",
    "EVIDENCE_MODEL_MISMATCH",
    "EVIDENCE_CHANNEL_MISMATCH",
    "expected_body_keys",
    "issue_execution_attestation",
    "verify_execution_attestation",
    "verification_from_attestation",
]
