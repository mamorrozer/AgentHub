# -*- coding: utf-8 -*-
"""Synthetic tests for the R17-E06 domestic resource declaration."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from agenthub_ext import domestic_resources as dr
from agenthub_model_router import catalog as catalog_mod

ROOT = Path(__file__).resolve().parents[1]


class DomesticResourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = dr.load(ROOT / "config" / "r17_e06_domestic_resources.json")

    def test_schema_and_counts(self):
        self.assertEqual(self.document["schema"], dr.SCHEMA)
        self.assertEqual(len(self.document["resources"]), 8)
        self.assertEqual(len(self.document["catalog_services"]), 11)
        self.assertEqual(len(self.document["local_http_observations"]), 6)
        summary = dr.summary(self.document)
        self.assertEqual(summary["models"], 41)
        self.assertEqual(summary["do_not_integrate"], 6)

    def test_no_credential_shaped_fields(self):
        self.assertEqual(dr._contains_secret(self.document), [])

    def test_no_absolute_windows_paths(self):
        self.assertNotRegex(json.dumps(self.document, ensure_ascii=False), r"(?i)\b[A-Z]:\\")

    def test_real_model_ids_are_present(self):
        ids = {model["model_id"] for resource in self.document["resources"]
               for model in resource["models"]}
        for model_id in ("deepseek-flash", "deepseek-v4-pro", "hy4-flash", "hy4",
                         "doubao-seed-2-1-pro-260915", "doubao-seed-evolving",
                         "person-deepseek-v4-1-flash-261017", "seed-lite-7b",
                         "glm-5.1", "kimi-k2.5"):
            self.assertIn(model_id, ids)

    def test_every_resource_names_unknowns(self):
        for resource in self.document["resources"]:
            self.assertTrue(resource["unknowns"], resource["resource_id"])
            self.assertTrue(resource["acceptance_preconditions"], resource["resource_id"])

    def test_e02_export_is_flat_and_excludes_unsupported(self):
        exported = dr.to_e02_descriptors(self.document)
        self.assertEqual(exported["schema"], dr.E02_SCHEMA)
        self.assertEqual(len(exported["resources"]), 43)
        self.assertFalse(any(item["eligibility"] == "DO_NOT_INTEGRATE"
                             for item in exported["resources"]))
        by_id = {item["descriptor_id"]: item for item in exported["resources"]}
        self.assertIn("deepseek-official-api#deepseek-flash", by_id)
        self.assertIn("doubao-cli#person-deepseek-v4-1-flash-261017", by_id)
        self.assertIn("workbuddy-cn-desktop-handoff", by_id)
        self.assertTrue(by_id["deepseek-official-api#deepseek-flash"]["eligible_for_e02"])
        self.assertTrue(by_id["deepseek-official-api#deepseek-flash"]["requires_manual_step"])
        self.assertFalse(by_id["deepseek-via-claude-code#deepseek-flash"]["eligible_for_e02"])
        self.assertTrue(by_id["deepseek-official-api#deepseek-flash"]["evidence_ref"].startswith(
            "config/r17_e06_domestic_resources.json#"))

    def test_checked_in_e02_export_matches_generator(self):
        path = ROOT / "config" / "r17_e02_domestic_resource_descriptors.json"
        checked_in = json.loads(path.read_text(encoding="utf-8-sig"))
        self.assertEqual(checked_in, dr.to_e02_descriptors(self.document))

    def test_catalog_candidates_normalize_and_stay_inactive(self):
        view = dr.catalog_candidates(self.document)
        self.assertEqual(view["schema"], dr.CATALOG_VIEW_SCHEMA)
        self.assertEqual(len(view["services"]), 11)
        for service in view["services"]:
            self.assertEqual(service["availability"], "UNKNOWN")
            self.assertFalse(service["execution"]["verified"])
            self.assertFalse(service["execution"]["auto_executable"])
            self.assertEqual(service["execution"]["scope"], "DISCOVERY_ONLY")
            self.assertTrue(service["service_id"])
            self.assertIn(service["channel_kind"], catalog_mod.identity.CHANNEL_KINDS)

    def test_catalog_models_are_declared_on_resources(self):
        declared = {(resource["client_id"], model["model_id"])
                    for resource in self.document["resources"]
                    for model in resource["models"]}
        for service in self.document["catalog_services"]:
            self.assertIn((service["client_id"], service["model_id"]), declared,
                          "catalog service %s/%s has no resource model"
                          % (service["client_id"], service["model_id"]))

    def test_unsupported_local_http_is_loopback_and_reasoned(self):
        for item in self.document["local_http_observations"]:
            self.assertTrue(item["endpoint"].startswith("http://127.0.0.1:"))
            self.assertEqual(item["eligibility"], "DO_NOT_INTEGRATE")
            self.assertTrue(item["reason"])

    def test_rejects_credential_field(self):
        broken = copy.deepcopy(self.document)
        broken["resources"][0]["api_key"] = "not-a-real-key"
        with self.assertRaises(dr.DomesticResourceError):
            dr.validate(broken)

    def test_rejects_available_discovery_entry(self):
        broken = copy.deepcopy(self.document)
        broken["catalog_services"][0]["availability"] = "AVAILABLE"
        with self.assertRaises(dr.DomesticResourceError):
            dr.validate(broken)

    def test_rejects_duplicate_resource_id(self):
        broken = copy.deepcopy(self.document)
        broken["resources"].append(copy.deepcopy(broken["resources"][0]))
        with self.assertRaises(dr.DomesticResourceError):
            dr.validate(broken)

    def test_rejects_model_service_without_models(self):
        broken = copy.deepcopy(self.document)
        broken["resources"][0]["models"] = []
        with self.assertRaises(dr.DomesticResourceError):
            dr.validate(broken)


if __name__ == "__main__":
    unittest.main()