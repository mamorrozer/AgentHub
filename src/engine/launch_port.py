"""Authorized host launch port for the R17 execution supervisor.

Authority lives in the plan ledger: a live lease epoch, the claimed attempt and
one launch reservation.  This module turns exactly that authority into a real
operating-system process and back into a fact, and nothing else.

It keeps no durable state.  Every durable fact the supervisor relies on is
written to plan_store; every host fact stays in the Host Broker journal.  The
port is therefore a boundary, not a second supervisor or a second ledger.

Two implementations exist:

* ``FixturePort``  - the TEST_ONLY local gate used by B06 synthetic runs.
* ``BrokerPort``   - the real Host Broker lifecycle (prepare -> start -> poll /
  cancel), whose signed launch and outcome facts are verified against a pinned
  catalogue before the supervisor may treat them as evidence.

Contract for every port: ``prepare`` must return a process that has not been
started, is bound to a kill-on-close owner, and carries a measured identity.
``start`` must be a short local OS operation (resume thread / gate byte); a
port that needs a remote RPC may not be started while the ledger write lock is
held, so such a port must be added deliberately rather than silently.
"""
from __future__ import annotations

from hashlib import sha256
import json
import time

SCHEMA = "agenthub.supervisor-launch-port/1"

TIER_FIXTURE = "LOCAL_TEST_JOB"
TIER_LOCAL_BROKER = "LOCAL_PROCESS_ONLY"
TIER_BROKER = "HOST_BROKER_ISOLATED"

TERMINAL_STATES = frozenset(("SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT",
                             "NOT_STARTED", "UNKNOWN"))


class PortError(RuntimeError):
    """The port refused an operation; the code is the stable reason."""

    def __init__(self, code, detail=None):
        super().__init__(code if detail is None else "%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


class LaunchScope:
    """Immutable bindings one launch may never widen or rebind."""

    __slots__ = ("plan_id", "step_id", "run_id", "attempt_id", "fence_epoch")

    def __init__(self, plan_id, step_id, run_id, attempt_id, fence_epoch):
        self.plan_id = plan_id
        self.step_id = step_id
        self.run_id = run_id
        self.attempt_id = attempt_id
        self.fence_epoch = int(fence_epoch)

    def as_dict(self):
        return dict(plan_id=self.plan_id, step_id=self.step_id, run_id=self.run_id,
                    attempt_id=self.attempt_id, fence_epoch=self.fence_epoch)

    def __eq__(self, other):
        return isinstance(other, LaunchScope) and self.as_dict() == other.as_dict()

    def __hash__(self):
        return hash((self.plan_id, self.step_id, self.run_id, self.attempt_id,
                     self.fence_epoch))


class Prepared:
    """A not-yet-started process plus the identity the ledger must persist."""

    def __init__(self, scope, *, launch_id, pid, creation_ticks, observation,
                 control, source, tier, request_sha256=None, port_name=None):
        self.scope = scope
        self.launch_id = launch_id
        self.pid = int(pid)
        self.creation_ticks = str(creation_ticks)
        self.observation = dict(observation or {})
        self.control = control
        self.source = source
        self.tier = tier
        self.port_name = port_name
        self.request_sha256 = request_sha256
        self.started = False
        self.closed = False
        self.fact = None
        self.fact_sha256 = None
        self.fact_verified = None

    @property
    def identity(self):
        return dict(pid=self.pid, creation_ticks=self.creation_ticks)

    def record(self):
        """The exact launch record the plan ledger persists."""
        return dict(launch_id=self.launch_id, pid=self.pid,
                    creation_ticks=self.creation_ticks, source=self.source,
                    tier=self.tier, request_sha256=self.request_sha256)


class LaunchPort:
    name = "abstract"
    evidence_tier = "UNSPECIFIED"
    production = False
    # True when the host itself decides and journals the timeout, so the ledger
    # may not invent a TIMEOUT the host never recorded.
    enforces_timeout = False

    def prepare(self, scope, spec):
        raise NotImplementedError

    def start(self, prepared):
        raise NotImplementedError

    def poll(self, prepared):
        raise NotImplementedError

    def cancel(self, prepared, reason):
        raise NotImplementedError

    def reconcile(self, prepared):
        raise NotImplementedError

    def close(self, prepared):
        raise NotImplementedError

    def host_state(self, launch_id):
        """Read-only host view.  Never mutates another instance's launch."""
        return None

    def require(self, prepared):
        if not isinstance(prepared, Prepared) or prepared.control is None:
            raise PortError("NO_PREPARED_LAUNCH")
        if prepared.tier != self.evidence_tier:
            raise PortError("PORT_TIER_MISMATCH")
        return prepared


class FixturePort(LaunchPort):
    """TEST_ONLY: the B06 synthetic job gate, unchanged in behaviour."""

    name = "fixture"
    evidence_tier = TIER_FIXTURE
    production = False

    def __init__(self, job_factory=None):
        if job_factory is None:
            from _fixture_job import FixtureJob
            job_factory = lambda spec: FixtureJob(spec["delay_ms"], spec["mode"])
        self._job_factory = job_factory

    def prepare(self, scope, spec):
        try:
            job = self._job_factory(spec)
        except Exception as exc:
            refused = PortError("FIXTURE_PREPARE_REFUSED", type(exc).__name__)
            # FixtureJob closes its Job on any constructor failure, so nothing
            # can have started.
            refused.no_process_created = True
            raise refused from exc
        return Prepared(
            scope, launch_id="fixture-" + scope.run_id[:24], pid=job.child.pid,
            creation_ticks=job.identity["creation_ticks"], observation=job.identity,
            control=job, source="TEST_ONLY_JOB_GATE", tier=self.evidence_tier,
            port_name=self.name,
        )

    def start(self, prepared):
        job = self.require(prepared).control
        job.start()
        prepared.started = True
        return dict(state="RUNNING", pid=prepared.pid)

    def poll(self, prepared):
        job = self.require(prepared).control
        code = job.child.poll()
        active = job.active()
        if code is None:
            state = "RUNNING"
        elif active:
            state = "RUNNING"
        else:
            state = "EXITED"
        return dict(state=state, process_exited=code is not None,
                    active_processes=active, tree_empty=(code is not None and not active),
                    exit_code=code)

    def cancel(self, prepared, reason):
        job = self.require(prepared).control
        try:
            job.stop()
            empty = True
        except (TimeoutError, OSError):
            empty = False
        code = job.child.poll()
        return dict(state="CANCELLED" if empty else "UNKNOWN",
                    process_exited=code is not None, tree_empty=empty,
                    active_processes=job.active(), exit_code=code)

    def reconcile(self, prepared):
        self.require(prepared)
        return dict(state="UNKNOWN", reason_code="LOCAL_GATE_NOT_RECONCILABLE",
                    tree_empty=None, exit_code=None)

    def close(self, prepared):
        if not isinstance(prepared, Prepared) or prepared.closed:
            return
        prepared.closed = True
        if prepared.control is not None:
            try:
                prepared.control.close()
            except Exception:
                # Closing never rewrites the ledger; an unclean shutdown may
                # only ever produce UNKNOWN, never a success claim.
                pass


class BrokerPort(LaunchPort):
    """Real Host Broker lifecycle with verified launch and outcome facts.

    ``request_for(scope, spec)`` must return the complete Broker request bound
    to that scope; the port refuses a request that carries another plan, run or
    attempt.  ``catalogue`` is the caller-pinned Host trust snapshot: when it is
    absent the facts are still returned but explicitly unverified, and the
    supervisor treats an unverified launch as UNKNOWN instead of success.
    """

    name = "host-broker"
    evidence_tier = TIER_BROKER
    production = True
    enforces_timeout = True

    _PASS_THROUGH = {"RUNNING": "RUNNING", "CANCELLING": "RUNNING",
                     "PREPARED": "PREPARED", "SUCCEEDED": "SUCCEEDED",
                     "FAILED": "FAILED", "CANCELLED": "CANCELLED",
                     "TIMEOUT": "TIMEOUT", "UNKNOWN": "UNKNOWN",
                     "NOT_STARTED": "NOT_STARTED"}

    def __init__(self, broker, *, request_for, catalogue=None, clock=None,
                 evidence_tier=None):
        self.broker = broker
        self.service_instance = broker.service_instance
        self._request_for = request_for
        self._catalogue = catalogue
        self._clock = clock or (lambda: int(time.time()))
        if evidence_tier is not None:
            if evidence_tier not in (TIER_BROKER, TIER_LOCAL_BROKER):
                raise PortError("PORT_TIER_UNKNOWN")
            self.evidence_tier = evidence_tier
            self.production = evidence_tier == TIER_BROKER
        self._prepared = {}

    # -- lifecycle ---------------------------------------------------------
    def _owned(self, prepared):
        """A handle this instance prepared, for the scope it was prepared with."""
        if self._prepared.get(prepared.launch_id) is not prepared:
            raise PortError("STALE_EXECUTOR_REFUSED", "launch handle is not owned here")
        return prepared

    def prepare(self, scope, spec):
        request = self._request_for(scope, spec)
        self._assert_request_scope(request, scope)
        try:
            result = self.broker.prepare(request, service_instance=self.service_instance)
        except Exception as exc:
            refused = PortError("BROKER_PREPARE_REFUSED",
                                getattr(exc, "code", type(exc).__name__))
            # The broker validates the grant, deployment and doctor before it
            # creates anything, so a SecurityError there proves no process
            # exists.  Anything later (isolation/cleanup) stays unproven and
            # must go through lease expiry + quarantine instead.
            try:
                from agenthub_host.protocol import SecurityError
                refused.no_process_created = isinstance(exc, SecurityError)
            except ImportError:
                refused.no_process_created = False
            raise refused from exc
        observation = dict(result.get("observation") or {})
        pid, ticks = observation.get("pid"), observation.get("creation_ticks")
        if type(pid) is not int or pid <= 0 or ticks in (None, ""):
            self._release(result.get("launch_id"), "PREPARED_WITHOUT_IDENTITY")
            raise PortError("PREPARED_WITHOUT_IDENTITY")
        prepared = Prepared(
            scope, launch_id=result["launch_id"], pid=pid, creation_ticks=ticks,
            observation=observation, control=result, source="HOST_BROKER_LAUNCH_FACT",
            tier=self.evidence_tier, request_sha256=result.get("request_sha256"),
            port_name=self.name,
        )
        self._prepared[prepared.launch_id] = prepared
        return prepared

    def start(self, prepared):
        prepared = self._owned(self.require(prepared))
        try:
            result = self.broker.start(prepared.control,
                                       service_instance=self.service_instance)
        except Exception as exc:
            raise PortError("BROKER_START_REFUSED",
                            getattr(exc, "code", type(exc).__name__)) from exc
        fact = result.get("launch_fact")
        verified, reason = self._verify_fact(fact, "launch-fact", prepared)
        prepared.started = verified is not False
        prepared.fact, prepared.fact_sha256 = fact, (digest(fact) if fact else None)
        prepared.fact_verified = verified
        if verified is False:
            return dict(state="UNKNOWN", reason_code=reason,
                        fact_sha256=prepared.fact_sha256, verified=False,
                        pid=prepared.pid)
        return dict(state="RUNNING", pid=prepared.pid, fact_sha256=prepared.fact_sha256,
                    verified=verified, reason_code=reason)

    def poll(self, prepared):
        prepared = self._owned(self.require(prepared))
        try:
            result = self.broker.poll(prepared.control, service_instance=self.service_instance)
        except Exception as exc:
            return dict(state="UNKNOWN", reason_code=getattr(exc, "code", type(exc).__name__))
        state = self._PASS_THROUGH.get(result.get("state"), "UNKNOWN")
        fact = result.get("outcome_fact")
        return dict(state=state, reason_code=result.get("reason_code"),
                    exit_code=result.get("exit_code"),
                    tree_empty=result.get("tree_empty"),
                    active_processes=result.get("active_processes"),
                    process_exited=result.get("process_exited"),
                    fact_sha256=(digest(fact) if fact else None),
                    verified=(self._verify_fact(fact, "outcome-fact", prepared)[0]
                              if fact else None),
                    retry_permitted=result.get("retry_permitted"))

    def cancel(self, prepared, reason):
        prepared = self._owned(self.require(prepared))
        try:
            result = self.broker.cancel(prepared.control,
                                        service_instance=self.service_instance)
        except Exception as exc:
            return dict(state="UNKNOWN", reason_code=getattr(exc, "code", type(exc).__name__),
                        tree_empty=False)
        fact = result.get("outcome_fact")
        state = self._PASS_THROUGH.get(result.get("state"), "UNKNOWN")
        verified = self._verify_fact(fact, "outcome-fact", prepared)[0] if fact else None
        return dict(state=state, reason_code=result.get("reason_code"),
                    exit_code=result.get("exit_code"),
                    tree_empty=result.get("tree_empty"),
                    cancel_verified=result.get("cancel_verified"),
                    verified=verified,
                    fact_sha256=(digest(fact) if fact else None))

    def reconcile(self, prepared):
        prepared = self._owned(self.require(prepared))
        try:
            result = self.broker.reconcile(prepared.control,
                                           service_instance=self.service_instance)
        except Exception as exc:
            result = dict(state="UNKNOWN", reason_code=getattr(exc, "code", type(exc).__name__))
        state = self._PASS_THROUGH.get(result.get("state"), "UNKNOWN")
        return dict(state=state, reason_code=result.get("reason_code"),
                    exit_code=result.get("exit_code"), tree_empty=result.get("tree_empty"),
                    fact_sha256=(digest(result["outcome_fact"])
                                 if result.get("outcome_fact") else None),
                    process_recovery=result.get("process_recovery"),
                    host=self.host_state(prepared.launch_id))

    def close(self, prepared):
        if not isinstance(prepared, Prepared) or prepared.closed:
            return
        prepared.closed = True
        try:
            self.broker.cleanup(prepared.control, service_instance=self.service_instance)
        except Exception:
            # Cleanup never rewrites the ledger.  A failed cleanup must surface
            # as UNKNOWN, which is why the supervisor treats it as no evidence.
            pass
        self._prepared.pop(prepared.launch_id, None)

    def host_state(self, launch_id):
        """Read-only journal view: the host's own launch evidence, unmodified."""
        journal = getattr(self.broker, "journal", None)
        if journal is None or type(launch_id) is not str or not launch_id:
            return None
        try:
            row = journal.get(launch_id)
            facts = journal.get_facts(launch_id)
        except Exception as exc:
            return dict(launch_id=launch_id, state="UNREADABLE",
                        reason_code=getattr(exc, "code", type(exc).__name__))
        return dict(launch_id=launch_id, state=row.get("state"),
                    service_instance=row.get("service_instance"),
                    fact_sha256=row.get("fact_sha256"),
                    facts=sorted(facts) if isinstance(facts, dict) else [],
                    foreign_instance=bool(row.get("service_instance")
                                          and row.get("service_instance") != self.service_instance))

    # -- verification ------------------------------------------------------
    def _verify_fact(self, envelope, operation, prepared):
        if envelope is None:
            return None, "FACT_ABSENT"
        if self._catalogue is None:
            return None, "CATALOGUE_NOT_PINNED"
        from agenthub_host.keys import KeyPurpose, verify_envelope
        try:
            payload = verify_envelope(
                envelope, self._catalogue, expected_purpose=KeyPurpose.HOST,
                expected_operation=operation, now=int(self._clock()),
            )
        except Exception as exc:
            return False, getattr(exc, "code", type(exc).__name__) or "FACT_UNVERIFIED"
        expected = {"launch_id": prepared.launch_id,
                    "service_instance": self.service_instance}
        if prepared.request_sha256:
            expected["request_sha256"] = prepared.request_sha256
        observation = payload.get("observation") or {}
        if operation == "launch-fact":
            expected["pid"] = prepared.pid
            if str(observation.get("creation_ticks")) != prepared.creation_ticks:
                return False, "FACT_IDENTITY_MISMATCH"
        for field, value in expected.items():
            if field == "pid":
                if observation.get("pid") != value or payload.get("launch_id") != prepared.launch_id:
                    return False, "FACT_IDENTITY_MISMATCH"
            elif payload.get(field) != value:
                return False, "FACT_BINDING_MISMATCH_" + field.upper()
        return True, None

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _assert_request_scope(request, scope):
        if type(request) is not dict:
            raise PortError("REQUEST_INVALID")
        for field, expected in (("plan_id", scope.plan_id), ("step_id", scope.step_id),
                                ("run_id", scope.run_id), ("attempt_id", scope.attempt_id)):
            if request.get(field) != expected:
                raise PortError("REQUEST_SCOPE_MISMATCH", field)

    def _release(self, launch_id, reason):
        if type(launch_id) is not str:
            return
        try:
            self.broker.cancel({"launch_id": launch_id}, service_instance=self.service_instance)
        except Exception:
            pass


def fixture_port():
    return FixturePort()


def summarise(prepared):
    """The ledger-safe subset of a prepared launch; never includes handles."""
    if not isinstance(prepared, Prepared):
        return None
    return dict(prepared.record())
