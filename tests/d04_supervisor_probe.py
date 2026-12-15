"""D04 fault injection: build the real port, sweep once, die at a chosen phase.

Used by ``test_d04_runtime_supervisor`` to prove crash windows end in a durable
UNCERTAIN record that only a human can settle.  Windows + isolated test root.
"""
from contextlib import closing
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src" / "engine"), str(ROOT / "src"), str(ROOT)]

import execution_supervisor as sup
import host_broker_wiring as wiring
import plan_store as store


def main():
    profile, db, phase = sys.argv[1:4]
    root = os.environ["AGENTHUB_TEST_DATA_ROOT"]
    port = wiring.port_from_profile(profile, root)

    def checkpoint(point):
        if point == phase:
            os._exit(71)

    with closing(store.connect(db)) as conn:
        sup.sweep(conn, checkpoint=checkpoint, port=port)


if __name__ == "__main__":
    main()