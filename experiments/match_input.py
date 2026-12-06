#!/usr/bin/env python3
"""Validate dated MatchInput, prepare a native boundary, and score sealed forecasts."""
import argparse
from collections import Counter
from datetime import date, datetime
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

SHA = re.compile(r"[0-9a-f]{64}\Z")
FID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]{0,159}\Z")
FORM = re.compile(r"[1-9](?:-[1-9]){1,4}\Z")
ORIGINS = {"published", "provider_estimate", "engine_prior"}
ROLES = {"GK", "DC", "DL", "DR", "WBL", "WBR", "DM", "MC", "MR", "ML", "AMC", "AML", "AMR", "ST"}


def must(ok, message):
    if not ok:
        raise ValueError(message)


def no_dupes(pairs):
    result = {}
    for k, v in pairs:
        must(k not in result, f"duplicate JSON key: {k}")
        result[k] = v
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_dupes,
                      parse_constant=lambda x: must(False, f"non-finite JSON value: {x}"))


def keys(obj, required, optional=()):
    must(isinstance(obj, dict), "expected object")
    gap, extra = set(required) - obj.keys(), obj.keys() - (set(required) | set(optional))
    must(not gap and not extra, f"missing {sorted(gap)}; unsupported {sorted(extra)}")


def dt(x):
    must(isinstance(x, str), "timestamp is not a string")
    value = datetime.fromisoformat(x.replace("Z", "+00:00"))
    must(value.tzinfo is not None, "timestamp must carry a timezone")
    return value


def string(x):
    return isinstance(x, str) and bool(x.strip())


def identifier(x):
    return isinstance(x, str) and bool(FID.fullmatch(x))


def nat(x):
    return type(x) is int and x > 0


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def source_table(raw, cutoff):
    must(isinstance(raw, list) and raw, "sources must be a nonempty array")
    sources = {}
    for s in raw:
        keys(s, ("id", "kind", "url", "available_at", "published_date"))
        k = s["id"]
        must(identifier(k) and k not in sources, "invalid or repeated source id")
        must(s["kind"] in ("official_prematch", "dated_ratings", "native_archive"), "source is not pre-match input evidence")
        u = urlparse(s["url"])
        must(u.scheme == "https" and u.hostname and not u.username and not u.password, f"{k}: use a public HTTPS reference")
        day = s["published_date"]
        if day is not None:
            must(date.fromisoformat(day) <= cutoff.date(), f"{k}: published after cutoff")
        when = s["available_at"]
        if when is not None:
            must(dt(when) <= cutoff, f"{k}: available_at is after cutoff")
        sources[k] = when is not None
    return sources


def validate(doc, db_path=None):
    keys(doc, ("schema_version", "fixture_id", "kickoff_at", "cutoff_at", "competition", "venue",
               "metadata_source", "sources", "native_database", "home", "away"))
    must(type(doc["schema_version"]) is int and doc["schema_version"] == 1, "not MatchInput v1")
    must(identifier(doc["fixture_id"]), "bad fixture_id")
    kickoff, cutoff = dt(doc["kickoff_at"]), dt(doc["cutoff_at"])
    must(cutoff < kickoff, "pre-match cutoff must precede kickoff")
    must(string(doc["competition"]) and string(doc["venue"]), "competition and venue required")
    sources = source_table(doc["sources"], cutoff)
    blockers = []
    source_kinds = {s["id"]: s["kind"] for s in doc["sources"]}

    def require_source(k, field, kinds=None):
        must(isinstance(k, str) and k in sources, f"{field}: unknown source")
        if kinds:
            must(source_kinds[k] in kinds, f"{field}: evidence has wrong source kind")
        if not sources[k]:
            blockers.append(f"{field}: no time-qualified availability")

    require_source(doc["metadata_source"], "fixture metadata", {"official_prematch"})
    binding = doc["native_database"]
    keys(binding, ("sha256", "snapshot_source"))
    must(isinstance(binding["sha256"], str) and SHA.fullmatch(binding["sha256"]), "native database SHA-256 required")
    require_source(binding["snapshot_source"], "native database snapshot", {"native_archive"})
    must(doc["home"]["native_club_id"] != doc["away"]["native_club_id"], "same club on both sides")
    global_ids = set()
    coverage = {}
    for side in ("home", "away"):
        team = doc[side]
        keys(team, ("native_club_id", "name", "roster_source", "starters", "bench", "formation", "coach", "instructions"))
        must(nat(team["native_club_id"]) and string(team["name"]), "invalid team")
        require_source(team["roster_source"], f"{side} roster", {"official_prematch"})
        starters, bench = team["starters"], team["bench"]
        must(isinstance(starters, list) and isinstance(bench, list) and len(starters) <= 11, f"{side}: invalid roster arrays")
        if len(starters) != 11 or not bench:
            blockers.append(f"{side}: 11 starters and a named bench required")
        for k in ("formation", "coach", "instructions"):
            v = team[k]
            if v is None:
                blockers.append(f"{side}: {k} missing")
                continue
            keys(v, ("value", "source"))
            value = v["value"]
            require_source(v["source"], f"{side} {k}")
            if k == "formation":
                must(isinstance(value, str) and FORM.fullmatch(value)
                     and sum(map(int, value.split("-"))) == 10, f"{side}: invalid formation")
            elif k == "instructions":
                must(isinstance(value, list) and all(map(string, value)), f"{side}: instructions must be a list")
            else:
                must(string(value), f"{side}: coach must be named")
        cv = Counter(starters=len(starters), bench=len(bench))
        shirts = set()
        for p in starters + bench:
            keys(p, ("shirt", "name", "native_player_id", "rated_ca", "position"),
                 ("availability", "fitness_pct", "height_cm", "weight_kg"))
            n, i = p["shirt"], p["native_player_id"]
            must(type(n) is int and 1 <= n <= 999 and n not in shirts and string(p["name"]), f"{side}: invalid/repeated shirt or name")
            shirts.add(n)
            key = f"{side} #{n}"
            if i is None:
                blockers.append(f"{key}: no resolved native player ID")
            else:
                must(nat(i) and i not in global_ids, f"{key}: invalid or repeated native player ID")
                global_ids.add(i)
                cv["native_ids"] += 1
            for field, test in (
                ("position", lambda x: x in ROLES),
                ("rated_ca", lambda x: type(x) is int and 1 <= x <= 200),
                ("availability", lambda x: x in ("available", "injured", "suspended", "doubtful")),
                ("fitness_pct", lambda x: type(x) in (int, float) and 0 <= x <= 100),
                ("height_cm", lambda x: type(x) is int and 100 <= x <= 250),
                ("weight_kg", lambda x: type(x) is int and 30 <= x <= 180),
            ):
                entry = p.get(field)
                if entry is None:
                    if field in ("position", "rated_ca"):
                        blockers.append(f"{key}: {field} missing")
                    continue
                keys(entry, ("value", "source", "origin"))
                must(test(entry["value"]) and entry["origin"] in ORIGINS, f"{key}: invalid {field}")
                require_source(entry["source"], f"{key} {field}", {"dated_ratings", "native_archive"} if field == "rated_ca" else None)
                if field == "availability" and entry["value"] in ("injured", "suspended"):
                    blockers.append(f"{key}: {entry['value']} while listed in squad")
                cv[field] += 1
        coverage[side] = dict(cv)
    if db_path is None:
        blockers.append("native database bytes not supplied for identity/registration checks")
    else:
        check_native(doc, db_path, blockers, coverage)
    return dict(status="blocked" if blockers else "input_ready", fixture_id=doc["fixture_id"],
                blockers=list(dict.fromkeys(blockers)), coverage=coverage,
                cutoff_at=doc["cutoff_at"], kickoff_at=doc["kickoff_at"],
                engine_note="Input readiness does not imply verified ability to inject historical lineups into the Rust engine.")


def check_native(doc, path, blockers, coverage):
    must(digest(path) == doc["native_database"]["sha256"], "native database digest mismatch")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        raw = json.load(f)
    known = {p["native_player_id"] for side in ("home", "away") for p in doc[side]["starters"] + doc[side]["bench"]}
    players = {}
    for p in raw["players"]:
        if p["id"] in known:
            players.setdefault(p["id"], []).append(p)
    leagues = {l["id"] for l in raw["leagues"] if l.get("enabled") is True}
    clubs = {c["id"] for c in raw["clubs"]
             if any(t["team_type"] == "Main" and t.get("league_id") in leagues for t in c["teams"])}
    for side in ("home", "away"):
        team = doc[side]
        club = team["native_club_id"]
        if club not in clubs:
            blockers.append(f"{side}: native club not enabled")
        registered = 0
        for p in team["starters"] + team["bench"]:
            i = p["native_player_id"]
            if i is None:
                continue
            rows = players.get(i, [])
            if len(rows) != 1:
                blockers.append(f"{side} #{p['shirt']}: native ID missing or duplicated")
                continue
            row = rows[0]
            native_club = (row.get("loan") or {}).get("to_club_id", row.get("club_id"))
            if native_club != club:
                blockers.append(f"{side} #{p['shirt']}: pinned snapshot registration differs from historical lineup")
                continue
            registered += 1
        coverage[side]["native_registration_matches"] = registered


def score(doc, prediction, outcome, input_path):
    keys(prediction, ("fixture_id", "match_input_sha256", "sealed_at", "mode", "engine_commit", "p_home", "p_draw", "p_away"))
    keys(outcome, ("fixture_id", "finished_at", "home_goals", "away_goals", "source"))
    must(prediction["fixture_id"] == doc["fixture_id"] == outcome["fixture_id"], "fixture IDs differ")
    must(prediction["match_input_sha256"] == digest(input_path), "prediction input hash mismatch")
    must(isinstance(prediction["engine_commit"], str) and re.fullmatch(r"[0-9a-f]{40}", prediction["engine_commit"]), "full Git engine commit required")
    must(prediction["mode"] in ("historical_reconstruction", "prospective"), "unsupported forecast mode")
    cutoff, kickoff = dt(doc["cutoff_at"]), dt(doc["kickoff_at"])
    sealed, finished = dt(prediction["sealed_at"]), dt(outcome["finished_at"])
    must(kickoff < finished and cutoff <= sealed, "chronology failure")
    if prediction["mode"] == "prospective":
        must(sealed < kickoff, "prospective prediction was not sealed before kickoff")
    u = urlparse(outcome["source"])
    must(u.scheme == "https" and bool(u.hostname) and not u.username and not u.password, "missing public result source")
    h, a = outcome["home_goals"], outcome["away_goals"]
    must(all(type(x) is int and x >= 0 for x in (h, a)), "invalid outcome score")
    probs = [prediction[k] for k in ("p_home", "p_draw", "p_away")]
    must(all(type(x) in (int, float) and 0 <= x <= 1 for x in probs)
         and math.isclose(sum(probs), 1.0, rel_tol=0, abs_tol=1e-8), "invalid W/D/L probabilities")
    n = 0 if h > a else 1 if h == a else 2
    return dict(fixture_id=doc["fixture_id"], mode=prediction["mode"], observed=["home", "draw", "away"][n],
                multiclass_brier=sum((p - (i == n)) ** 2 for i,p in enumerate(probs)),
                log_loss=-math.log(probs[n]) if probs[n] > 0 else None,
                zero_probability_for_observed=probs[n] == 0,
                prospective_timestamp_independently_verified=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    p = ap.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "score"):
        c = p.add_parser(name)
        c.add_argument("input", type=Path)
        c.add_argument("--db", type=Path)
        if name == "validate":
            c.add_argument("--require-ready", action="store_true")
        else:
            c.add_argument("prediction", type=Path)
            c.add_argument("result", type=Path)
    args = ap.parse_args()
    try:
        doc = read(args.input)
        report = validate(doc, args.db)
        if report["status"] == "blocked" and (args.cmd == "score" or args.require_ready):
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 2
        if args.cmd == "score":
            report = score(doc, read(args.prediction), read(args.result), args.input)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps(dict(status="invalid", error=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
