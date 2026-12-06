#!/usr/bin/env python3
import copy
import gzip
import json
from pathlib import Path
import tempfile
import unittest

import match_input as M


class MatchInputTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.db = root / "db.gz"
        self.input = root / "input.json"
        db = dict(players=[], clubs=[], leagues=[dict(id=1, enabled=True)])
        document = Path(__file__).parent / "match_input_examples/real_madrid_barcelona_20251026.json"
        self.fixture = M.read(document)
        self.fixture["sources"] = [
            dict(id="line", kind="official_prematch", url="https://example.org/line",
                 available_at="2025-10-26T14:50:00Z", published_date="2025-10-26"),
            dict(id="db", kind="native_archive", url="https://example.org/db",
                 available_at="2025-10-25T23:59:00Z", published_date="2025-10-25"),
        ]
        self.fixture["metadata_source"] = "line"
        self.fixture["native_database"]["snapshot_source"] = "db"
        for s, side in enumerate(("home", "away"), 1):
            t = self.fixture[side]
            t["roster_source"] = "line"
            t["formation"] = dict(value="4-3-3", source="line")
            t["coach"] = dict(value=f"Test Coach {s}", source="line")
            t["instructions"] = dict(value=[], source="line")
            t["bench"] = t["bench"][:1]
            for i, p in enumerate(t["starters"] + t["bench"], 1):
                p["native_player_id"] = i + 100*s
                p["rated_ca"] = dict(value=155, source="db", origin="provider_estimate")
                p["position"] = dict(value="GK" if i == 1 else "MC", source="line", origin="published")
                db["players"].append(dict(id=p["native_player_id"], club_id=t["native_club_id"]))
            db["clubs"].append(dict(id=t["native_club_id"], teams=[{"team_type":"Main","league_id":1}]))
        with gzip.open(self.db, "wt", encoding="utf-8") as f:
            json.dump(db, f)
        self.fixture["native_database"]["sha256"] = M.digest(self.db)
        self.input.write_text(json.dumps(self.fixture), encoding="utf-8")

    def test_ready_and_known_gaps(self):
        r = M.validate(self.fixture, self.db)
        self.assertEqual(r["status"], "input_ready")
        self.assertEqual(r["coverage"]["home"]["native_registration_matches"], 12)
        d = copy.deepcopy(self.fixture)
        d["away"]["starters"][4]["rated_ca"] = None
        self.assertEqual(M.validate(d, self.db)["status"], "blocked")

    def test_temporal_or_identity_leakage_rejected(self):
        for mutation in (
            lambda d: d["sources"][0].update(available_at=d["kickoff_at"]),
            lambda d: d["sources"][0].update(published_date="2025-10-27"),
            lambda d: d.update(cutoff_at=d["kickoff_at"]),
            lambda d: d["home"]["starters"][2].update(native_player_id=d["away"]["starters"][4]["native_player_id"]),
            lambda d: d["home"].update(final_score=3),
            lambda d: d.update(native_database=dict(sha256="0"*64, snapshot_source="db")),
        ):
            d = copy.deepcopy(self.fixture)
            mutation(d)
            with self.assertRaises(ValueError):
                M.validate(d, self.db)

    def test_score_is_separate_and_clock_checked(self):
        p = dict(fixture_id=self.fixture["fixture_id"], match_input_sha256=M.digest(self.input), mode="prospective",
                 sealed_at="2025-10-26T15:14:59.5Z", engine_commit="b"*40,
                 p_home=0.5, p_draw=0.3, p_away=0.2)
        o = dict(fixture_id=self.fixture["fixture_id"], finished_at="2025-10-26T17:00:00Z",
                 home_goals=0, away_goals=0, source="https://example.org/fulltime")
        out = M.score(self.fixture, p, o, self.input)
        self.assertAlmostEqual(out["multiclass_brier"], 0.78)
        self.assertFalse(out["prospective_timestamp_independently_verified"])
        p["sealed_at"] = self.fixture["kickoff_at"]
        with self.assertRaises(ValueError):
            M.score(self.fixture, p, o, self.input)
        p["mode"] = "historical_reconstruction"
        self.assertEqual(M.score(self.fixture, p, o, self.input)["mode"], "historical_reconstruction")
        p["match_input_sha256"] = "0"*64
        with self.assertRaises(ValueError):
            M.score(self.fixture, p, o, self.input)

    def test_real_fixture_remains_blocked(self):
        p = Path(__file__).parent / "match_input_examples/real_madrid_barcelona_20251026.json"
        result = M.validate(M.read(p))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["coverage"]["home"]["starters"], 11)
        self.assertEqual(result["coverage"]["away"]["starters"], 11)


if __name__ == "__main__":
    unittest.main()
