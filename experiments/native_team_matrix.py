#!/usr/bin/env python3
"""Build a frozen native-roster test manifest; validate, never invent, match output."""
import argparse
from collections import Counter, defaultdict
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
from statistics import mean

DB = Path("src/database/src/data/database.db")
CONFIG = Path("experiments/real_team_matrix_20261206.json")
CELLS = (
    "strong-strong", "strong-middle", "strong-weak",
    "middle-middle", "middle-weak", "weak-weak",
)
# 4-3-3 role screen to stratify the source, not the engine's match formation.
SLOTS = (
    ("GK",), ("DL", "WBL"), ("DC",), ("DC",), ("DR", "WBR"),
    ("DM", "MC"), ("MC", "DM", "AMC"), ("MC", "AMC", "DM"),
    ("AML", "ML"), ("ST",), ("AMR", "MR"),
)


def emit(output, obj):
    data = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    if output == "-":
        print(data, end="")
    else:
        p = Path(output)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")


def skill_fields(player):
    # The individual validated source attributes, not bool(attrs). Rust logs
    # the actual recorded and effective capabilities of the chosen lineup.
    return sum(
        type(v) is int and 1 <= v <= 20
        for fields in ((player.get("attrs") or {}).get("player") or {}).values()
        if isinstance(fields, dict)
        for v in fields.values()
    )


def role_screen(players):
    # A player can fill at most one slot. CA stays in its native scale.
    # Ties favor familiarity; iterate deterministic source ID order.
    eligible = []
    for p in sorted(players, key=lambda p: p["id"]):
        pos = {v["code"]: v["level"] for v in p["positions"] if type(v.get("level")) is int}
        mask = [(i, max((pos.get(c, 0) for c in r), default=0)) for i, r in enumerate(SLOTS)]
        valid = [(1 << i, near) for i, near in mask if near >= 10]
        if valid:
            eligible.append((p, valid))
    dp = dict({0: (0, ())})
    for p, entries in eligible:
        for used, (value, ix) in tuple(dp.items()):
            for bit, near in entries:
                if used & bit:
                    continue
                mask = used | bit
                score = value + p["current_ability"] * 100 + near
                if mask not in dp or dp[mask][0] < score:
                    dp[mask] = score, ix + (p["id"],)
    full = (1 << len(SLOTS)) - 1
    if full not in dp:
        raise ValueError("No 11-player source lineup fits the formation screen")
    starting = set(dp[full][1])
    roster = sorted(players, key=lambda p: (-p["current_ability"], p["id"]))
    lineup = [p for p in roster if p["id"] in starting]
    depth = [p for p in roster if p["id"] not in starting][:7]
    return lineup, depth


def division(row):
    ca, depth, league_level, league_rep, club_rep = (
        row[k] for k in ("role_xi_ca_mean", "depth7_ca_mean", "league_tier", "league_reputation", "club_world_reputation")
    )
    # Fixed study bands; not league rankings or claims about current form.
    if ca >= 151 and depth >= 133 and league_level == 1 and league_rep >= 8000 and club_rep >= 8500:
        return "strong"
    if 119 <= ca <= 151 and depth >= 106 and league_level == 1 and league_rep >= 6500 and club_rep < 8500:
        return "middle"
    if 75 <= ca <= 120 and 65 <= depth <= 112 and (league_level >= 2 or league_rep <= 4500) and club_rep <= 6600:
        return "weak"
    return None


def team_manifest(db, selected):
    leagues = {l["id"]: l for l in db["leagues"] if l.get("enabled", False)}
    teams = {}
    for c in db["clubs"]:
        t = next((t for t in c["teams"] if t["team_type"] == "Main"), None)
        if t is None or t["slug"] not in selected or t.get("league_id") not in leagues:
            continue
        slug = t["slug"]
        if slug in teams:
            raise ValueError(f"Ambiguous source club slug: {slug}")
        teams[slug] = (c, t, leagues[t["league_id"]])
    if set(teams) != selected:
        raise ValueError(f"Missing enabled clubs: {sorted(selected - set(teams))}")
    club_ids = {c["id"] for c, _, _ in teams.values()}
    # Old source rows can duplicate IDs. Fail closed for ambiguous membership
    # in selected clubs instead of arbitrarily copying the same player twice.
    all_counts = Counter(p["id"] for p in db["players"])
    source = defaultdict(dict)
    for p in db["players"]:
        club_id = (p.get("loan") or {}).get("to_club_id") or p.get("club_id")
        ca = p.get("current_ability")
        if club_id in club_ids and all_counts[p["id"]] == 1 and type(ca) is int and 1 <= ca <= 200 and p.get("positions"):
            source[club_id][p["id"]] = p
    out = {}
    for slug, (c, t, l) in teams.items():
        records = source[c["id"]]
        candidates = [p for p in records.values() if p.get("team_type_hint") in (None, "", "Main")]
        if len(candidates) < 18 or sum(any(q["code"] == "GK" and q.get("level", 0) >= 10 for q in p["positions"]) for p in candidates) < 2:
            raise ValueError(f"{slug}: insufficient roster depth or keepers")
        xi, bench = role_screen(candidates)
        row = dict(
            club_id=c["id"], team_id=t["id"], name=c["name"], slug=slug, league_id=l["id"], league_name=l["name"],
            league_tier=l["tier"], league_reputation=l["reputation"], club_world_reputation=t["reputation"]["world"],
            source_player_ids=sorted(records), role_screen_xi_ids=sorted(p["id"] for p in xi),
            role_xi_ca_mean=round(mean(p["current_ability"] for p in xi), 3),
            depth7_ca_mean=round(mean(p["current_ability"] for p in bench), 3),
            role_xi_recorded_player_skill_fields=sum(map(skill_fields, xi)),
            role_xi_missing_body_data=sum(not p.get("height") or not p.get("weight") for p in xi),
        )
        row["tier"] = division(row)
        out[slug] = row
    return out


def generate(db_path, config_path):
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if config.get("pairs_per_cell") != 3 or config.get("runs_per_pair") != 20 or set(config["matrix"]) != set(CELLS):
        raise ValueError("Expected six categories with three pairs × twenty runs")
    date.fromisoformat(config["simulation_date"])
    with gzip.open(db_path, "rt", encoding="utf-8") as f:
        db = json.load(f)
    teams = team_manifest(db, {slug for entries in config["matrix"].values() for pair in entries for slug in pair})
    all_pairs, smoke, batch, seen = [], [], [], set()
    for cell_no, cell in enumerate(CELLS):
        home_tier, away_tier = cell.split("-")
        pairings = config["matrix"][cell]
        if len(pairings) != 3:
            raise ValueError(f"{cell}: need three distinct pairings")
        for p_no, (home, away) in enumerate(pairings):
            h, a = teams[home], teams[away]
            hh, aa = h["club_id"], a["club_id"]
            pair = frozenset((hh, aa))
            if len(pair) != 2 or pair in seen or (h["tier"], a["tier"]) != (home_tier, away_tier):
                raise ValueError(f"{home} ({h['tier']} {h['role_xi_ca_mean']} depth {h['depth7_ca_mean']}), {away} ({a['tier']} {a['role_xi_ca_mean']} depth {a['depth7_ca_mean']}) invalid for {cell}")
            seen.add(pair)
            pair_id = f"{cell}-{p_no+1:02d}"
            rec = dict(pair_id=pair_id, category=cell, home_id=hh, away_id=aa)
            all_pairs.append(dict(rec, id=pair_id))
            seed0 = 612060000 + cell_no * 100 + p_no * 20
            if p_no == 0:
                smoke.append(dict(rec, id=f"smoke-{cell}", seed=seed0 + 90))
            # Same seed offered to both venues. Ten independent pairs of seeds.
            for off in range(10):
                seed = seed0 + off
                batch.append(dict(rec, id=f"{pair_id}-h-{off+1:02d}", seed=seed))
                batch.append(dict(rec, id=f"{pair_id}-a-{off+1:02d}", seed=seed, home_id=aa, away_id=hh))
    with db_path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return dict(
        schema_version=2, database_version=db["version"], database_sha256=digest, database_snapshot_date=None,
        simulation_date=config["simulation_date"], clubs={str(t["club_id"]): t for t in teams.values()},
        smoke=smoke, pairs=all_pairs, batch=batch, external_ratings_used=False,
        limitations=["Historical as-of date for the bundled database is not documented in the compiled file.",
                     "The role screen is a source stratification proxy; the engine chooses actual starters and bench.",
                     "Source CA and skills are database ratings, not independently measured current real-life attributes."],
    )


def verify(result, expected, manifest):
    if result.get("completed") is not True or result.get("seed") != expected["seed"]:
        raise ValueError("Not completed or incorrect seed")
    score = result.get("score")
    if not isinstance(score, list) or len(score) != 2 or any(type(x) is not int or x < 0 for x in score):
        raise ValueError("Missing or invalid native score")
    for side in ("home", "away"):
        cid = expected[f"{side}_id"]
        club = manifest["clubs"][str(cid)]
        team = result[side]
        if team.get("club_id") != cid or team.get("team_id") != club["team_id"]:
            raise ValueError(f"{side}: incorrect source team")
        starters, bench = team["starters"], team["bench"]
        ids = [p.get("id", p.get("player_id")) for p in starters + bench]
        if len(starters) != 11 or not bench or len(ids) != len(set(ids)) or not set(ids).issubset(club["source_player_ids"]):
            raise ValueError(f"{side}: non-native, duplicate or incomplete roster")
    goals = result["goals"]
    if len(goals) != sum(score) or [sum(g["side"] == side for g in goals) for side in ("home", "away")] != score:
        raise ValueError("Goal events do not reconcile with the native fixture score")
    return score


def validate(manifest, result_dir, mode):
    expected = manifest[mode]
    error, accepted = {}, []
    for row in expected:
        try:
            result = json.loads((result_dir / (row["id"] + ".json")).read_text(encoding="utf-8"))
            score = verify(result, row, manifest)
            accepted.append(dict(row, score=score))
        except (OSError, TypeError, KeyError, ValueError) as exc:
            error[row["id"]] = str(exc)
    stats = {}
    first_home = {p["pair_id"]: p["home_id"] for p in manifest["pairs"]}
    for cat in CELLS:
        rows = [m for m in accepted if m["category"] == cat]
        oriented = [tuple(m["score"]) if m["home_id"] == first_home[m["pair_id"]] else tuple(reversed(m["score"])) for m in rows]
        stats[cat] = dict(
            accepted=len(rows), goals_per_match=mean(sum(s) for s in oriented) if oriented else None,
            first_club_wins=sum(a > b for a, b in oriented), draws=sum(a == b for a, b in oriented),
            second_club_wins=sum(a < b for a, b in oriented), margin_at_least_5=sum(abs(a-b) >= 5 for a,b in oriented),
            oriented_score_hist=dict(Counter(f"{a}-{b}" for a,b in oriented)),
        )
    return dict(mode=mode, complete=len(accepted)==len(expected), expected=len(expected), accepted=accepted, failures=error, by_category=stats)


def main():
    ap = argparse.ArgumentParser()
    s = ap.add_subparsers(dest="command", required=True)
    g = s.add_parser("generate")
    g.add_argument("--db", type=Path, default=DB)
    g.add_argument("--config", type=Path, default=CONFIG)
    g.add_argument("--output", default="-")
    v = s.add_parser("validate")
    v.add_argument("--manifest", type=Path, required=True)
    v.add_argument("--result-dir", type=Path, required=True)
    v.add_argument("--mode", choices=("smoke", "batch"), required=True)
    v.add_argument("--output", default="-")
    o = ap.parse_args()
    if o.command == "generate":
        emit(o.output, generate(o.db, o.config))
        return
    result = validate(json.loads(o.manifest.read_text(encoding="utf-8")), o.result_dir, o.mode)
    emit(o.output, result)
    if not result["complete"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
