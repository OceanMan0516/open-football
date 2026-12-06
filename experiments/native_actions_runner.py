#!/usr/bin/env python3
"""Run the exact gated native binary; missing or malformed receipts never count."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text())


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def safe(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value),
            f"unsafe fixture/pair id: {value!r}")
    return value


def manifest(path):
    data = read(path)
    pairs, smoke, batch = (data[k] for k in ("pairs", "smoke", "batch"))
    groups = collections.Counter(p["category"] for p in pairs)
    require(len(groups) == 6 and set(groups.values()) == {3}, "need three pairs per six categories")
    require(collections.Counter(r["category"] for r in smoke) ==
            collections.Counter({k: 1 for k in groups}), "need one smoke per category")
    unique = {safe(p["id"]): p for p in pairs}
    require(len(unique) == 18, "pair IDs not unique")
    for rows in (smoke, batch):
        require(len({safe(r["id"]) for r in rows}) == len(rows), "fixture IDs not unique")
        for r in rows:
            pair = unique[r["pair_id"]]
            require(r["category"] == pair["category"] and
                    {r["home_id"], r["away_id"]} == {pair["home_id"], pair["away_id"]} and
                    r["home_id"] != r["away_id"], f"invalid fixture {r['id']}")
    require(len(batch) == 360, "batch must have exactly 360 fixtures")
    for key, p in unique.items():
        matches = [r for r in batch if r["pair_id"] == key]
        require(collections.Counter(r["home_id"] for r in matches) ==
                {p["home_id"]: 10, p["away_id"]: 10}, f"{key}: home/away imbalance")
        require(len({(r["home_id"], r["seed"]) for r in matches}) == 20,
                f"{key}: repeated random seed for same orientation")
    return data


def check(raw, row):
    require(raw.get("schema") == "open-football-native-match/v1" and raw.get("completed") is True,
            "native completion not established")
    require(raw["match_time_ms"] >= 5400000 and 0 < raw["ball_in_play_ms"] <= raw["match_time_ms"],
            "missing or inconsistent match clock")
    require(raw["date"] == row["simulation_date"], "native date differs from manifest")
    require(raw["seed"] == row["seed"], "native seed differs from manifest")
    for side in ("home", "away"):
        team = raw[side]
        require(team["club_id"] == row[side + "_id"], f"wrong {side} club")
        require(len(team["starters"]) == 11 and isinstance(team["bench"], list),
                f"missing native {side} lineup or bench")
        players = team["starters"] + team["bench"]
        require(team["native_source_player_ids_only"] is True and len({p["id"] for p in players}) == len(players),
                f"invalid native {side} roster")
    score = raw["score"]
    require(len(score) == 2 and all(type(v) is int and v >= 0 for v in score), "invalid score")
    goals = collections.Counter(g["side"] for g in raw["goals"])
    require(set(goals) <= {"home", "away"} and score == [goals["home"], goals["away"]],
            "goal attribution does not reconcile with the native score")


def run(args):
    data = manifest(args.manifest)
    rows = data[args.phase]
    if args.phase == "batch":
        rows = [r for r in rows if r["pair_id"] == args.pair]
        require(len(rows) == 20, "batch must specify a planned pair")
    source = Path("src/database/src/data/database.db")
    with source.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == data["database_sha256"],
                "database bytes differ from manifest")
    pairs = {p["id"]: p for p in data["pairs"]}
    args.out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for row in rows:
        row = dict(row, simulation_date=data["simulation_date"])
        home_tier, away_tier = row["category"].split("-")
        if home_tier != away_tier:
            row["stronger_club_id"] = pairs[row["pair_id"]]["home_id"]
        key = safe(row["id"])
        raw_file = args.out / (key + ".engine.json")
        receipt = dict(schema=1, fixture=row, phase=args.phase, status="failed",
                       engine_commit=os.getenv("GITHUB_SHA"), actions_run_id=os.getenv("GITHUB_RUN_ID"),
                       attempt=int(os.getenv("GITHUB_RUN_ATTEMPT", "0")),
                       database_sha256=data["database_sha256"],
                       database_version=data["database_version"],
                       simulation_date=data["simulation_date"])
        start = time.monotonic()
        with (args.out / (key + ".log")).open("w") as log:
            try:
                command = [str(args.bin.resolve()), "native-match", str(row["home_id"]),
                           str(row["away_id"]), str(row["seed"]), data["simulation_date"],
                           str(raw_file.resolve())]
                p = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=60)
                require(p.returncode == 0, f"native_match exited {p.returncode}; see per-fixture log")
                engine = read(raw_file)
                check(engine, row)
                receipt.update(status="complete", score=engine["score"], engine=engine)
            except (subprocess.TimeoutExpired, OSError, ValueError, TypeError, KeyError) as exc:
                receipt["error"] = f"{type(exc).__name__}: {exc}"
                bad += 1
        receipt["elapsed_s_wall"] = round(time.monotonic() - start, 4)
        write(args.out / (key + ".receipt.json"), receipt)
        print(row["category"], key, receipt.get("score", receipt.get("error")), flush=True)
    return int(bad > 0)


def summary(root):
    found = {}
    for path in sorted(root.rglob("*.receipt.json")):
        r = read(path)
        key = r["phase"], r["fixture"]["id"]
        if key not in found or r["attempt"] > found[key]["attempt"]:
            found[key] = r
    print("# Native Open Football verification")
    for phase, total in (("smoke", 6), ("batch", 360)):
        selected = [r for r in found.values() if r["phase"] == phase]
        complete = [r for r in selected if r["status"] == "complete"]
        failed = [r for r in selected if r["status"] != "complete"]
        print(f"\n## {phase}: {len(complete)}/{total} completed, {len(failed)} failed, "
              f"{total-len(complete)-len(failed)} no receipt\n")
        if failed:
            for r in failed:
                print(f"- {r['fixture']['id']}: {r['error']}")
        if not complete:
            continue
        print("| Category | N | Home / draw / away | Goals per match | 5+ goal margin | Score frequency |")
        print("|---|---:|---|---:|---:|---|")
        for name in sorted({r["fixture"]["category"] for r in complete}):
            rows = [r for r in complete if r["fixture"]["category"] == name]
            scores = [tuple(r["score"]) for r in rows]
            counts = collections.Counter(scores)
            freq = ", ".join(f"{a}-{b} ({n})" for (a, b), n in counts.most_common())
            n = len(scores)
            print(f"| {name} | {n} | {sum(a>b for a,b in scores)} / {sum(a==b for a,b in scores)} / "
                  f"{sum(a<b for a,b in scores)} | {sum(a+b for a,b in scores)/n:.2f} | "
                  f"{sum(abs(a-b)>=5 for a,b in scores)} | {freq} |")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("manifest", type=Path)
    p = sub.add_parser("summary")
    p.add_argument("root", type=Path)
    p = sub.add_parser("run")
    p.add_argument("--phase", choices=("smoke", "batch"), required=True)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--bin", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--pair")
    args = ap.parse_args()
    if args.cmd == "plan":
        print("pairs=" + json.dumps([p["id"] for p in manifest(args.manifest)["pairs"]]))
    elif args.cmd == "summary":
        summary(args.root)
    else:
        return run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
