import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from historical_preflight import audit, checked_root, compile_gate, fixture_order, seed, STRATA

class AuditTests(unittest.TestCase):
    def test_frozen_seeds(self):
        self.assertEqual(seed("uefa:2039970", 7), seed("uefa:2039970", 7))
        self.assertEqual(20, len({seed("uefa:2039970", i) for i in range(20)}))
        self.assertNotEqual(seed("uefa:2039970", 7), seed("uefa:2039971", 7))
        self.assertEqual(fixture_order("x"), fixture_order("x"))

    def test_guard_when_input_ready_but_unsupported(self):
        sample={"fixture_id":"test:one","stratum":"big_five","evidence":[],"source_gaps":[]}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"match.json"
            path.write_text(json.dumps({"fixture_id":"test:one"}))
            with patch("historical_preflight.mi.validate", return_value={"coverage":{},"kickoff_at":"2025-10-26T15:15:00Z","blockers":[],"status":"input_ready"}):
                r=compile_gate(sample,path,None)
        self.assertEqual("blocked",r["status"])
        self.assertIn("runtime not certified",r["blockers"][0])

    def test_manifest_separates_answers(self):
        root=checked_root()
        p=root/"experiments/historical_inputs/cohort_pilot.json"
        raw=json.loads(p.read_bytes())
        raw["candidates"][0]["score_90"]=[2,0]
        with tempfile.TemporaryDirectory() as d:
            m=Path(d)/"candidate.json"
            m.write_text(json.dumps(raw))
            with self.assertRaisesRegex(ValueError,"unsupported"):
                audit(root,m,root/"src/database/src/data/database.db")

    def test_contract_covers_all_ten_strata(self):
        self.assertEqual(len(set(STRATA)),10)

if __name__=="__main__":
    unittest.main()
