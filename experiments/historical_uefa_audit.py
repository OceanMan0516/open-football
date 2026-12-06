#!/usr/bin/env python3
"""Coverage-only pregame intake audit. Never reads results or runs the engine."""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import unicodedata

from match_input import dt, keys, must, read

DEFAULT_DB = Path("src/database/src/data/database.db")
DEFAULT_CASES = Path("experiments/match_input_uefa_candidates.json")


def normalize(value):
    return "".join(c for c in unicodedata.normalize("NFD", value.casefold()) if c.isalnum())


def audit(doc, db_path):
    keys(doc, ("selection", "scope", "cases"))
    cases = doc["cases"]
    must(len(cases) == 4 and len({c["id"] for c in cases}) == 4, "expected four fixed cases")
    with gzip.open(db_path, "rt", encoding="utf-8") as handle:
        db = json.load(handle)
    with db_path.open("rb") as handle:
        db_sha = hashlib.file_digest(handle, "sha256").hexdigest()
    name_to_rows = defaultdict(dict)
    for row in db["players"]:
        for alias in (row.get("nickname"), (row["first_name"] + " " + row["last_name"]).strip()):
            if alias:
                name_to_rows[normalize(alias)][row["id"]] = row
    receipts = []
    for c in cases:
        keys(c, ("id", "competition", "stage", "kickoff_utc", "venue", "venue_zone", "venue_treatment",
                 "lineups_url", "kickoff_source_url", "document_printed_clock",
                 "lineups_published_utc", "ratings_snapshot_utc", "home", "away"))
        must(c["stage"] == "final" and c["id"].startswith("uefa:"), "unexpected fixture type")
        kick = dt(c["kickoff_utc"])
        match_id = c["id"].split(":")[1]
        must(c["lineups_url"].startswith("https://www.uefa.com/newsfiles/")
             and c["lineups_url"].endswith(f"/{match_id}_LU.pdf"), "only published UEFA lineup sheets")
        for k in ("lineups_published_utc", "ratings_snapshot_utc"):
            if c[k] is not None:
                must(dt(c[k]) < kick, f"{k} must be strictly before kickoff")
        rr = {k: c[k] for k in ("id", "competition", "kickoff_utc", "lineups_url", "document_printed_clock")}
        blockers = ["Historical exact formation-to-native-slot mapping and contemporaneous player availability are not verified."]
        if c["lineups_published_utc"] is None:
            blockers.append("Printed sheet clock is not independently verified public publication time.")
        if c["ratings_snapshot_utc"] is None:
            blockers.append("No verified pre-kickoff player ability snapshot.")
        for side in ("home", "away"):
            t = c[side]
            keys(t, ("club_id", "display_name", "coach", "starters", "bench_count"))
            must(len(t["starters"]) == len(set(t["starters"])) == 11, "official starter count invalid")
            must(type(t["bench_count"]) is int and t["bench_count"] > 0, "official bench count invalid")
            cand = []
            for name in t["starters"]:
                selected = list(name_to_rows.get(normalize(name), {}).values())
                if len(selected) == 1:
                    row = selected[0]
                    registration = (row.get("loan") or {}).get("to_club_id", row.get("club_id"))
                    matches_club = (registration == t["club_id"]) if t["club_id"] is not None else None
                    cand.append(dict(official_name=name, name_match="id_candidate",
                                     native_id_candidate=row["id"], snapshot_club_id=registration,
                                     current_registration_matches_historical_club=matches_club))
                else:
                    cand.append(dict(official_name=name, name_match="missing" if not selected else "ambiguous"))
            n_id = sum(p["name_match"] == "id_candidate" for p in cand)
            same = (sum(p.get("current_registration_matches_historical_club") is True for p in cand)
                    if t["club_id"] is not None else None)
            rr[side] = dict(team=t["display_name"], coach=t["coach"], official_starters=11,
                            official_bench_count=t["bench_count"], unique_native_id_candidates=n_id,
                            candidate_registered_at_same_club=same, names=cand)
            if n_id < 11:
                blockers.append(f"{side}: {11-n_id} starter names lack unique exact database candidate.")
            if same is None:
                blockers.append(f"{side}: national-team pathway cannot use club eligibility.")
            elif same < 11:
                blockers.append(f"{side}: {11-same} of 11 starters not validated with exact name and same snapshot club.")
        rr["status"] = "blocked"
        rr["simulation_executed"] = False
        rr["blockers"] = list(dict.fromkeys(blockers))
        receipts.append(rr)
    return dict(status="coverage_only", database_sha256=db_sha, source_player_rows=len(db["players"]),
                matches_opened=len(receipts), official_matches_ready=0, simulation_executed=False,
                fixtures=receipts,
                caveat="Name candidates are not identity proof. A later snapshot's registration is a compatibility check only.")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--candidates", type=Path, default=DEFAULT_CASES)
    args = ap.parse_args()
    print(json.dumps(audit(read(args.candidates), args.db), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
