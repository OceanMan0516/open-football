#!/usr/bin/env python3
"""Outcome-blind intake: freeze inputs only after every required historical gate passes."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import timezone
from pathlib import Path
import re
import subprocess

import match_input as mi

CORE_TREE = "50fb981f08c8ab54151ede5f957acfffa0e94461"
BASELINE = "2d5584edae60899c594793521af7bb282f2516a9"
STRATA = (
    "champions_league", "europa_league", "conference_league", "big_five",
    "smaller_europe", "second_tier", "domestic_cross_division_cup",
    "asia_pro", "south_america_pro", "senior_national_competition",
)
BATCH_SIZE = 20
RECIPE = "historical-v1"


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def checked_root():
    root = Path(__file__).resolve().parent.parent
    mi.must(git(root, "rev-parse", "HEAD:src/core") == CORE_TREE, "frozen Rust core tree changed")
    mi.must(not git(root, "status", "--porcelain", "--", "src/core"), "uncommitted Rust core changes")
    return root


def seed(fixture_id, i):
    msg = f"{RECIPE}|{fixture_id}|{i}".encode()
    return int.from_bytes(hashlib.sha256(msg).digest()[:8], "big") & ((1 << 63) - 1)


def source_link(url):
    mi.must(isinstance(url, str) and url.startswith("https://"), "source is not HTTPS")
    return url


def fixture_order(fixture_id):
    return hashlib.sha256(f"{RECIPE}|select|{fixture_id}".encode()).hexdigest()


def local_input(folder, path):
    mi.must(isinstance(path, str) and re.fullmatch(r"[A-Za-z0-9_.-]+\.json", path), "invalid input path")
    p = folder / path
    mi.must(p.resolve().parent == folder.resolve() and p.is_file(), "invalid local input file")
    return p


def compile_gate(candidate, path, db):
    row = {"fixture_id": candidate["fixture_id"], "stratum": candidate["stratum"],
           "evidence": candidate["evidence"], "source_gaps": candidate["source_gaps"],
           "status": "blocked"}
    if not path:
        row["blockers"] = candidate["source_gaps"] or ["dated historical input bundle not acquired"]
        return row
    try:
        inp = mi.read(path)
        mi.must(inp["fixture_id"] == row["fixture_id"], "manifest/input fixture mismatch")
        result = mi.validate(inp, db)
        row["input_sha256"] = mi.digest(path)
        row["coverage"] = result["coverage"]
        row["kickoff_at"] = result["kickoff_at"]
        blockers = row["source_gaps"] + result["blockers"]
        # MatchInput v1 is an intake contract, not proof of historically exact execution.
        # A release must replace this block with verified source-to-execution parity,
        # including field presence and regulation-only scoring before forecasting.
        blockers.append("historical runtime not certified: dated abilities, official XI/bench, venue, coach and competition rules must be verified against actual execution")
        row["blockers"] = list(dict.fromkeys(blockers))
    except (OSError, ValueError, KeyError, TypeError) as e:
        row["blockers"] = row["source_gaps"] + [f"invalid input: {e}"]
    return row


def audit(root, manifest, db):
    doc = mi.read(manifest)
    mi.keys(doc, ("schema", "scope", "selection_policy", "candidates"))
    mi.must(doc["schema"] == "open-football-historical-cohort/v1", "wrong cohort schema")
    mi.must(doc["scope"] == "pilot", "only preregistered pilot currently supported")
    mi.must(doc["selection_policy"] == RECIPE, "selection policy mismatch")
    seen, by = set(), {k: [] for k in STRATA}
    for c in doc["candidates"]:
        mi.keys(c, ("fixture_id", "stratum", "input", "evidence", "source_gaps"))
        fid = c["fixture_id"]
        mi.must(mi.identifier(fid) and fid not in seen and c["stratum"] in by, "duplicate/invalid fixture")
        seen.add(fid)
        mi.must(isinstance(c["source_gaps"], list) and all(mi.string(x) for x in c["source_gaps"]), "invalid gap")
        mi.must(isinstance(c["evidence"], list), "invalid sources")
        for e in c["evidence"]:
            mi.keys(e, ("url", "note"))
            source_link(e["url"])
            mi.must(mi.string(e["note"]), "missing evidence type")
        p = local_input(manifest.parent, c["input"]) if c["input"] is not None else None
        report = compile_gate(c, p, db)
        report["preregistered_seed_count"] = BATCH_SIZE
        report["seed_schedule"] = [seed(fid, i) for i in range(BATCH_SIZE)]
        by[c["stratum"]].append(report)
    for value in by.values():
        value.sort(key=lambda rr: fixture_order(rr["fixture_id"]))
    filled = sum(bool(v) for v in by.values())
    rows = sum(map(len, by.values()))
    return {"schema":"open-football-historical-intake-report/v1", "engine_core_tree":CORE_TREE,
            "engine_baseline_commit":BASELINE, "intake_commit":git(root,"rev-parse","HEAD"),
            "database_sha256":mi.digest(db), "cohort_input_sha256":mi.digest(manifest),
            "target_fixtures":10,"strata_with_candidates":filled,"candidate_count":rows,
            "strict_ready":0,"simulations_executed":0,"answers_read":False,
            "strata":[{"stratum":k,"target":1,"candidates":v,
                       "status":"blocked" if v else "missing_candidate"} for k,v in by.items()]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", required=True,type=Path)
    p.add_argument("--db",type=Path)
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--require-ready",action="store_true")
    a=p.parse_args()
    root=checked_root()
    data=audit(root,a.manifest.resolve(),a.db or root/"src/database/src/data/database.db")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"{data['candidate_count']} screened / {data['strata_with_candidates']} strata; "
          f"{data['strict_ready']} strict-ready, {data['simulations_executed']} simulations. No answers read.")
    if a.require_ready and data["strict_ready"] != data["target_fixtures"]:
        raise SystemExit(2)


if __name__=="__main__":
    main()
