#!/usr/bin/env python3
"""Aggregate verified native receipts, segregating smoke from large batch."""
from collections import Counter, defaultdict
from pathlib import Path
import json
import math
import sys

RATES = {
    "shots_on_target_rate": ("shots_on_target", "shots"),
    "shot_conversion": ("nongoals_excluded_goals", "shots"),
    "pass_completion_rate": ("passes_completed", "passes_attempted"),
}


def ratio(num, den):
    return num / den if den else None


def interval(n, N):
    if not N:
        return None
    p, z = n / N, 1.95996398454
    scale = 1 + z*z/N
    center = (p + z*z/(2*N)) / scale
    margin = z * math.sqrt(p*(1-p)/N + z*z/(4*N*N)) / scale
    return [max(0, center-margin), min(1, center+margin)]


def totals(rows):
    counts = Counter()
    covered = Counter()
    for stats, goals in rows:
        counts["nongoals_excluded_goals"] += goals
        covered["nongoals_excluded_goals"] += 1
        for k in ("shots", "shots_on_target", "passes_attempted", "passes_completed",
                  "possession_ticks", "tackles", "interceptions", "miscontrols", "keeper_saves"):
            if type(v := stats.get(k)) is int:
                counts[k] += v
                covered[k] += 1
    return {"team_match_observations": len(rows), "sums": dict(counts), "coverage": dict(covered),
            "rates": {label: (ratio(counts[a], counts[b]) if covered[a] == covered[b] == len(rows) else None)
                      for label, (a,b) in RATES.items()}}


def group(rows):
    scores, role_rows, outcomes = Counter(), defaultdict(list), Counter()
    any_goals = extreme = 0
    for r in rows:
        f, e = r["fixture"], r["engine"]
        h, a = r["score"]
        scores[f"{h}-{a}"] += 1
        any_goals += h+a
        extreme += abs(h-a) >= 5
        outcomes["home" if h>a else "away" if h<a else "draw"] += 1
        strength = f["category"].split("-")
        if len(strength) == 2 and strength[0] != strength[1]:
            highest_id = f.get("stronger_club_id")
            if highest_id is None:
                highest_id = f.get("higher_club_id")
            if highest_id is not None:
                side = "home" if e["home"]["club_id"] == highest_id else "away"
                outcomes["unequal"] += 1
                outcomes["weaker_wins"] += (a>h if side == "home" else h>a)
        for i, side in enumerate(("home", "away")):
            goals = sum(g["side"] == side and not g["own_goal"] for g in e["goals"])
            role_rows[side].append((e[side + "_stats"], goals))
    return {"matches":len(rows),"home_draw_away": [outcomes[k] for k in ("home","draw","away")],
            "goals_per_match":ratio(any_goals,len(rows)),"five_plus_goal_margins":extreme,
            "score_histogram":dict(sorted(scores.items())), "weaker_wins":outcomes["weaker_wins"],
            "unequal_ranked_matches":outcomes["unequal"],
            "weaker_win_rate":ratio(outcomes["weaker_wins"],outcomes["unequal"]),
            "weaker_win_wilson_95_descriptive":interval(outcomes["weaker_wins"],outcomes["unequal"]),
            "teams":{side:totals(rs) for side,rs in role_rows.items()}}


def main(root):
    files = {}
    for p in root.rglob("*.receipt.json"):
        r = json.loads(p.read_text())
        key = r["phase"], r["fixture"]["id"]
        if key not in files or r["attempt"] > files[key]["attempt"]:
            files[key] = r
    out = {"notes": ["Simulated outcomes, not measured real match probabilities.",
                     "Shot conversion excludes own goals. Wilson interval is descriptive within this sample; repeated pairings are dependent.",
                     "Historical 17.1 goals/match came from synthetic squads and is not a matched comparison."],
           "phases": {}}
    for phase, expected in (("smoke", 6), ("batch", 360)):
        staged = [r for (p,_),r in files.items() if p == phase]
        completed = [r for r in staged if r["status"] == "complete"]
        classes = defaultdict(list)
        for r in completed:
            classes[r["fixture"]["category"]].append(r)
        provenance = sorted({(r["engine_commit"],r["database_sha256"]) for r in completed})
        if len(provenance) > 1:
            raise ValueError("cannot pool multiple engine or DB revisions")
        out["phases"][phase] = {"expected": expected, "completed":len(completed),
            "failed":len(staged)-len(completed),"missing":expected-len(staged),
            "provenance":provenance,"overall":group(completed),
            "by_category":{k: group(v) for k,v in sorted(classes.items())}}
    print(json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
