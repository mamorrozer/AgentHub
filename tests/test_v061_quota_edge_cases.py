"""R16-A03: independent edge-case unit tests for ``agenthub_workers.agy_quota``.

Scope and rules
---------------
* Offline only: every test uses synthetic payloads, ``unittest.mock`` patches and
  ``tempfile`` directories. No real ``agy.exe`` is resolved or spawned, no
  network, no paid model call. Evidence class: SYNTHETIC.
* This module is additive; ``tests/test_v061_dogfood_and_quota.py`` is the
  frozen v0.6.1 acceptance test and is neither imported nor modified.

The file is deliberately split in two halves:

``CurrentBehaviorTests`` (classes 1-8)
    Edge-case assertions from the R16-A03 baseline. Four entries recorded
    behavior that was later identified as DEFECT-01/02/04; those assertions
    were updated to the corrected behavior when the defects were fixed (the
    method names are kept for traceability).

``KnownDefectProposedFixTests`` (class 9)
    Each test asserts the behavior we want for DEFECT-01 to DEFECT-04. At the
    baseline they carried ``@unittest.expectedFailure``; the markers were
    removed only after the corresponding business-code fixes passed these
    tests. Defect identifiers match the R16-A03 hand-back report.

``UnknownQuotaAdmissionTests`` (class 10)
    R17-D05 consumer-side coverage. ``agy_quota`` keeps its A11 mapping of a
    failed reading to ``status="UNKNOWN"`` + ``mode="NORMAL"``; the routing
    consumer must not read that as a healthy pool. The former audit-only
    ``expectedFailure`` was removed once the gate really blocked.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from agenthub_workers import agy_quota, model_routing

_OMIT = object()

FIVE_HOUR_RESET = "2026-12-15T16:00:00Z"
WEEKLY_RESET = "2026-12-20T00:00:00Z"


# --------------------------------------------------------------------------- #
# Synthetic payload builders
# --------------------------------------------------------------------------- #
def make_bucket(
    bucket_id: str,
    window=_OMIT,
    fraction=_OMIT,
    reset=_OMIT,
    **extra,
):
    """Build one bucket dict; ``_OMIT`` keeps the key out of the payload."""
    bucket = {"id": bucket_id}
    if window is not _OMIT:
        bucket["window"] = window
    if fraction is not _OMIT:
        bucket["remaining_fraction"] = fraction
    if reset is not _OMIT:
        bucket["reset_time"] = reset
    bucket.update(extra)
    return bucket


def make_group(name: str, *buckets) -> dict:
    return {"name": name, "buckets": list(buckets)}


def make_payload(*groups) -> dict:
    return {"status": "SUCCESS", "command": {"data": {"groups": list(groups)}}}


def parse(*groups) -> dict:
    return agy_quota.parse_agy_usage(make_payload(*groups))


def gemini_group(*buckets) -> dict:
    return make_group("Gemini", *buckets)


def claude_group(*buckets) -> dict:
    return make_group("Claude", *buckets)


def dual_pool_payload(
    *,
    gemini_5h=0.50,
    gemini_7d=0.80,
    claude_5h=0.60,
    claude_7d=0.90,
) -> dict:
    """Both pools healthy by default; callers override one window at a time."""
    return make_payload(
        gemini_group(
            make_bucket("gemini-4-5h", "5h", gemini_5h, FIVE_HOUR_RESET),
            make_bucket("gemini-4-7d", "7d", gemini_7d, WEEKLY_RESET),
        ),
        claude_group(
            make_bucket("claude-sonnet-5h", "5h", claude_5h, FIVE_HOUR_RESET),
            make_bucket("claude-sonnet-7d", "7d", claude_7d, WEEKLY_RESET),
        ),
    )


def completed(payload, returncode: int = 0) -> subprocess.CompletedProcess:
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload)
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=payload)


class _TempRootMixin:
    """Temp data root plus a fake pinned binary that is never executed."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r16a03_quota_")
        self.addCleanup(self._tmp.cleanup)
        self.data_root = Path(self._tmp.name).resolve()
        self.fake_bin = self.data_root / "agy.exe"
        self.fake_bin.write_text("", encoding="utf-8")

    @property
    def cache_file(self) -> Path:
        return self.data_root / "cache" / "agy_usage.json"

    def write_cache(self, payload, *, age_seconds: float = 0.0, tmp_root: Path | None = None) -> Path:
        root = Path(tmp_root) if tmp_root is not None else self.data_root
        cache = root / "cache" / "agy_usage.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            cache.write_text(payload, encoding="utf-8")
        else:
            cache.write_text(json.dumps(payload), encoding="utf-8")
        # A float round trip through os.utime can move a zero-age fixture
        # ahead of the clock by one or two Windows file ticks.
        stamp_ns = time.time_ns() - round(age_seconds * 1_000_000_000)
        os.utime(cache, ns=(stamp_ns, stamp_ns))
        return cache


# --------------------------------------------------------------------------- #
# 1. Percentage thresholds: 0 / 20 / 30 / 100 and both sides of each boundary
# --------------------------------------------------------------------------- #
class QuotaThresholdBoundaryTests(unittest.TestCase):
    """Remaining-percentage to hub-mode / circuit-breaker mapping."""

    POSTURE_TABLE = (
        # remaining_pct, expected mode, thin_hub, advisor circuit (same pct on both pools)
        (0.0, "RECOVERY", True, True),
        (0.1, "RECOVERY", True, True),
        (19.9, "RECOVERY", True, True),
        (20.0, "THIN_HUB", True, True),
        (20.1, "THIN_HUB", True, True),
        (29.9, "THIN_HUB", True, True),
        (30.0, "NORMAL", False, False),
        (30.1, "NORMAL", False, False),
        (99.9, "NORMAL", False, False),
        (100.0, "NORMAL", False, False),
    )

    def test_posture_table_across_thresholds(self):
        for pct, mode, thin, circuit in self.POSTURE_TABLE:
            with self.subTest(pct=pct):
                posture = agy_quota.evaluate_quota_posture(
                    {"gemini": {"remaining_pct": pct}, "claude_gpt": {"remaining_pct": pct}}
                )
                self.assertEqual(posture["mode"], mode)
                self.assertIs(posture["thin_hub_recommended"], thin)
                self.assertIs(posture["advisor_circuit_open"], circuit)

    def test_zero_percent_payload_is_full_recovery(self):
        parsed = agy_quota.parse_agy_usage(
            dual_pool_payload(gemini_5h=0.0, gemini_7d=0.0, claude_5h=0.0, claude_7d=0.0)
        )
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 0.0)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 0.0)
        self.assertEqual(parsed["gemini"]["window_label"], "5h")
        self.assertEqual(parsed["mode"], "RECOVERY")
        self.assertTrue(parsed["thin_hub_recommended"])
        self.assertTrue(parsed["advisor_circuit_open"])

    def test_twenty_percent_is_thin_hub_not_recovery(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.20, gemini_7d=0.20))
        self.assertEqual(parsed["gemini"]["remaining_pct"], 20.0)
        self.assertEqual(parsed["mode"], "THIN_HUB")
        self.assertTrue(parsed["thin_hub_recommended"])

    def test_thirty_percent_is_normal_and_circuit_closed(self):
        parsed = agy_quota.parse_agy_usage(
            dual_pool_payload(gemini_5h=0.30, gemini_7d=0.30, claude_5h=0.30, claude_7d=0.30)
        )
        self.assertEqual(parsed["mode"], "NORMAL")
        self.assertFalse(parsed["thin_hub_recommended"])
        self.assertFalse(parsed["advisor_circuit_open"])

    def test_thresholds_use_strict_less_than(self):
        # 29.9 stays THIN_HUB, 30.0 flips to NORMAL; 19.9 stays RECOVERY, 20.0 flips.
        below = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.299, gemini_7d=0.299))
        self.assertEqual(below["gemini"]["remaining_pct"], 29.9)
        self.assertEqual(below["mode"], "THIN_HUB")

        at = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.300001, gemini_7d=0.300001))
        self.assertEqual(at["mode"], "NORMAL")

        recovery = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.199, gemini_7d=0.199))
        self.assertEqual(recovery["gemini"]["remaining_pct"], 19.9)
        self.assertEqual(recovery["mode"], "RECOVERY")

        just_above = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.201, gemini_7d=0.201))
        self.assertEqual(just_above["gemini"]["remaining_pct"], 20.1)
        self.assertEqual(just_above["mode"], "THIN_HUB")

    def test_hundred_percent_payload_is_healthy(self):
        parsed = agy_quota.parse_agy_usage(
            dual_pool_payload(gemini_5h=1, gemini_7d=1, claude_5h=1, claude_7d=1)
        )
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 100.0)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 100.0)
        self.assertEqual(parsed["mode"], "NORMAL")
        self.assertFalse(parsed["thin_hub_recommended"])
        self.assertFalse(parsed["advisor_circuit_open"])

    def test_percentage_is_rounded_to_one_decimal_and_rounding_is_separate_from_mode(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.1234, gemini_7d=0.9))
        self.assertEqual(parsed["gemini"]["remaining_pct"], 12.3)

        # 99.99% rounds up to 100.0 in the report while the raw value still compares as < 1.
        near_full = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.9999, gemini_7d=0.9999))
        self.assertEqual(near_full["gemini"]["remaining_pct"], 100.0)
        self.assertEqual(near_full["mode"], "NORMAL")

    def test_threshold_constants_match_documented_values(self):
        self.assertEqual(agy_quota.HUB_RECOVERY_THRESHOLD_PCT, 20.0)
        self.assertEqual(agy_quota.HUB_THIN_THRESHOLD_PCT, 30.0)
        self.assertEqual(agy_quota.ADVISOR_CIRCUIT_THRESHOLD_PCT, 30.0)

    def test_missing_or_none_pools_are_normal(self):
        for quota in ({}, {"gemini": None}, {"gemini": {}}, {"claude_gpt": {"remaining_pct": None}}):
            with self.subTest(quota=quota):
                posture = agy_quota.evaluate_quota_posture(quota)
                self.assertEqual(posture["mode"], "NORMAL")
                self.assertFalse(posture["thin_hub_recommended"])
                self.assertFalse(posture["advisor_circuit_open"])

    def test_advisor_circuit_only_follows_claude_pool(self):
        # Low Claude pool must not change hub mode; low Gemini pool must not open the advisor circuit.
        posture = agy_quota.evaluate_quota_posture(
            {"gemini": {"remaining_pct": 90.0}, "claude_gpt": {"remaining_pct": 1.0}}
        )
        self.assertEqual(posture["mode"], "NORMAL")
        self.assertTrue(posture["advisor_circuit_open"])

        posture = agy_quota.evaluate_quota_posture(
            {"gemini": {"remaining_pct": 1.0}, "claude_gpt": {"remaining_pct": 90.0}}
        )
        self.assertEqual(posture["mode"], "RECOVERY")
        self.assertFalse(posture["advisor_circuit_open"])


# --------------------------------------------------------------------------- #
# 2. 5h vs 7d: tightest remaining margin, and tie-breaking
# --------------------------------------------------------------------------- #
class TightestWindowSelectionTests(unittest.TestCase):
    def test_five_hour_wins_when_it_is_tighter(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.25, gemini_7d=0.60))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "5h")
        self.assertEqual(gem["remaining_pct"], 25.0)
        self.assertEqual(gem["5h"]["remaining_pct"], 25.0)
        self.assertEqual(gem["7d"]["remaining_pct"], 60.0)

    def test_weekly_wins_when_it_is_tighter(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.80, gemini_7d=0.10))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "7d")
        self.assertEqual(gem["remaining_pct"], 10.0)
        self.assertEqual(gem["resets_at"], WEEKLY_RESET)

    def test_equal_margins_prefer_five_hour(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.50, gemini_7d=0.50))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "5h")
        self.assertEqual(gem["remaining_pct"], 50.0)
        self.assertEqual(gem["resets_at"], FIVE_HOUR_RESET)

    def test_equal_margin_tie_break_is_order_independent(self):
        # 7d listed before 5h, identical fractions: 5h must still be selected.
        payload = make_payload(
            gemini_group(
                make_bucket("gemini-4-7d", "7d", 0.5, WEEKLY_RESET),
                make_bucket("gemini-4-5h", "5h", 0.5, FIVE_HOUR_RESET),
            ),
            claude_group(
                make_bucket("claude-sonnet-7d", "7d", 0.4, WEEKLY_RESET),
                make_bucket("claude-sonnet-5h", "5h", 0.4, FIVE_HOUR_RESET),
            ),
        )
        parsed = agy_quota.parse_agy_usage(payload)
        self.assertEqual(parsed["gemini"]["window_label"], "5h")
        self.assertEqual(parsed["gemini"]["resets_at"], FIVE_HOUR_RESET)
        self.assertEqual(parsed["claude_gpt"]["window_label"], "5h")

    def test_comparison_uses_raw_fraction_before_rounding(self):
        # 0.204 vs 0.203 both round to ~20.3/20.4; the tighter raw value must win.
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.204, gemini_7d=0.203))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "7d")
        self.assertEqual(gem["remaining_pct"], 20.3)
        self.assertEqual(gem["5h"]["remaining_pct"], 20.4)

    def test_summary_matches_selected_window_entry(self):
        for g5, g7 in ((0.25, 0.6), (0.8, 0.1), (0.5, 0.5), (0.0, 0.0), (1.0, 1.0)):
            with self.subTest(five_hour=g5, weekly=g7):
                gem = parse(gemini_group(
                    make_bucket("gemini-4-5h", "5h", g5),
                    make_bucket("gemini-4-7d", "7d", g7),
                ))["gemini"]
                chosen = gem[gem["window_label"]]
                self.assertEqual(gem["remaining_pct"], chosen["remaining_pct"])
                self.assertEqual(gem["resets_at"], chosen["resets_at"])

    def test_single_window_pool_reports_that_window_only(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-5h", "5h", 0.42)))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "5h")
        self.assertEqual(gem["remaining_pct"], 42.0)
        self.assertIsNone(gem["7d"])

    def test_each_pool_selects_its_own_tightest_window(self):
        parsed = agy_quota.parse_agy_usage(
            dual_pool_payload(gemini_5h=0.10, gemini_7d=0.90, claude_5h=0.95, claude_7d=0.12)
        )
        self.assertEqual(parsed["gemini"]["window_label"], "5h")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 10.0)
        self.assertEqual(parsed["claude_gpt"]["window_label"], "7d")
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 12.0)
        self.assertEqual(parsed["mode"], "RECOVERY")
        self.assertTrue(parsed["advisor_circuit_open"])

    def test_invalid_window_does_not_participate_in_tightest_selection(self):
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.70),
            make_bucket("gemini-4-7d", "7d", 1.4),  # out of range -> skipped
        ))
        gem = parsed["gemini"]
        self.assertIsNone(gem["7d"])
        self.assertEqual(gem["window_label"], "5h")
        self.assertEqual(gem["remaining_pct"], 70.0)


# --------------------------------------------------------------------------- #
# 3. Bucket ordering, duplicate windows, routing precedence
# --------------------------------------------------------------------------- #
class BucketOrderAndDuplicateWindowTests(unittest.TestCase):
    def test_bucket_order_does_not_change_summary(self):
        asc = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.30),
            make_bucket("gemini-4-7d", "7d", 0.70),
        ))
        desc = parse(gemini_group(
            make_bucket("gemini-4-7d", "7d", 0.70),
            make_bucket("gemini-4-5h", "5h", 0.30),
        ))
        for key in ("remaining_pct", "window_label", "resets_at"):
            self.assertEqual(asc["gemini"][key], desc["gemini"][key])
        self.assertEqual(asc["mode"], desc["mode"])

    def test_group_order_does_not_change_pools(self):
        forward = agy_quota.parse_agy_usage(dual_pool_payload())
        reversed_payload = make_payload(
            claude_group(
                make_bucket("claude-sonnet-7d", "7d", 0.9),
                make_bucket("claude-sonnet-5h", "5h", 0.6),
            ),
            gemini_group(
                make_bucket("gemini-4-7d", "7d", 0.8),
                make_bucket("gemini-4-5h", "5h", 0.5),
            ),
        )
        backward = agy_quota.parse_agy_usage(reversed_payload)
        self.assertEqual(forward["status"], backward["status"])
        self.assertEqual(forward["gemini"]["remaining_pct"], backward["gemini"]["remaining_pct"])
        self.assertEqual(forward["claude_gpt"]["remaining_pct"], backward["claude_gpt"]["remaining_pct"])

    def test_duplicate_five_hour_keeps_tightest_summary(self):
        # Duplicate window label: summary stays on the tightest raw value (20.0).
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.20),
            make_bucket("gemini-4-5h", "5h", 0.40),
        ))
        gem = parsed["gemini"]
        self.assertEqual(gem["window_label"], "5h")
        self.assertEqual(gem["remaining_pct"], 20.0)
        self.assertEqual(parsed["mode"], "THIN_HUB")

    def test_duplicate_five_hour_last_entry_overwrites_window_detail(self):
        # Historical name retained. The baseline let the last bucket overwrite
        # the detail with 40% (DEFECT-04); after the fix summary and detail both
        # use the genuine tightest 20% margin.
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.20),
            make_bucket("gemini-4-5h", "5h", 0.40),
        ))
        gem = parsed["gemini"]
        self.assertEqual(gem["remaining_pct"], 20.0)
        self.assertEqual(gem["5h"]["remaining_pct"], 20.0)

    def test_duplicate_window_with_tighter_value_agrees(self):
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.40),
            make_bucket("gemini-4-5h", "5h", 0.20),
        ))
        gem = parsed["gemini"]
        self.assertEqual(gem["remaining_pct"], 20.0)
        self.assertEqual(gem["5h"]["remaining_pct"], 20.0)

    def test_reset_time_follows_selected_window(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.9, gemini_7d=0.2))
        self.assertEqual(parsed["gemini"]["window_label"], "7d")
        self.assertEqual(parsed["gemini"]["resets_at"], WEEKLY_RESET)

    def test_bucket_id_prefix_routes_pool_even_inside_other_group(self):
        # gemini-* bucket id inside a "Claude" group still lands in the gemini pool.
        parsed = agy_quota.parse_agy_usage(make_payload(
            make_group("Claude", make_bucket("gemini-4-5h", "5h", 0.10)),
            claude_group(make_bucket("claude-sonnet-7d", "7d", 0.90)),
        ))
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 10.0)

    def test_gemini_group_name_routes_routed_bucket_to_gemini(self):
        parsed = agy_quota.parse_agy_usage(make_payload(
            make_group("Gemini", make_bucket("claude-sonnet-5h", "5h", 0.33)),
            claude_group(make_bucket("claude-sonnet-7d", "7d", 0.90)),
        ))
        self.assertEqual(parsed["gemini"]["remaining_pct"], 33.0)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 90.0)

    def test_third_party_prefix_and_gpt_group_map_to_claude_pool(self):
        parsed = agy_quota.parse_agy_usage(make_payload(
            gemini_group(make_bucket("gemini-4-5h", "5h", 0.90)),
            make_group("GPT", make_bucket("3p-gpt-7d", "7d", 0.05)),
        ))
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 5.0)
        self.assertTrue(parsed["advisor_circuit_open"])

    def test_unroutable_group_is_ignored(self):
        parsed = agy_quota.parse_agy_usage(make_payload(
            make_group("LocalModel", make_bucket("other-5h", "5h", 0.01)),
            gemini_group(make_bucket("gemini-4-5h", "5h", 0.55)),
            claude_group(make_bucket("claude-sonnet-5h", "5h", 0.65)),
        ))
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 55.0)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 65.0)

    def test_window_label_falls_back_to_bucket_id_suffix(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-7d", _OMIT, 0.44)))
        self.assertEqual(parsed["gemini"]["window_label"], "7d")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 44.0)

    def test_window_alias_and_case_normalization(self):
        for raw, expected in (("5H", "5h"), ("HOURS", "5h"), ("Weekly", "7d"), ("7D", "7d")):
            with self.subTest(window=raw):
                parsed = parse(gemini_group(make_bucket("gemini-4-5h", raw, 0.6)))
                self.assertEqual(parsed["gemini"]["window_label"], expected)

    def test_unknown_window_label_is_skipped(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-5h", "daily", 0.5)))
        self.assertEqual(parsed["status"], "UNKNOWN")
        self.assertEqual(parsed["reason"], "invalid_response")

    def test_empty_window_string_falls_back_to_id_suffix(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-5h", "", 0.5)))
        self.assertEqual(parsed["gemini"]["window_label"], "5h")


# --------------------------------------------------------------------------- #
# 4. Payload shapes, UNKNOWN and partial semantics (current behavior)
# --------------------------------------------------------------------------- #
class PayloadShapeAndUnknownSemanticsTests(unittest.TestCase):
    EMPTY_POOL = {
        "remaining_pct": None,
        "window_label": None,
        "resets_at": None,
        "5h": None,
        "7d": None,
    }

    def assert_unknown_shape(self, result):
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "invalid_response")
        self.assertEqual(result["gemini"], self.EMPTY_POOL)
        self.assertEqual(result["claude_gpt"], self.EMPTY_POOL)

    def test_malformed_envelopes_all_yield_unknown(self):
        cases = {
            "none": None,
            "list": [],
            "string": "SUCCESS",
            "number": 7,
            "status_missing": {"command": {"data": {"groups": []}}},
            "status_failure": {"status": "FAILURE", "command": {"data": {"groups": []}}},
            "status_lowercase": {"status": "success", "command": {"data": {"groups": []}}},
            "command_missing": {"status": "SUCCESS"},
            "command_not_dict": {"status": "SUCCESS", "command": "nope"},
            "data_missing": {"status": "SUCCESS", "command": {}},
            "data_not_dict": {"status": "SUCCESS", "command": {"data": []}},
            "groups_missing": {"status": "SUCCESS", "command": {"data": {}}},
            "groups_not_list": {"status": "SUCCESS", "command": {"data": {"groups": {}}}},
            "groups_empty": {"status": "SUCCESS", "command": {"data": {"groups": []}}},
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                self.assert_unknown_shape(agy_quota.parse_agy_usage(payload))

    def test_empty_buckets_yield_unknown(self):
        self.assert_unknown_shape(parse(gemini_group(), claude_group()))

    def test_group_without_buckets_key_is_skipped(self):
        payload = make_payload(
            {"name": "Gemini"},
            {"name": "Claude", "buckets": "not-a-list"},
            gemini_group(make_bucket("gemini-4-5h", "5h", 0.5)),
        )
        parsed = agy_quota.parse_agy_usage(payload)
        self.assertEqual(parsed["status"], "partial")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 50.0)

    def test_unknown_result_omits_posture_keys(self):
        # Historical name retained. The baseline omitted these fields (DEFECT-01);
        # after the fix every UNKNOWN exposes the same stable response shape.
        parsed = agy_quota.parse_agy_usage({})
        self.assertEqual(parsed["status"], "UNKNOWN")
        self.assertIn("mode", parsed)
        self.assertIn("thin_hub_recommended", parsed)
        self.assertIn("advisor_circuit_open", parsed)
        self.assertIsNone(parsed["gemini"]["remaining_pct"])
        self.assertIsNone(parsed["claude_gpt"]["remaining_pct"])

    def test_partial_when_only_gemini_pool_present(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-5h", "5h", 0.25)))
        self.assertEqual(parsed["status"], "partial")
        self.assertEqual(parsed["reason"], "OK")
        self.assertEqual(parsed["source"], "agy_usage")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 25.0)
        self.assertEqual(parsed["claude_gpt"], self.EMPTY_POOL)
        self.assertEqual(parsed["mode"], "THIN_HUB")
        self.assertFalse(parsed["advisor_circuit_open"])

    def test_partial_when_only_claude_pool_present(self):
        parsed = parse(claude_group(make_bucket("claude-sonnet-5h", "5h", 0.05)))
        self.assertEqual(parsed["status"], "partial")
        self.assertEqual(parsed["gemini"], self.EMPTY_POOL)
        self.assertEqual(parsed["claude_gpt"]["remaining_pct"], 5.0)
        # Only the Gemini pool drives hub mode, so mode stays NORMAL on a partial payload.
        self.assertEqual(parsed["mode"], "NORMAL")
        self.assertFalse(parsed["thin_hub_recommended"])
        self.assertTrue(parsed["advisor_circuit_open"])

    def test_ok_status_requires_both_pools(self):
        self.assertEqual(parse(gemini_group(make_bucket("gemini-4-5h", "5h", 0.5)))["status"], "partial")
        self.assertEqual(
            agy_quota.parse_agy_usage(dual_pool_payload())["status"], "ok",
        )

    def test_non_dict_bucket_entries_are_skipped(self):
        payload = make_payload(
            make_group("Gemini", None, "x", 5, make_bucket("gemini-4-5h", "5h", 0.33)),
            make_group("Claude", make_bucket("claude-sonnet-5h", "5h", 0.44)),
        )
        parsed = agy_quota.parse_agy_usage(payload)
        self.assertEqual(parsed["status"], "ok")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 33.0)

    def test_reset_time_normalization_and_invalid_values(self):
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.5, "2026-12-15T16:00:00+08:00"),
            make_bucket("gemini-4-7d", "7d", 0.6, "not-a-timestamp"),
        ))
        gem = parsed["gemini"]
        self.assertEqual(gem["5h"]["resets_at"], "2026-12-15T08:00:00Z")
        self.assertIsNone(gem["7d"]["resets_at"])

    def test_reset_time_helper_edge_cases(self):
        helper = agy_quota._reset_time
        self.assertEqual(helper("2026-12-15T16:00:00Z"), "2026-12-15T16:00:00Z")
        self.assertEqual(helper("2026-12-15T16:00:00.500000+00:00"), "2026-12-15T16:00:00Z")
        self.assertIsNone(helper("2026-12-15T16:00:00"))  # naive timestamp
        self.assertIsNone(helper("2026-13-45T99:00:00Z"))
        self.assertIsNone(helper(1234567890))
        self.assertIsNone(helper(None))

    def test_synced_at_is_utc_iso_z(self):
        parsed = agy_quota.parse_agy_usage(dual_pool_payload())
        self.assertTrue(parsed["synced_at"].endswith("Z"))
        self.assertEqual(parsed["gemini"]["synced_at"], parsed["synced_at"])

    def test_parse_does_not_mutate_input_payload(self):
        payload = dual_pool_payload()
        snapshot = json.dumps(payload, sort_keys=True)
        agy_quota.parse_agy_usage(payload)
        self.assertEqual(json.dumps(payload, sort_keys=True), snapshot)


# --------------------------------------------------------------------------- #
# 5. Fraction validation: bool, negative, >1, wrong types
# --------------------------------------------------------------------------- #
class FractionValidationTests(unittest.TestCase):
    def _status_for(self, fraction):
        return parse(gemini_group(make_bucket("gemini-4-5h", "5h", fraction)))["status"]

    def test_boolean_fractions_are_rejected(self):
        # bool is an int subclass, but the guard uses type() so True/False are dropped.
        for value in (True, False):
            with self.subTest(fraction=value):
                self.assertEqual(self._status_for(value), "UNKNOWN")

    def test_negative_fractions_are_rejected(self):
        for value in (-0.01, -1, -5.5):
            with self.subTest(fraction=value):
                self.assertEqual(self._status_for(value), "UNKNOWN")

    def test_fractions_above_one_are_rejected(self):
        for value in (1.0001, 1.5, 2, 100):
            with self.subTest(fraction=value):
                self.assertEqual(self._status_for(value), "UNKNOWN")

    def test_non_numeric_fractions_are_rejected(self):
        for value in (None, "0.5", "50%", [], {}, {"v": 0.5}, float("nan")):
            with self.subTest(fraction=repr(value)):
                self.assertEqual(self._status_for(value), "UNKNOWN")

    def test_decimal_fraction_is_rejected(self):
        self.assertEqual(self._status_for(Decimal("0.5")), "UNKNOWN")

    def test_missing_fraction_key_is_rejected(self):
        self.assertEqual(
            parse(gemini_group(make_bucket("gemini-4-5h", "5h")))["status"], "UNKNOWN"
        )

    def test_boundary_fractions_are_accepted(self):
        for value, expected_pct in ((0, 0.0), (0.0, 0.0), (1, 100.0), (1.0, 100.0), (0.5, 50.0)):
            with self.subTest(fraction=value):
                parsed = parse(gemini_group(make_bucket("gemini-4-5h", "5h", value)))
                self.assertEqual(parsed["status"], "partial")
                self.assertEqual(parsed["gemini"]["remaining_pct"], expected_pct)

    def test_negative_zero_is_accepted_as_zero(self):
        parsed = parse(gemini_group(make_bucket("gemini-4-5h", "5h", -0.0)))
        self.assertEqual(parsed["status"], "partial")
        self.assertEqual(parsed["gemini"]["remaining_pct"], 0.0)
        self.assertEqual(parsed["mode"], "RECOVERY")

    def test_one_invalid_bucket_does_not_discard_valid_sibling(self):
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", "bad"),
            make_bucket("gemini-4-7d", "7d", 0.55),
        ))
        gem = parsed["gemini"]
        self.assertIsNone(gem["5h"])
        self.assertEqual(gem["window_label"], "7d")
        self.assertEqual(gem["remaining_pct"], 55.0)

    def test_boolean_percentage_is_treated_as_a_number_by_posture_math(self):
        # Historical name retained. The baseline scored True as 1% (DEFECT-02);
        # after the fix bool percentages stay unknown instead of being scored.
        posture = agy_quota.evaluate_quota_posture({"gemini": {"remaining_pct": True}})
        self.assertEqual(posture["mode"], "NORMAL")
        self.assertFalse(posture["thin_hub_recommended"])


# --------------------------------------------------------------------------- #
# 6. CLI delegation: subprocess contract, timeout, errors
# --------------------------------------------------------------------------- #
class CliDelegationAndFailureTests(_TempRootMixin, unittest.TestCase):
    def _fetch(self, **run_kwargs):
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run", **run_kwargs) as run_mock:
                return agy_quota.fetch_agy_usage(timeout=3.0), run_mock

    def test_missing_cli_short_circuits_without_subprocess(self):
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(None, "missing_cli")):
            with patch.object(agy_quota.subprocess, "run", side_effect=AssertionError("must not run")) as run_mock:
                result = agy_quota.fetch_agy_usage()
        run_mock.assert_not_called()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "missing_cli")
        self.assertEqual(result["mode"], "NORMAL")
        self.assertFalse(result["thin_hub_recommended"])
        self.assertFalse(result["advisor_circuit_open"])
        self.assertEqual(result["gemini"]["remaining_pct"], None)

    def test_unpinned_cli_reason_is_propagated(self):
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(None, "unpinned_cli")):
            with patch.object(agy_quota.subprocess, "run", side_effect=AssertionError("must not run")):
                result = agy_quota.fetch_agy_usage()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "unpinned_cli")

    def test_subprocess_invocation_contract(self):
        result, run_mock = self._fetch(return_value=completed(dual_pool_payload()))
        self.assertEqual(result["status"], "ok")
        args, kwargs = run_mock.call_args
        self.assertEqual(args[0], [str(self.fake_bin), "usage", "--json"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["timeout"], 3.0)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertLessEqual(set(kwargs["env"]), set(agy_quota._ISOLATED_ENV_KEYS))
        self.assertIn("PATH", kwargs["env"])

    def test_timeout_maps_to_unknown_timeout(self):
        result, _ = self._fetch(side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=3))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "timeout")
        self.assertEqual(result["mode"], "NORMAL")

    def test_nonzero_exit_maps_to_cli_error(self):
        result, _ = self._fetch(return_value=completed(dual_pool_payload(), returncode=3))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "cli_error")

    def test_invalid_json_stdout_maps_to_invalid_response(self):
        result, _ = self._fetch(return_value=completed("<html>rate limited</html>"))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "invalid_response")

    def test_empty_stdout_maps_to_invalid_response(self):
        result, _ = self._fetch(return_value=completed(b""))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "invalid_response")

    def test_oserror_maps_to_cli_error(self):
        result, _ = self._fetch(side_effect=OSError("spawn failed"))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "cli_error")

    def test_runtime_error_maps_to_cli_error(self):
        result, _ = self._fetch(side_effect=RuntimeError("job object failure"))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "cli_error")

    def test_text_stdout_is_accepted(self):
        result, _ = self._fetch(return_value=completed(json.dumps(dual_pool_payload())))
        self.assertEqual(result["status"], "ok")

    def test_success_envelope_with_no_buckets_loses_posture_keys(self):
        # Historical name retained. The baseline CLI path lost the posture keys
        # (DEFECT-01); after the fix UNKNOWN keeps the complete response shape.
        result, _ = self._fetch(return_value=completed(make_payload(gemini_group())))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "invalid_response")
        self.assertIn("mode", result)
        self.assertIn("thin_hub_recommended", result)
        self.assertIn("advisor_circuit_open", result)


# --------------------------------------------------------------------------- #
# 7. Cache lifecycle: hit, corruption, expiry, failure isolation
# --------------------------------------------------------------------------- #
class CacheLifecycleTests(_TempRootMixin, unittest.TestCase):
    def _live_with_cli(self, payload_or_exc, **kwargs):
        run_kwargs = {"side_effect": payload_or_exc} if isinstance(payload_or_exc, BaseException) \
            else {"return_value": completed(payload_or_exc)}
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run", **run_kwargs) as run_mock:
                result = agy_quota.get_live_quota(data_root=self.data_root, **kwargs)
        return result, run_mock

    def test_first_call_fetches_and_writes_cache(self):
        result, run_mock = self._live_with_cli(dual_pool_payload())
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["cache_hit"])
        self.assertEqual(run_mock.call_count, 1)
        self.assertTrue(self.cache_file.is_file())
        stored = json.loads(self.cache_file.read_text(encoding="utf-8"))
        self.assertEqual(stored["status"], "ok")
        self.assertEqual(stored["gemini"]["remaining_pct"], 50.0)

    def _cache_only_call(self, **kwargs):
        """Read through the cache with the CLI fully disabled (hit or bust)."""
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(None, "missing_cli")):
            with patch.object(agy_quota.subprocess, "run", side_effect=AssertionError("cache miss")):
                return agy_quota.get_live_quota(data_root=self.data_root, **kwargs)

    def test_second_call_within_ttl_hits_cache_without_subprocess(self):
        first, _ = self._live_with_cli(dual_pool_payload())
        self.assertFalse(first["cache_hit"])
        second = self._cache_only_call(ttl_seconds=60.0)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(second["status"], "ok")
        self.assertEqual(second["gemini"]["remaining_pct"], 50.0)

    def test_force_refresh_bypasses_fresh_cache(self):
        self._live_with_cli(dual_pool_payload())
        refreshed, run_mock = self._live_with_cli(dual_pool_payload(gemini_5h=0.15), force_refresh=True)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(refreshed["cache_hit"])
        self.assertEqual(refreshed["gemini"]["remaining_pct"], 15.0)
        self.assertEqual(refreshed["mode"], "RECOVERY")

    def test_expired_cache_triggers_refetch(self):
        self.write_cache(agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.05)), age_seconds=120)
        result, run_mock = self._live_with_cli(dual_pool_payload(gemini_5h=0.75), ttl_seconds=60.0)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["gemini"]["remaining_pct"], 75.0)
        stored = json.loads(self.cache_file.read_text(encoding="utf-8"))
        self.assertEqual(stored["gemini"]["remaining_pct"], 75.0)

    def test_cache_uses_exact_file_clock_at_publication_boundary(self):
        import math
        self._live_with_cli(dual_pool_payload())
        stamp = self.cache_file.stat()
        # Windows can round the same timestamp differently in the two float APIs.
        with patch.object(agy_quota.time, "time",
                          return_value=math.nextafter(stamp.st_mtime, -math.inf)), \
                patch.object(agy_quota.time, "time_ns", return_value=stamp.st_mtime_ns):
            self.assertTrue(self._cache_only_call()["cache_hit"])

    def test_even_one_future_file_tick_is_refused(self):
        self._live_with_cli(dual_pool_payload())
        stamp = self.cache_file.stat()
        with patch.object(agy_quota.time, "time", return_value=stamp.st_mtime), \
                patch.object(agy_quota.time, "time_ns", return_value=stamp.st_mtime_ns - 100):
            self.assertFalse(self._cache_only_call()["cache_hit"])

    def test_future_dated_cache_is_not_served(self):
        self.write_cache(agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.05)), age_seconds=-120)
        result, run_mock = self._live_with_cli(dual_pool_payload(gemini_5h=0.65), ttl_seconds=60.0)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["gemini"]["remaining_pct"], 65.0)

    def test_zero_ttl_never_serves_cache(self):
        self.write_cache(agy_quota.parse_agy_usage(dual_pool_payload()))
        result, run_mock = self._live_with_cli(dual_pool_payload(gemini_5h=0.44), ttl_seconds=0.0)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["gemini"]["remaining_pct"], 44.0)

    def test_invalid_json_cache_is_ignored_and_repaired(self):
        self.write_cache("{ this is not json")
        result, run_mock = self._live_with_cli(dual_pool_payload())
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["status"], "ok")
        json.loads(self.cache_file.read_text(encoding="utf-8"))  # repaired payload parses

    def test_json_list_cache_is_ignored(self):
        self.write_cache([1, 2, 3])
        result, run_mock = self._live_with_cli(dual_pool_payload())
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["status"], "ok")

    def test_cache_with_unknown_status_is_not_served(self):
        self.write_cache({"status": "UNKNOWN", "reason": "timeout", "gemini": None, "claude_gpt": None})
        result, run_mock = self._live_with_cli(dual_pool_payload())
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["status"], "ok")

    def test_partial_cache_is_served_and_posture_is_recomputed(self):
        stale = agy_quota.parse_agy_usage(make_payload(
            gemini_group(make_bucket("gemini-4-5h", "5h", 0.10)),
        ))
        stale["mode"] = "NORMAL"
        stale["thin_hub_recommended"] = False
        self.write_cache(stale)
        result = self._cache_only_call(ttl_seconds=60.0)
        self.assertTrue(result["cache_hit"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["mode"], "RECOVERY")
        self.assertTrue(result["thin_hub_recommended"])

    def test_failed_fetch_does_not_write_cache(self):
        result, _ = self._live_with_cli(subprocess.TimeoutExpired(cmd="agy", timeout=3))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["reason"], "timeout")
        self.assertFalse(self.cache_file.exists())

    def test_parse_level_unknown_does_not_write_cache(self):
        result, _ = self._live_with_cli(make_payload(gemini_group()))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertFalse(self.cache_file.exists())

    def test_cache_write_failure_is_swallowed(self):
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run", return_value=completed(dual_pool_payload())):
                with patch.object(agy_quota.tempfile, "mkstemp", side_effect=OSError("disk full")):
                    result = agy_quota.get_live_quota(data_root=self.data_root)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["cache_hit"])
        self.assertFalse(self.cache_file.exists())

    def test_bom_prefixed_cache_is_tolerated(self):
        payload = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.35))
        self.write_cache("\ufeff" + json.dumps(payload))
        result = self._cache_only_call(ttl_seconds=60.0)
        self.assertTrue(result["cache_hit"])
        self.assertEqual(result["gemini"]["remaining_pct"], 35.0)

    def test_default_cache_path_uses_data_root_module(self):
        import agenthub_data_root

        with patch.object(agenthub_data_root, "resolve", return_value=self.data_root / "resolved"):
            with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
                with patch.object(agy_quota.subprocess, "run", return_value=completed(dual_pool_payload())):
                    result = agy_quota.get_live_quota()
        self.assertEqual(result["status"], "ok")
        self.assertTrue((self.data_root / "resolved" / "cache" / "agy_usage.json").is_file())

    def test_cache_hit_flag_is_reported_on_both_paths(self):
        fresh, _ = self._live_with_cli(dual_pool_payload())
        self.assertIn("cache_hit", fresh)
        self.assertFalse(fresh["cache_hit"])
        cached = self._cache_only_call()
        self.assertTrue(cached["cache_hit"])


# --------------------------------------------------------------------------- #
# 8. Known defects: required behavior, fixed in business code (markers removed)
# --------------------------------------------------------------------------- #
class KnownDefectProposedFixTests(_TempRootMixin, unittest.TestCase):
    """Each test below asserts the behavior the caller needs, not a weakened assertion.

    They were baseline defects documented with ``expectedFailure``; the markers
    were removed after the corresponding business-code fixes made them pass.
    """

    def test_defect_01_parse_unknown_carries_hub_posture_fields(self):
        """DEFECT-R16-A03-01: UNKNOWN from parse_agy_usage lacks mode/posture keys.

        Minimal repro: ``parse_agy_usage({})`` -> keys are only
        status/reason/gemini/claude_gpt. Through ``fetch_agy_usage`` the same
        UNKNOWN (SUCCESS envelope, zero valid buckets) also omits them, so
        ``ags_status.live_quota.mode`` disappears exactly when the CLI answered
        but returned nothing usable. Expected: every returned dict exposes
        mode / thin_hub_recommended / advisor_circuit_open.
        """
        parsed = agy_quota.parse_agy_usage({})
        self.assertEqual(parsed["status"], "UNKNOWN")
        self.assertIn("mode", parsed)
        self.assertIn("thin_hub_recommended", parsed)
        self.assertIn("advisor_circuit_open", parsed)

    def test_defect_01b_fetch_unknown_carries_hub_posture_fields(self):
        """DEFECT-R16-A03-01 (CLI path): identical gap via fetch_agy_usage."""
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run",
                              return_value=completed(make_payload(gemini_group()))):
                result = agy_quota.fetch_agy_usage()
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertIn("mode", result)

    def test_defect_02_boolean_percentage_is_rejected_by_posture_math(self):
        """DEFECT-R16-A03-02: bool passes isinstance() and is scored as 1%.

        Minimal repro: ``evaluate_quota_posture({"gemini": {"remaining_pct": True}})``
        returns RECOVERY/True instead of ignoring the non-numeric value.
        Expected: bools are treated like other invalid values (NORMAL, no thin
        hub, circuit closed), matching parse_agy_usage's own type() guard.
        """
        posture = agy_quota.evaluate_quota_posture(
            {"gemini": {"remaining_pct": True}, "claude_gpt": {"remaining_pct": False}}
        )
        self.assertEqual(posture["mode"], "NORMAL")
        self.assertFalse(posture["thin_hub_recommended"])
        self.assertFalse(posture["advisor_circuit_open"])

    def test_defect_03_structurally_corrupt_cache_does_not_crash(self):
        """DEFECT-R16-A03-03: a served cache with non-dict pools raises AttributeError.

        Minimal repro: cache file ``{"status": "ok", "gemini": "oops"}`` with a
        fresh mtime; ``get_live_quota(data_root=...)`` raises
        ``AttributeError: 'str' object has no attribute 'get'`` from
        ``evaluate_quota_posture`` because only OSError/ValueError are caught.
        Expected: unusable cache is ignored and a fresh CLI result is returned.
        """
        self.write_cache({"status": "ok", "gemini": "oops", "claude_gpt": "oops"})
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run",
                              return_value=completed(dual_pool_payload())) as run_mock:
                result = agy_quota.get_live_quota(data_root=self.data_root, ttl_seconds=60.0)
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["status"], "ok")

    def test_defect_04_duplicate_window_detail_matches_selected_margin(self):
        """DEFECT-R16-A03-04: duplicate window label leaves detail/summary inconsistent.

        Minimal repro: one 5h bucket at 0.20 followed by another 5h bucket at
        0.40. Summary stays 20.0 (tightest) while ``gemini["5h"]["remaining_pct"]``
        becomes 40.0 (last write). Expected: the per-window entry never reports a
        looser value than the selected summary for the same label.
        """
        parsed = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.20),
            make_bucket("gemini-4-5h", "5h", 0.40),
        ))
        gem = parsed["gemini"]
        self.assertEqual(gem["remaining_pct"], 20.0)
        self.assertEqual(gem["5h"]["remaining_pct"], 20.0)


# --------------------------------------------------------------------------- #
# 9. R17-C05: numeric/structural edge cases and UNKNOWN posture consumers
# --------------------------------------------------------------------------- #
class NumericAndStructuralEdgeCaseTests(unittest.TestCase):
    """真实反例：未知数值不得被转换成 0 或额度充足。"""

    INVALID_PCTS = (
        float("nan"), float("inf"), float("-inf"),
        -0.1, -1, 100.1, 1e9,
    )

    def test_invalid_posture_percentages_never_mean_normal(self):
        """NaN/Inf/负数/超范围比例在 posture 层必须视为未知，而不是 NORMAL/RECOVERY。"""
        for pct in self.INVALID_PCTS:
            with self.subTest(gemini_pct=repr(pct)):
                out = agy_quota.evaluate_quota_posture({
                    "gemini": {"remaining_pct": pct},
                    "claude_gpt": {"remaining_pct": None},
                })
                self.assertEqual(out["mode"], "UNKNOWN")
                self.assertIsNone(out["thin_hub_recommended"])
                self.assertIsNone(out["advisor_circuit_open"])

            with self.subTest(claude_pct=repr(pct)):
                out = agy_quota.evaluate_quota_posture({
                    "gemini": {"remaining_pct": None},
                    "claude_gpt": {"remaining_pct": pct},
                })
                self.assertEqual(out["mode"], "UNKNOWN")
                self.assertIsNone(out["thin_hub_recommended"])
                self.assertIsNone(out["advisor_circuit_open"])

    def test_negative_extreme_does_not_become_recovery(self):
        """负数不是“耗尽额度”，而是未知值；不得假造 RECOVERY 姿态。"""
        out = agy_quota.evaluate_quota_posture({
            "gemini": {"remaining_pct": -5.0},
            "claude_gpt": {"remaining_pct": -5.0},
        })
        self.assertEqual(out["mode"], "UNKNOWN")

    def test_invalid_nested_pool_types_do_not_crash_and_stay_unknown(self):
        # None / 空 dict 是 A11 既定的合法缺失（NORMAL），不在此列。
        for bad in ("oops", 5, [], [0.5], True):
            with self.subTest(bad=repr(bad)):
                out = agy_quota.evaluate_quota_posture({
                    "gemini": bad, "claude_gpt": bad,
                })
                self.assertEqual(out["mode"], "UNKNOWN")
                self.assertIsNone(out["thin_hub_recommended"])
                self.assertIsNone(out["advisor_circuit_open"])

    def test_illegal_nested_bucket_fields_are_ignored(self):
        payload = make_payload(
            gemini_group(
                make_bucket("gemini-4-5h", window=["5h"], fraction=0.5),
                make_bucket("gemini-4-7d", "7d", {"value": 0.5}),
            ),
            claude_group(
                make_bucket("claude-sonnet-5h", "5h", 0.05),
            ),
        )
        out = agy_quota.parse_agy_usage(payload)
        self.assertIsNone(out["gemini"]["5h"])
        self.assertIsNone(out["gemini"]["7d"])
        self.assertEqual(out["claude_gpt"]["remaining_pct"], 5.0)
        self.assertEqual(out["status"], "partial")

    def test_duplicate_window_keeps_tightest_even_when_invalid_first(self):
        out = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", "bad"),
            make_bucket("gemini-4-5h", "5h", 0.20),
        ))
        self.assertEqual(out["gemini"]["window_label"], "5h")
        self.assertEqual(out["gemini"]["remaining_pct"], 20.0)
        self.assertEqual(out["gemini"]["5h"]["remaining_pct"], 20.0)

    def test_duplicate_window_keeps_tightest_even_when_tighter_is_last(self):
        out = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.80),
            make_bucket("gemini-4-5h", "5h", 0.20),
        ))
        self.assertEqual(out["gemini"]["remaining_pct"], 20.0)
        self.assertEqual(out["gemini"]["5h"]["remaining_pct"], 20.0)

    def test_single_missing_window_pool_is_partial_not_unknown(self):
        out = parse(gemini_group(
            make_bucket("gemini-4-5h", "5h", 0.5),
        ))
        self.assertEqual(out["status"], "partial")
        self.assertIsNone(out["gemini"]["7d"])
        self.assertEqual(out["gemini"]["remaining_pct"], 50.0)


class CorruptCacheEdgeCaseTests(_TempRootMixin, unittest.TestCase):
    """损坏/伪造缓存不得提供假资格；未知对象必须走 refetch。"""

    def _live(self):
        with patch.object(agy_quota, "_resolve_pinned_agy", return_value=(self.fake_bin, None)):
            with patch.object(agy_quota.subprocess, "run",
                              return_value=completed(dual_pool_payload())) as run_mock:
                return agy_quota.get_live_quota(data_root=self.data_root, ttl_seconds=60.0), run_mock

    def _assert_refetched(self, cached_payload):
        self.write_cache(cached_payload)
        out, run_mock = self._live()
        self.assertEqual(run_mock.call_count, 1)
        self.assertFalse(out["cache_hit"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["gemini"]["remaining_pct"], 50.0)

    def test_cache_with_nan_pool_is_refetched(self):
        cached = agy_quota.parse_agy_usage(dual_pool_payload())
        cached["gemini"]["remaining_pct"] = float("nan")
        text = json.dumps(cached).replace("NaN", '"NaN"')  # 明确构造 JSON 可读的非法值
        self._assert_refetched(text)

    def test_cache_with_infinity_pool_is_refetched(self):
        cached = agy_quota.parse_agy_usage(dual_pool_payload())
        cached["claude_gpt"]["remaining_pct"] = float("inf")
        text = json.dumps(cached).replace("Infinity", '"Infinity"')
        self._assert_refetched(text)

    def test_cache_with_invalid_nested_pool_type_is_refetched(self):
        cached = agy_quota.parse_agy_usage(dual_pool_payload())
        cached["gemini"]["5h"] = "healthy"
        self._assert_refetched(cached)

    def test_cache_with_invalid_posture_is_recomputed(self):
        cached = agy_quota.parse_agy_usage(dual_pool_payload(gemini_5h=0.1))
        cached["mode"] = "NORMAL"
        cached["thin_hub_recommended"] = False
        self.write_cache(cached)
        out = agy_quota.get_live_quota(data_root=self.data_root, ttl_seconds=60.0)
        # 现有 cached.update(posture) 必须覆盖伪造字段；测试确认这个覆盖链未断。
        self.assertTrue(out["cache_hit"])
        self.assertEqual(out["mode"], "RECOVERY")
        self.assertTrue(out["thin_hub_recommended"])


class UnknownQuotaAdmissionTests(unittest.TestCase):
    """D05: an UNKNOWN quota is a routing signal, never execution authorization.

    ``agy_quota`` intentionally renders a failed fetch as ``status="UNKNOWN"``
    while absent pools still produce ``mode="NORMAL"`` (the frozen v0.6.1
    acceptance test asserts that mapping). The consumer therefore has to treat
    the reading as untrusted instead of inferring a healthy pool from the mode.
    """

    @staticmethod
    def _unknown() -> dict:
        return agy_quota.parse_agy_usage({})

    @staticmethod
    def _healthy() -> dict:
        return {
            "status": "ok",
            "gemini": {"remaining_pct": 90.0},
            "claude_gpt": {"remaining_pct": 90.0},
        }

    @staticmethod
    def _low() -> dict:
        return {
            "status": "ok",
            "gemini": {"remaining_pct": 24.0},
            "claude_gpt": {"remaining_pct": 18.0},
        }

    def _route(self, quota, **overrides):
        params = {
            "provider": "antigravity-cli",
            "model": "claude-sonnet-5-5-medium",
            "role": "review",
            "needs_review": True,
            "live_quota": quota,
        }
        params.update(overrides)
        with tempfile.TemporaryDirectory() as td:
            return model_routing.resolve_provider_and_model(project=Path(td), **params)

    def test_unknown_quota_blocks_high_risk_advisor_route(self):
        unknown = self._unknown()
        self.assertEqual(unknown["status"], "UNKNOWN")
        # agy_quota 自身保持 A11 语义：UNKNOWN + 合法缺失 -> NORMAL。
        self.assertEqual(unknown["mode"], "NORMAL")
        self.assertFalse(unknown["advisor_circuit_open"])

        route = self._route(unknown)
        self.assertFalse(route["ok"], "UNKNOWN 配额不应被当成可执行资格")
        self.assertTrue(route["blocked"], "UNKNOWN 配额应触发阻断")
        self.assertFalse(route["execution_authorized"])
        self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_UNKNOWN")
        self.assertFalse(route["quota_known"])
        self.assertEqual(route["quota_mode"], "NORMAL")
        self.assertEqual(route["model_router"]["code"], "ADVISOR_QUOTA_UNKNOWN")
        self.assertEqual(route["model_router"]["selection_source"], "quota_unknown_fail_closed")
        # 路由建议保留，但明确标注仅为建议，不是执行授权。
        self.assertTrue(route["routing_advice"]["advisory_only"])
        self.assertEqual(route["routing_advice"]["model"], "claude-sonnet-5-5-medium")

    def test_unknown_quota_blocks_automatic_high_risk_route(self):
        route = self._route(self._unknown(), provider="auto", model="auto")
        self.assertTrue(route["blocked"])
        self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_UNKNOWN")
        self.assertEqual(route["routing_advice"]["model"], "claude-sonnet-5-5-medium")
        self.assertEqual(route["cost_tier"], "review_or_high_risk")

    def test_override_booleans_cannot_authorize_unknown_quota(self):
        cases = (
            {"force_override": True},
            {"override_quota_gate": True},
            {"force_override": True, "override_quota_gate": True},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                route = self._route(self._unknown(), **overrides)
                self.assertTrue(route["blocked"])
                self.assertFalse(route["execution_authorized"])
                self.assertTrue(route["override_requested"])
                self.assertFalse(route["override_applied"])
                self.assertFalse(route["model_router"]["quota_override"])

    def test_empty_quota_mapping_blocks_advisor_route(self):
        route = self._route({})
        self.assertTrue(route["blocked"])
        self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_UNKNOWN")
        self.assertFalse(route["execution_authorized"])

    def test_partial_reading_without_advisor_pool_blocks_advisor_route(self):
        partial = {
            "status": "partial",
            "gemini": {"remaining_pct": 80.0},
            "claude_gpt": {"remaining_pct": None},
        }
        route = self._route(partial)
        self.assertTrue(route["blocked"])
        self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_UNKNOWN")
        self.assertFalse(route["execution_authorized"])

        # 同一份 partial 读数只影响 advisor 路由，普通编码路由照常。
        coding = self._route(
            partial,
            provider="auto",
            model="auto",
            role="coding",
            needs_review=False,
        )
        self.assertTrue(coding["ok"])
        self.assertTrue(coding["execution_authorized"])
        # 读数本身可用（Gemini 池已测），只是 advisor 池缺失。
        self.assertTrue(coding["quota_known"])

    def test_invalid_numeric_posture_blocks_advisor_route(self):
        for pct in (float("nan"), True, -1.0, 1000.0):
            with self.subTest(pct=pct):
                quota = {
                    "status": "ok",
                    "gemini": {"remaining_pct": 90.0},
                    "claude_gpt": {"remaining_pct": pct},
                }
                route = self._route(quota)
                self.assertTrue(route["blocked"])
                self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_UNKNOWN")

    def test_measured_healthy_quota_still_authorizes_advisor_route(self):
        route = self._route(self._healthy())
        self.assertTrue(route["ok"])
        self.assertTrue(route["execution_authorized"])
        self.assertTrue(route["quota_known"])
        self.assertEqual(route["model"], "claude-sonnet-5-5-medium")
        self.assertFalse(route["model_router"]["quota_override"])
        self.assertFalse(route["routing_advice"]["advisory_only"])

    def test_measured_low_pool_opens_circuit_without_authorization(self):
        route = self._route(self._low())
        self.assertTrue(route["blocked"])
        self.assertEqual(route["reason_code"], "ADVISOR_QUOTA_CIRCUIT_OPEN")
        self.assertFalse(route["execution_authorized"])
        self.assertTrue(route["quota_known"])
        self.assertEqual(route["quota_mode"], "THIN_HUB")
        self.assertTrue(route["routing_advice"]["advisory_only"])

    def test_override_can_only_relax_a_measured_low_pool(self):
        route = self._route(self._low(), force_override=True)
        self.assertFalse(route["blocked"])
        self.assertTrue(route["execution_authorized"])
        self.assertTrue(route["quota_known"])
        self.assertTrue(route["override_requested"])
        self.assertTrue(route["override_applied"])
        self.assertTrue(route["model_router"]["quota_override"])

    def test_local_codex_route_is_immune_to_unknown_advisor_quota(self):
        local = self._route(self._unknown(), provider="codex", model="codex-local", role="coding")
        self.assertTrue(local["ok"])
        self.assertTrue(local["execution_authorized"])
        self.assertEqual(local["provider"], "codex")
        self.assertEqual(local["model"], "codex-local")
        self.assertFalse(local["quota_known"])

        codex_review = self._route(self._unknown(), provider="codex", model="gpt-6.1-sol")
        self.assertTrue(codex_review["ok"])
        self.assertTrue(codex_review["execution_authorized"])

    def test_lightweight_neon_default_is_immune_to_unknown_quota(self):
        route = self._route(self._unknown(), provider="auto", model="auto", role="docs", needs_review=False)
        self.assertTrue(route["ok"])
        self.assertTrue(route["execution_authorized"])
        self.assertEqual(route["model"], "gemini-4-neon-medium")
        self.assertEqual(route["cost_tier"], "lightweight")

    def test_explicit_carbon_selection_is_immune_to_unknown_quota(self):
        route = self._route(
            self._unknown(),
            model="gemini-4-carbon-medium",
            role="docs",
            needs_review=False,
        )
        self.assertTrue(route["ok"])
        self.assertTrue(route["execution_authorized"])
        self.assertEqual(route["model"], "gemini-4-carbon-medium")
        self.assertEqual(route["model_router"]["selection_source"], "explicit")


if __name__ == "__main__":
    unittest.main(verbosity=2)
