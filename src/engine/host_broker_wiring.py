"""The single wiring entry that turns a Supervisor Port Profile into a port.

Two modes, no third and no fallback:

``local-test``
    Builds the TEST_ONLY local Broker profile (``_fixture_broker``). It requires
    ``AGENTHUB_DATA_ROOT_MODE=test``, an isolated absolute root and no
    ``AGENTHUB_DATA_DIR``. Evidence tier is ``LOCAL_PROCESS_ONLY``.

``production``
    Requires every pinned artifact a real deployment needs: CNG host key,
    authority and host trust catalogues, deployment security policy, canary
    scope and proof, replay journal with a production anchor, executable pins,
    an authority grant channel, an executor token provider and authenticated
    dispatch. This branch deploys none of those services, so it always reports
    the precise blocker set and refuses to produce a port. It never degrades to
    the local profile.

The supervisor prints the blocker set and exits non-zero; it does not start a
sweep, so a blocked host cannot look like an idle but healthy one.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

SCHEMA = "agenthub.supervisor-port-profile/1"
_MODES = ("local-test", "production")


class WiringBlocked(RuntimeError):
    def __init__(self, blockers):
        self.blockers = sorted(set(blockers))
        super().__init__("blocked: " + ", ".join(self.blockers))


def _profile_path(profile_path, root):
    if not profile_path:
        raise WiringBlocked(["PORT_PROFILE_REQUIRED"])
    path = Path(profile_path)
    if not path.is_absolute() or not path.is_file():
        raise WiringBlocked(["PORT_PROFILE_PATH_INVALID"])
    if root and not str(path.resolve()).lower().startswith(str(Path(root).resolve()).lower()):
        # A profile outside the isolated root could smuggle another host's pins.
        raise WiringBlocked(["PORT_PROFILE_OUTSIDE_TEST_ROOT"])
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise WiringBlocked(["PORT_PROFILE_UNREADABLE"])
    if type(profile) is not dict or profile.get("schema") != SCHEMA:
        raise WiringBlocked(["PORT_PROFILE_SCHEMA_INVALID"])
    if profile.get("mode") not in _MODES:
        raise WiringBlocked(["PORT_PROFILE_MODE_INVALID"])
    return profile, path


def _declared(profile, path, keys):
    """Blockers for absent or non-absolute declared artifacts."""
    blockers = []
    base = path.parent
    resolved = {}
    for key in keys:
        value = profile.get(key)
        if type(value) is not str or not value:
            blockers.append(key.upper() + "_NOT_PINNED")
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = (base / candidate)
        if not candidate.exists():
            blockers.append(key.upper() + "_MISSING")
            continue
        resolved[key] = candidate
    return blockers, resolved


def port_from_profile(profile_path, root):
    profile, path = _profile_path(profile_path, root)
    if profile.get("mode") == "local-test":
        return local_test_port(root, profile)
    return production_port(profile, path)


def local_test_port(root, profile=None, request_builder=None):
    if (os.name != "nt" or os.environ.get("AGENTHUB_DATA_ROOT_MODE") != "test"
            or not root or not Path(root).is_absolute()
            or os.environ.get("AGENTHUB_DATA_DIR")):
        raise WiringBlocked(["LOCAL_PROFILE_REQUIRES_ISOLATED_TEST_ROOT"])
    import sys
    import time
    import launch_port as ports
    import _fixture_broker as fixture
    from agenthub_host.broker import Deployment
    from agenthub_host.security_policy import (
        DeploymentSecurityPolicy, VerificationScope,
    )
    from agenthub_host.state import ReplayJournal

    base = Path(root) / "broker"
    work = base / "work"
    forbidden = base / "forbidden"
    for directory in (work, forbidden):
        directory.mkdir(parents=True, exist_ok=True)
    python_exe = os.path.abspath(sys._base_executable)
    executable_sha256 = fixture.sha256_file(python_exe)
    host_key = fixture.LocalKey.load_or_create(base / "host-key.pem", "host")
    authority = fixture.LocalKey.load_or_create(base / "authority-key.pem", "authority")
    digests = fixture.profile_digests(str(work), str(forbidden), executable_sha256)
    deployment = Deployment(
        host_instance="local-job-host", host_sid="S-1-5-21-100-200-300-1001",
        executor_sid="S-1-5-21-100-200-300-1002",
        service_name="AgentHubLocalSupervisor", profile_name="local-job",
    )
    policy = DeploymentSecurityPolicy(
        host_instance=deployment.host_instance, host_sid=deployment.host_sid,
        executor_sid=deployment.executor_sid, service_name=deployment.service_name,
        profile_name=deployment.profile_name, appcontainer_sid="S-1-15-2-1-1",
        workspace_roots=(str(work),), forbidden_canary_roots=(str(forbidden),),
        allowed_executable_sha256s=(executable_sha256,),
        pinned_host_key_fingerprints=(host_key.fingerprint,),
    )
    scope = VerificationScope(
        loopback_target="127.0.0.1:9", external_target="192.0.2.1:9",
        udp_target="127.0.0.1:19", **digests,
    )
    canary_proof = {"schema": "agenthub.local-canary/1", "profile": fixture._PROFILE,
                    "test_only": True,
                    "note": "synthetic proof; no canary probe was executed"}
    journal = ReplayJournal(str(base / "journal.sqlite3"))
    broker, host_catalogue = fixture.build_local_broker(
        root, deployment=deployment, policy=policy, scope=scope, host_key=host_key,
        authority=authority, journal=journal, executable_sha256=executable_sha256,
        canary_proof=canary_proof,
    )
    prompt_sha256 = fixture.digest({"prompt": "supervisor fixture", "test_only": True})
    manifest_sha256 = fixture.digest({"inputs": ["fixed-local-child"], "test_only": True})
    if request_builder is None:
        def build(scope_, spec):
            return fixture.request_for(
                scope_, spec, python_exe=python_exe, work_dir=str(work),
                deployment=deployment, prompt_sha256=prompt_sha256,
                input_manifest_sha256=manifest_sha256)
    else:
        def build(scope_, spec):
            return request_builder(scope_, spec, root=Path(root))
    port = ports.BrokerPort(
        broker, request_for=build,
        catalogue=host_catalogue, clock=lambda: int(time.time()),
        evidence_tier=ports.TIER_LOCAL_BROKER,
    )
    port.report = dict(
        schema=SCHEMA, mode="local-test", profile=fixture._PROFILE,
        qualification_id=fixture._QUALIFICATION_ID,
        evidence_tier=ports.TIER_LOCAL_BROKER,
        support_real_mode=bool(broker.supports_real_mode),
        isolation_backend=fixture._PROFILE, appcontainer=False,
        dedicated_principal=False, filesystem_boundary="NOT_VERIFIED",
        network_boundary="NOT_VERIFIED", journal=str(base / "journal.sqlite3"),
        provider_requests=0, model_requests=0, test_only=True,
    )
    return port


def production_port(profile, path):
    """Fail closed with the exact missing prerequisites. Never degrades."""
    blockers = []
    declared, resolved = _declared(profile, path, (
        "deployment", "security_policy", "verification_scope", "journal",
        "authority_catalogue", "host_catalogue", "canary_proof",
        "executable_pins",
    ))
    blockers.extend(declared)
    host_key_name = profile.get("host_key_name")
    if type(host_key_name) is not str or not host_key_name:
        blockers.append("HOST_KEY_NAME_NOT_PINNED")
    elif os.name == "nt":
        from agenthub_host.keys import CngKeyProvider, KeyProviderError
        try:
            CngKeyProvider.open(host_key_name, "host").close()
        except (KeyProviderError, ValueError):
            blockers.append("HOST_KEY_NOT_PROVISIONED")
    # Structural prerequisites that this branch does not deploy at all.  They
    # stay listed even when every file above is present, because a pinned
    # deployment without these cannot produce a trusted launch.
    blockers.extend([
        "AUTHORITY_GRANT_CHANNEL_NOT_DEPLOYED",
        "EXECUTOR_TOKEN_PROVIDER_NOT_DEPLOYED",
        "DISPATCH_CHANNEL_NOT_DEPLOYED",
        "CANARY_QUALIFICATION_NOT_EXECUTED",
        "SERVICE_IDENTITY_NOT_INSTALLED",
    ])
    if profile.get("journal") and "journal" in resolved:
        try:
            from agenthub_host.state import ReplayJournal
            if ReplayJournal(str(resolved["journal"])).production_anchored is not True:
                blockers.append("REPLAY_JOURNAL_NOT_PRODUCTION_ANCHORED")
        except Exception:
            blockers.append("REPLAY_JOURNAL_UNREADABLE")
    raise WiringBlocked(blockers)


def describe(port):
    report = getattr(port, "report", None)
    if report:
        return dict(report)
    return dict(schema=SCHEMA, mode="fixture", profile=getattr(port, "name", "unknown"),
                evidence_tier=getattr(port, "evidence_tier", "UNKNOWN"),
                appcontainer=False, dedicated_principal=False,
                filesystem_boundary="NOT_VERIFIED", network_boundary="NOT_VERIFIED",
                provider_requests=0, model_requests=0, test_only=True)