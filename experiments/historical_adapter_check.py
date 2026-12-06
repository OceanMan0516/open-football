#!/usr/bin/env python3
"""Negative test against compiled Rust wrapper; inputs intentionally invalid, runs no match."""
import json, os, pathlib, subprocess, sys, tempfile

binary = pathlib.Path(sys.argv[1]).resolve()
db = "4e502a69722aa0e41197697683a3256e23493597d2f86a2528ed719bbee4eea1"
with tempfile.TemporaryDirectory() as folder:
    folder = pathlib.Path(folder)
    inp, receipt = folder / "late.json", folder / "receipt.json"
    roster = {"formation":"T433","starters":[],"bench":[]}
    inp.write_text(json.dumps({"schema":"open-football-native-lineups/v1",
        "fixture_id":"adapter-test:late-proof","date":"2025-10-26",
        "kickoff_utc":"2025-10-26T15:15:00Z","lineups_published_utc":"2025-10-26T15:16:00Z",
        "ratings_snapshot_utc":"2025-10-25T00:00:00Z","source_url":"https://example.invalid",
        "source_sha256":"1"*64,"database_sha256":db,
        "home":dict(roster,club_id=1715),"away":dict(roster,club_id=1708)}))
    result = subprocess.run([str(binary),"native-match","1715","1708","1","2025-10-26",str(receipt),
       "--lineups",str(inp),"--validate-lineups-only"], capture_output=True,text=True,timeout=15,
       env=dict(os.environ,OPEN_FOOTBALL_VERIFIED_DB_SHA256=db))
    if result.returncode == 0 or receipt.exists() or "timestamps do not qualify" not in result.stderr:
        raise RuntimeError("failed to reject after-kickoff input: "+result.stderr)
    print(json.dumps({"late_input_rejected":True,"simulation_executed":False,"reason":result.stderr.strip()}))
