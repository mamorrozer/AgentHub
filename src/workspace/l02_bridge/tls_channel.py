"""跨 VM 加密通道：TLS 1.2+ + SPKI 证书固定，叠加在 HMAC 之上。

分工：
- TLS：机密性 + 服务端身份（客户端固定公钥指纹，握手后、发请求前校验）；
- HMAC：认证 + 完整性 + 防重放 + capability scope（协议层，见 protocol.py）。

为什么不是“只加 SSH/WireGuard”：M02 要求跨 VM 不暴露明文桌面流量，
但又不引入额外守护进程；Guest 与 Host 都已有 Python stdlib，自带 ``ssl``，
所以用自签证书 + 固定指纹是最小依赖、可审计的方案。

注意：客户端采用 CERT_NONE + 手工 SPKI pin。它在发送任何 HMAC 请求之前
就比较指纹，指纹不符立即断开，因此主动 MITM 拿不到请求内容；被动窃听
由 TLS 加密阻断。验证码/密钥仍不会进入 URL。
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import json
import os
import socket
import ssl
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from agenthub_ws import protocol as P

PIN_SCHEMA = "l02.tls-pin/1"


class TlsError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__("%s: %s" % (code, message) if message else code)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 证书生成（只在 Host 的 Prepare 阶段调用）
# ---------------------------------------------------------------------------
def generate_self_signed(cert_path: str, key_path: str, *, common_name: str = "l02-guest",
                         ips: list[str] | None = None, dns: list[str] | None = None,
                         days: int = 825) -> dict:
    """生成 EC P-256 自签服务端证书。需要 host 侧 cryptography。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    ips = list(ips or ["127.0.0.1", "192.168.150.10"])
    dns = list(dns or ["l02-guest", "localhost"])
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(timezone.utc)
    san = []
    for value in dns:
        san.append(x509.DNSName(value))
    for value in ips:
        san.append(x509.IPAddress(ipaddress.ip_address(value)))
    cert = (x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=int(days)))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False,
                                         decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .sign(key, hashes.SHA256()))
    os.makedirs(os.path.dirname(os.path.abspath(cert_path)), exist_ok=True)
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    with open(cert_path, "wb") as handle:
        handle.write(cert_pem)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key_pem)
    pin = spki_sha256(cert_pem)
    doc = {"schema": PIN_SCHEMA, "common_name": common_name, "ips": ips, "dns": dns,
           "not_after": (now + timedelta(days=int(days))).isoformat(),
           "spki_sha256": pin, "cert_sha256": hashlib.sha256(cert_pem).hexdigest(),
           "cert": os.path.basename(cert_path), "key": os.path.basename(key_path)}
    with open(os.path.join(os.path.dirname(os.path.abspath(cert_path)), "l02-guest.pin.json"),
              "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False, indent=2)
    return doc


def spki_sha256(cert_pem: bytes) -> str:
    """SubjectPublicKeyInfo 的 SHA-256（hex），跨语言稳定的固定对象。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    cert = x509.load_pem_x509_certificate(cert_pem)
    der = cert.public_key().public_bytes(serialization.Encoding.DER,
                                         serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def spki_sha256_from_der(cert_der: bytes) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    cert = x509.load_der_x509_certificate(cert_der)
    der = cert.public_key().public_bytes(serialization.Encoding.DER,
                                         serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def load_pin(path_or_doc) -> str:
    if isinstance(path_or_doc, dict):
        return str(path_or_doc.get("spki_sha256") or "")
    with open(path_or_doc, "r", encoding="utf-8") as handle:
        doc = json.load(handle)
    return str(doc.get("spki_sha256") or "")


def server_context(cert_path: str, key_path: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
    context.load_cert_chain(cert_path, key_path)
    return context


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------
class PinnedHttpsClient:
    """与 GuestClient 同接口；HTTPS + SPKI pin + 同一套 HMAC 签名。"""

    def __init__(self, base_url: str, secret: bytes, capability: P.Capability,
                 timeout: float = 6.0, pin: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.cap = capability
        self.timeout = timeout
        self.pin = (pin or "").lower()
        if not self.pin:
            raise TlsError("E_PIN_MISSING", "SPKI pin is required for cross-VM transport")
        parsed = urlparse(self.base_url)
        if parsed.scheme != "https":
            raise TlsError("E_NOT_TLS", "cross-VM transport must be https")
        self.host = parsed.hostname or ""
        self.port = int(parsed.port or 443)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")

    def _connect(self) -> http.client.HTTPSConnection:
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout,
                                           context=self.context)
        conn.connect()
        sock = conn.sock
        try:
            der = sock.getpeercert(binary_form=True)
            if not der:
                raise TlsError("E_NO_PEER_CERT", "server presented no certificate")
            actual = spki_sha256_from_der(der)
            if actual.lower() != self.pin:
                raise TlsError("E_CERT_PIN_MISMATCH", "server SPKI pin mismatch")
        except Exception:
            try:
                sock.close()
            finally:
                conn.close()
            raise
        return conn

    def _request(self, method: str, path: str, body: bytes | None = None):
        body = body or b""
        headers = P.build_auth_headers(self.secret, method, path, body, self.cap)
        headers["Content-Type"] = "application/json"
        conn = self._connect()
        try:
            conn.request(method, path, body=(body if method != "GET" else None),
                         headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            ctype = resp.getheader("Content-Type", "")
        except (socket.timeout, ConnectionError, ssl.SSLError, OSError) as exc:
            raise TlsError("E_TLS_TRANSPORT", str(exc)[:160]) from exc
        finally:
            conn.close()
        if status != 200:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                payload = {"error_code": "E_HTTP_" + str(status)}
            raise HttpResponseError(status, payload)
        return raw, ctype

    def get_json(self, path: str) -> dict:
        raw, _ = self._request("GET", path)
        return json.loads(raw.decode("utf-8"))

    def post_json(self, path: str, payload: dict) -> dict:
        raw, _ = self._request("POST", path,
                               json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        return json.loads(raw.decode("utf-8"))

    def get_png(self, path: str = "/v1/screenshot") -> bytes:
        raw, ctype = self._request("GET", path)
        if "image/png" not in ctype:
            raise TlsError("E_BAD_CONTENT_TYPE", ctype)
        return raw


class HttpResponseError(Exception):
    def __init__(self, status: int, payload: dict):
        self.status = status
        self.payload = payload
        super().__init__("HTTP %d: %s" % (status, payload.get("error_code", "")))


# ---------------------------------------------------------------------------
# TLS 服务端混入
# ---------------------------------------------------------------------------
class TlsSocketMixin:
    """给 ThreadingHTTPServer 加 TLS；handshake 延后到工作线程，避免阻塞 accept。"""

    ssl_context = None

    def get_request(self):
        sock, addr = super().get_request()
        if self.ssl_context is None:
            return sock, addr
        try:
            sock = self.ssl_context.wrap_socket(sock, server_side=True,
                                                do_handshake_on_connect=False)
        except (ssl.SSLError, OSError):
            try:
                sock.close()
            finally:
                raise
        return sock, addr

    def handle_error(self, request, client_address):
        exc = os.sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def cert_display(cert_path: str) -> dict:
    """给面板/报告用的证书摘要，不含私钥。"""
    data = open(cert_path, "rb").read()
    from cryptography import x509
    cert = x509.load_pem_x509_certificate(data)
    return {"subject": cert.subject.rfc4514_string(),
            "issuer": cert.issuer.rfc4514_string(),
            "not_after": cert.not_valid_after_utc.isoformat(),
            "spki_sha256": spki_sha256(data),
            "cert_sha256": hashlib.sha256(data).hexdigest(),
            "san": [str(x) for x in cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value]}


def _tls_probe(host: str, port: int, pin: str, timeout: float = 3.0) -> dict:
    """只握手、不发请求：给 launcher 判断远端是否在线。"""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as sock:
                der = sock.getpeercert(binary_form=True)
                actual = spki_sha256_from_der(der)
                return {"reachable": True, "pin_match": actual.lower() == pin.lower(),
                        "spki_sha256": actual}
    except Exception as exc:
        return {"reachable": False, "error": type(exc).__name__ + ": " + str(exc)[:80]}
