#!/usr/bin/env python3
"""Synthetic checks only; no real-match scores or forecasts in this fixture."""
import copy
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from historical_score import REGULATION_SCOPE, score_documents


class Scoring(unittest.TestCase):
    def setUp(self):
        self.f = {"fixtures": [
            {"fixture_id": "f1", "group": "different-strength", "competition_tier": "elite",
             "samples": [
                 {"seed": 1, "score_90": [2, 0], "home_stats": {"shots": 5}},
                 {"seed": 2, "score_90": [2, 0], "home_stats": {"shots": 7}},
                 {"seed": 3, "score_90": [1, 1], "home_stats": {"shots": 6}},
             ], "baselines": {"elo": {"wdl": [0.7, 0.2, 0.1]}, "poisson": [0.5, 0.0, 0.5]}},
            {"fixture_id": "f2", "group": "different-strength", "competition_tier": "elite",
             "score_scope": REGULATION_SCOPE, "samples": [[0, 1], [0, 1], [0, 1]]},
            {"fixture_id": "f3", "group": "missing", "samples": []},
            {"fixture_id": "f5", "samples": [{"score_90": [2, 2]}]},
        ]}
        self.r = {"fixtures": [
            {"fixture_id": "f1", "score_90": [1, 1], "score_after_extra_time": [2, 1],
             "penalties": [4, 3], "home_stats_90": {"shots": 9}},
            {"fixture_id": "f2", "score_90": [0, 4]},
            {"fixture_id": "f3", "score_90": [0, 1]},
            {"fixture_id": "f4", "score_90": [0, 0]},
            {"fixture_id": "f5", "final_score": [2, 1], "score_after_extra_time": [2, 1]},
        ]}

    def test_wdl_and_score_formulas(self):
        out = score_documents(self.f, self.r, 30)
        row = out["fixtures"][0]
        p = row["probability_wdl"]
        self.assertEqual(p, [2.5/4.5, 1.5/4.5, 0.5/4.5])
        m = row["metrics"]
        self.assertAlmostEqual(m["wdl_brier"], p[0]**2 + (p[1]-1)**2 + p[2]**2)
        self.assertAlmostEqual(m["wdl_log_loss"], -math.log(1.5/4.5))
        self.assertEqual(m["wdl_accuracy"], 0)
        self.assertAlmostEqual(m["goal_mae_per_team"], (2/3+2/3)/2)
        self.assertAlmostEqual(m["total_goals_mae"], 0.0)
        self.assertAlmostEqual(m["goal_difference_mae"], 4/3)
        self.assertEqual(m["exact_score_mode_accuracy"], 0)
        self.assertEqual(row["observed_score_90"], [1, 1])
        self.assertEqual(row["observed_wdl"], "draw")
        s = out["overall"]
        self.assertEqual(s["fixtures"], 2)
        self.assertEqual(s["mc_runs_not_independent_fixtures"], 6)
        self.assertEqual(s["scores"]["wdl_accuracy"]["value"], 0.5)
        self.assertEqual(out["by"]["competition_tier"]["elite"]["fixtures"], 2)
        self.assertEqual([x["reason"] for x in out["coverage"]["not_scored"]],
                         ["no_completed_regulation_samples", "no_frozen_forecast",
                          "regulation_result_unavailable"])

    def test_optional_metrics_and_paired_baselines(self):
        s = score_documents(self.f, self.r, 30)["overall"]
        self.assertEqual(s["stats_90"]["home"]["shots"],
                         {"official_fixtures": 1, "forecast_fixtures": 1,
                          "paired_fixtures": 1, "mae": 3, "status": "paired"})
        self.assertEqual(s["stats_90"]["away"]["xg"]["status"], "unavailable")
        self.assertIsNone(s["stats_90"]["away"]["xg"]["mae"])
        self.assertEqual(s["comparators"]["elo"]["paired_fixtures"], 1)
        self.assertEqual(s["comparators"]["elo"]["baseline"]["wdl_brier"]["defined_fixtures"], 1)
        poison = s["comparators"]["poisson"]["baseline"]["wdl_log_loss"]
        self.assertIsNone(poison["value"])
        self.assertEqual(poison["infinite_fixtures"], 1)

    def test_forecast_statistics_requires_all_seeds(self):
        del self.f["fixtures"][0]["samples"][2]["home_stats"]
        s = score_documents(self.f, self.r, 0)
        shots = s["fixtures"][0]["stats_90"]["home"]["shots"]
        self.assertEqual(shots["sample_values"], 2)
        self.assertIsNone(shots["forecast_mean"])
        self.assertIsNone(shots["absolute_error"])
        self.assertEqual(s["overall"]["stats_90"]["home"]["shots"]["paired_fixtures"], 0)

    def test_bootstrap_uses_fixtures_not_seeds(self):
        a = score_documents(self.f, self.r, 40)
        b = score_documents(self.f, self.r, 40)
        self.assertEqual(a, b)
        self.assertIsNotNone(a["overall"]["scores"]["goal_mae_per_team"]["fixture_cluster_ci95"])
        for row in self.f["fixtures"][:2]:
            row["cluster_id"] = "same-fixture-family"
        c = score_documents(self.f, self.r, 40)
        self.assertEqual(c["overall"]["fixture_clusters"], 1)
        self.assertIsNone(c["overall"]["scores"]["goal_mae_per_team"]["fixture_cluster_ci95"])

    def test_group_and_calibration_and_ties(self):
        f = {"fixtures": [{"fixture_id": "t", "score_scope": REGULATION_SCOPE,
                           "samples": [[2, 1], [0, 0], [0, 1]]}]}
        r = {"fixtures": [{"fixture_id": "t", "score_90": [0, 1]}]}
        out = score_documents(f, r, 0)
        s = out["overall"]
        self.assertAlmostEqual(s["scores"]["wdl_accuracy"]["value"], 1/3)
        self.assertAlmostEqual(s["scores"]["exact_score_mode_accuracy"]["value"], 1/3)
        p = s["calibration"]["away"]["bins"][1]
        self.assertEqual(p["fixtures"], 1)
        self.assertAlmostEqual(p["mean_predicted"], 1/3)
        self.assertEqual(p["observed_frequency"], 1.0)
        self.assertAlmostEqual(s["calibration"]["away"]["ece"], 2/3)

    def test_empty_or_malformed_refusal(self):
        empty = score_documents({"fixtures": []}, self.r, 40)
        self.assertIsNone(empty["overall"]["scores"])
        self.assertEqual(empty["overall"]["status"], "unavailable_no_scored_fixtures")
        duplicate = copy.deepcopy(self.f)
        duplicate["fixtures"].append(duplicate["fixtures"][0])
        with self.assertRaisesRegex(ValueError, "duplicate fixture"):
            score_documents(duplicate, self.r, 1)
        unlabeled = copy.deepcopy(self.f)
        del unlabeled["fixtures"][1]["score_scope"]
        with self.assertRaisesRegex(ValueError, "unlabeled score pair"):
            score_documents(unlabeled, self.r, 1)
        self.f["fixtures"][0]["samples"][0]["score_90"] = [True, 1]
        with self.assertRaisesRegex(ValueError, "nonnegative integer"):
            score_documents(self.f, self.r, 1)

    def test_cli_digests(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            f, r, o = [d / (name + ".json") for name in ("f", "r", "o")]
            f.write_text(json.dumps(self.f))
            r.write_text(json.dumps(self.r))
            cmd = [sys.executable, "-B", str(Path(__file__).with_name("historical_score.py")),
                   "--forecasts", str(f), "--results", str(r), "--out", str(o), "--bootstrap", "0"]
            subprocess.run(cmd, check=True, capture_output=True)
            v = json.loads(o.read_bytes())
            self.assertEqual(v["document_sha256"]["frozen_forecasts"],
                             hashlib.sha256(f.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
