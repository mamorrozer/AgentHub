# -*- coding: utf-8 -*-
"""AA04 practical (AC05) — manual multi-AI task packing and result recovery.

Two modes, one tool:

``dispatch``  hand a *new, not yet started* task to another conversation.  The
              baseline is the pre-work state; owned paths are the only writable
              region; inputs and baseline stay read-only.

``backfill``  register an *already completed* delivery and its evidence
              snapshot.  It grants no write authority at all: artifacts are
              existing files that are observed and re-hashed, never written.

What this package is not: a scheduler, an approval ledger, a task registry,
a merge tool, a publisher.  Receipts are observations.  Token counts stay
UNKNOWN because nothing here tokenizes.

No network, no model call, no credential read.
"""

__version__ = "0.2.0-ac05"
__tool_id__ = "AA04-PRACTICAL"

import sys

# Reused modules live in the release tree / lab assets; never write .pyc there.
sys.dont_write_bytecode = True

SCHEMA_BATCH = "aa04.batch/1"
SCHEMA_TASKPACK = "aa04.taskpack/1"
SCHEMA_PROMPT = "aa04.prompt/1"
SCHEMA_RESULT = "aa04.result/1"
SCHEMA_RECEIPT = "aa04.import-receipt/2"
SCHEMA_CHECK = "aa04.batch-check/1"
SCHEMA_SUGGEST = "aa04.next-batch/2"
SCHEMA_BENCHMARK = "aa04.workflow-benchmark/1"
SCHEMA_SNAPSHOT = "aa04.evidence-snapshot/1"
SCHEMA_OWNERSHIP = "aa04.ownership-model/2"
SCHEMA_ADAPT = "aa04.adaptation/2"

FACT_CLASSES = ("EXECUTOR_CLAIM", "RAW_EVIDENCE", "INDEPENDENT_REVIEW")

MODES = ("dispatch", "backfill")
READ_ONLY_KINDS = ("audit", "review", "read_only", "readonly")

__all__ = ["__version__", "__tool_id__", "SCHEMA_BATCH", "SCHEMA_TASKPACK",
           "SCHEMA_PROMPT", "SCHEMA_RESULT", "SCHEMA_RECEIPT", "SCHEMA_CHECK",
           "SCHEMA_SUGGEST", "SCHEMA_BENCHMARK", "SCHEMA_SNAPSHOT",
           "SCHEMA_OWNERSHIP", "SCHEMA_ADAPT", "FACT_CLASSES", "MODES",
           "READ_ONLY_KINDS"]
