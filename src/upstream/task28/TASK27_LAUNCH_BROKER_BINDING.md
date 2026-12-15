# TASK 27 Launch Broker binding

Status: **CODE BOUNDARY READY / LIVE BINDING NOT_RUN**.

## What is implemented

`agenthub_workers/broker_port.py` is the only adapter-side route to a process
launch. It accepts an injected broker object only when the object asserts
`is_host_broker = True`. It resolves both method spellings:

| Lifecycle | Primary name | Compatibility name |
|---|---|---|
| doctor | `doctor` | `broker_doctor` |
| prepare | `prepare` | `prepare_launch` |
| start | `start` | `start_launch` |
| poll | `poll` | `poll_launch` |
| cancel | `cancel` | `cancel_launch` |
| reconcile | `reconcile` | `reconcile_launch` |
| cleanup | `cleanup` | `cleanup_launch` |

A prepared launch must carry `host_authorized=True` or a grant. A start must
carry a broker-verified launch fact (`host_fact_verified=True` or a successful
`verify_launch_fact`), unless the broker is explicitly synthetic test-only.
This prevents a real adapter from accepting a caller-fabricated “started”
claim.

## What was actually run

Only `tests/support/synthetic_broker.py` was used. It:

- asserts `is_host_broker=True`, `test_only=True`;
- allows only the two synthetic fixture files under the run-state root;
- creates the process itself with the exact prepared argv;
- records start/end monotonic times and spawn count;
- returns a launch fact with `host_signature="SYNTHETIC_NOT_REAL"` and
  `host_fact_verified=False`.

The synthetic broker is not a TASK27 implementation and its evidence is not
real Host evidence.

## TASK27 artifact availability

At delivery time, no runnable TASK27 Launch Broker module or service was present
in the supplied `<dev-root>` tree. The existing A6.2 `AH-HOST` service in
`ah_next_29_os_trust_deployment` explicitly returns `NOT_AUTHORIZED` for
`launch.request` and does not launch a worker. It was therefore not treated as a
working TASK27 broker.

The port is deliberately isolated so a real TASK27 object can be injected
without changing any adapter:

```python
from agenthub_workers.broker_port import HostLaunchBrokerPort
from agenthub_workers.adapters import create_adapter

port = HostLaunchBrokerPort(task27_broker)  # task27_broker.is_host_broker is True
adapter = create_adapter("opencode-cli", config, port, state_root)
```

Do not bypass this injection point with a direct `Popen`, socket client, GUI
automation or shell call. The adapter intentionally has no such code.

## Live binding checklist

Before claiming TASK27 integration success, a separate approved run must show:

1. the real TASK27 broker process and its endpoint/transport identity;
2. a broker-issued grant bound to the exact request SHA-256 and argv SHA-256;
3. a start fact verified by the broker, not inferred from a PID;
4. `poll` and `cancel` correlated to the same launch ID;
5. `reconcile` proof for `NOT_STARTED` versus `UNKNOWN`;
6. cleanup with evidence retained;
7. the launch fact hash and receipt hash in the same RC1 evidence chain.

Until those exist: `TASK27_LIVE_BINDING=NOT_RUN`, `REAL_WORKER_LAUNCH=NONE`.
