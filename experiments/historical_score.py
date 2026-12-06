#!/usr/bin/env python3
"""Score frozen regulation-only football forecasts after opening sealed results.

Input documents have a fixtures list joined by unique fixture_id. Results are
{fixture_id, score_90:[home,away], home_stats_90?, away_stats_90?}; optional ET
or penalty fields never substitute for score_90. A forecast provides samples
[{score_90:[home,away], home_stats?, away_stats?, seed?}], optional prematch
group/competition_tier/cluster_id, and optional fixed baselines
{elo:{wdl:[home,draw,away]}, poisson:{wdl:[home,draw,away]}}. Array samples
are only accepted if the root or fixture declares the regulation score scope.
This scorer does not establish that someone kept the result file sealed.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import fmean

VERSION = "open-football-historical-score/v1"
REGULATION_SCOPE = "regulation_90_including_stoppage"
CLASSES = ("home", "draw", "away")
# Fixed a priori, not estimated on held-out fixtures; Jeffreys symmetric prior.
DIRICHLET_ALPHA = 0.5
CALIBRATION_BINS = 5
BOOTSTRAP_SEED = 2701
STATS = ("shots", "shots_on_target", "possession_pct", "passes_attempted",
         "passes_completed", "pass_completion_pct", "tackles", "interceptions",
         "miscontrols", "keeper_saves", "fouls", "blocks", "clearances", "xg")
CORE = ("wdl_accuracy", "wdl_brier", "wdl_log_loss", "goal_mae_per_team",
        "total_goals_mae", "goal_difference_mae", "exact_score_mode_accuracy")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def numeric(x):
    return type(x) in (int, float) and math.isfinite(x)


def score_pair(score, label):
    require(isinstance(score, (tuple, list)) and len(score) == 2 and
            all(type(x) is int and x >= 0 for x in score), f"{label} must be two nonnegative integer goals")
    return tuple(score)


def index_rows(document, label):
    require(isinstance(document, dict) and isinstance(document.get("fixtures"), list),
            f"{label} must contain fixtures list")
    rows = {}
    for row in document["fixtures"]:
        require(isinstance(row, dict), f"{label}: fixture row must be an object")
        fixture = row.get("fixture_id")
        require(isinstance(fixture, str) and fixture != "" and fixture == fixture.strip(),
                f"{label}: fixture_id must be a nonempty unpadded string")
        require(fixture not in rows, f"{label}: duplicate fixture_id {fixture}")
        rows[fixture] = row
    return rows


def outcome(score):
    return 0 if score[0] > score[1] else 2 if score[0] < score[1] else 1


def wdl_row(prob, observed):
    winners = [i for i, p in enumerate(prob) if math.isclose(p, max(prob), rel_tol=0, abs_tol=1e-12)]
    return {
        "wdl_accuracy": (1.0 / len(winners)) if observed in winners else 0.0,
        "wdl_brier": sum((p - (i == observed)) ** 2 for i, p in enumerate(prob)),
        "wdl_log_loss": -math.log(prob[observed]) if prob[observed] > 0 else None,
    }


def baseline_probability(value, label):
    vals = value.get("wdl") if isinstance(value, dict) else value
    require(isinstance(vals, (tuple, list)) and len(vals) == 3 and
            all(numeric(v) and 0 <= v <= 1 for v in vals) and
            math.isclose(sum(vals), 1.0, rel_tol=0, abs_tol=1e-8),
            f"{label}: baseline wdl must be finite [home,draw,away] probabilities summing to one")
    return [v / sum(vals) for v in vals]


def expected_stats(samples, result):
    stats = {}
    for side in ("home", "away"):
        observed = result.get(side + "_stats_90") or (result.get("stats_90") or {}).get(side) or {}
        per_sample = [s.get(side + "_stats") or {} for s in samples]
        fields = {}
        for k in STATS:
            actual = observed.get(k)
            vals = [s[k] for s in per_sample if numeric(s.get(k))]
            complete_forecasts = len(vals) == len(samples)
            fields[k] = {
                "official_90": actual if numeric(actual) else None,
                "sample_values": len(vals),
                "sample_count": len(samples),
                "forecast_mean": fmean(vals) if complete_forecasts else None,
                "absolute_error": abs(fmean(vals) - actual) if numeric(actual) and complete_forecasts else None,
            }
        stats[side] = fields
    return stats


def score_one(f, r, inherited_scope):
    fixture = f["fixture_id"]
    result_scope = r.get("score_scope", REGULATION_SCOPE)
    require(result_scope == REGULATION_SCOPE, f"{fixture}: result score_scope conflicts with score_90")
    actual = score_pair(r["score_90"], f"{fixture} official score_90")
    scope = f.get("score_scope", inherited_scope)
    require(scope in (None, REGULATION_SCOPE), f"{fixture}: forecast score_scope conflicts with score_90")
    samples, seen_seeds = [], set()
    for item in f["samples"]:
        if isinstance(item, dict):
            require(set(item).isdisjoint({"score", "final_score"}) or "score_90" in item,
                    f"{fixture}: final_score is not a regulation result")
            require(item.get("score_scope", REGULATION_SCOPE) == REGULATION_SCOPE,
                    f"{fixture}: sample score_scope conflicts with score_90")
            require("score_90" in item, f"{fixture}: forecast sample has no score_90")
            seed = item.get("seed")
            if seed is not None:
                require(type(seed) is int and seed not in seen_seeds, f"{fixture}: noninteger or duplicate seed")
                seen_seeds.add(seed)
            samples.append(item)
        else:
            require(scope == REGULATION_SCOPE, f"{fixture}: unlabeled score pair is not a regulation result")
            samples.append({"score_90": item})
    scores = [score_pair(x["score_90"], f"{fixture} simulated score_90") for x in samples]
    counts = Counter(outcome(s) for s in scores)
    observed = outcome(actual)
    n = len(scores)
    prob = [(counts[k] + DIRICHLET_ALPHA) / (n + 3 * DIRICHLET_ALPHA) for k in range(3)]
    score_hist = Counter(scores)
    score_modes = sorted(s for s, count in score_hist.items() if count == max(score_hist.values()))
    means = [fmean(s[k] for s in scores) for k in range(2)]
    sides_error = [abs(means[k] - actual[k]) for k in range(2)]
    targets = {**wdl_row(prob, observed), "goal_mae_per_team": fmean(sides_error),
               "home_goals_mae": sides_error[0], "away_goals_mae": sides_error[1],
               "total_goals_mae": abs(sum(means) - sum(actual)),
               "goal_difference_mae": abs((means[0] - means[1]) - (actual[0] - actual[1])),
               "exact_score_mode_accuracy": (1 / len(score_modes)) if actual in score_modes else 0}
    preset = f.get("baselines") or {}
    require(isinstance(preset, dict), f"{fixture}: baselines must be an object")
    baselines = {}
    # Optional, already frozen baseline predictions; never fit with results.
    for name in ("elo", "poisson"):
        if preset.get(name) is not None:
            p = baseline_probability(preset[name], f"{fixture} {name}")
            baselines[name] = {"probability_wdl": p, **wdl_row(p, observed)}
    labels = {}
    for key in ("group", "competition_tier"):
        val = f.get(key)
        require(val is None or isinstance(val, str), f"{fixture}: {key} must be a label")
        labels[key] = val
    cluster = f.get("cluster_id", fixture)
    require(isinstance(cluster, str) and cluster != "", f"{fixture}: cluster_id must be a nonempty string")
    return {"fixture_id": fixture, "cluster_id": cluster, **labels, "mc_runs": n, "observed_score_90": list(actual),
            "observed_wdl": CLASSES[observed], "probability_wdl": prob,
            "mc_score_modes": score_modes, "mc_goal_means": means,
            "mc_score_histogram": {f"{h}-{a}": k for (h, a), k in sorted(score_hist.items())},
            "metrics": targets, "comparators": baselines, "stats_90": expected_stats(samples, r)}


def quantile(values, fraction):
    values = sorted(values)
    pos = fraction * (len(values) - 1)
    lower = math.floor(pos)
    upper = math.ceil(pos)
    return values[lower] + (pos - lower) * (values[upper] - values[lower])


def summarize_scores(rows, draws, fields=CORE):
    clusters = defaultdict(list)
    for row in rows:
        clusters[row["cluster_id"]].append(row["metrics"])
    result = {}
    for k in fields:
        vals = [r["metrics"][k] for r in rows]
        defined = [v for v in vals if v is not None]
        result[k] = {
            "value": fmean(defined) if defined and len(defined) == len(vals) else None,
            "fixtures": len(vals), "defined_fixtures": len(defined), "fixture_cluster_ci95": None,
        }
        if k == "wdl_log_loss":
            # A probability of zero for the outcome gives infinite log loss.
            # JSON carries null and the count, not a finite clipped replacement.
            result[k]["infinite_fixtures"] = len(vals) - len(defined)
    # Resample fixture clusters, keeping all MC simulations within each fixture.
    # Use a common set of draws across metrics for deterministic paired reporting.
    if draws and len(clusters) > 1:
        keys = sorted(clusters)
        accum = []
        fields = [k for k in fields if result[k]["value"] is not None]
        for key in keys:
            vals = clusters[key]
            accum.append(([sum(r[k] for r in vals) for k in fields], len(vals)))
        rng = random.Random(BOOTSTRAP_SEED)
        saved = {k: [] for k in fields}
        for _ in range(draws):
            div, sums = 0, [0.0] * len(fields)
            for _ in keys:
                metrics, count = accum[rng.randrange(len(keys))]
                div += count
                for i, value in enumerate(metrics):
                    sums[i] += value
            for k, value in zip(fields, sums):
                saved[k].append(value / div)
        for k, vals in saved.items():
            result[k]["fixture_cluster_ci95"] = [quantile(vals, 0.025), quantile(vals, 0.975)]
    return result


def calibration(rows):
    out = {}
    for j, label in enumerate(CLASSES):
        bins = [[] for _ in range(CALIBRATION_BINS)]
        for r in rows:
            p = r["probability_wdl"][j]
            bins[min(CALIBRATION_BINS - 1, int(p * CALIBRATION_BINS))].append((p, r["observed_wdl"] == label))
        records = []
        for i, values in enumerate(bins):
            records.append({"lower": i/CALIBRATION_BINS, "upper": (i+1)/CALIBRATION_BINS,
                            "fixtures": len(values),
                            "mean_predicted": fmean(p for p, _ in values) if values else None,
                            "observed_frequency": fmean(y for _, y in values) if values else None})
        ece = (sum(b["fixtures"] * abs(b["mean_predicted"] - b["observed_frequency"])
                   for b in records if b["fixtures"]) / len(rows)) if rows else None
        out[label] = {"bins": records, "ece": ece}
    return out


def aggregate_stats(rows):
    output = {}
    for side in ("home", "away"):
        fields = {}
        for k in STATS:
            items = [r["stats_90"][side][k] for r in rows]
            errors = [item["absolute_error"] for item in items if item["absolute_error"] is not None]
            fields[k] = {"official_fixtures": sum(item["official_90"] is not None for item in items),
                         "forecast_fixtures": sum(item["forecast_mean"] is not None for item in items),
                         "paired_fixtures": len(errors), "mae": fmean(errors) if errors else None,
                         "status": "paired" if errors else "unavailable"}
        output[side] = fields
    return output


def compare(rows, draws, name):
    keys = CORE[:3]
    engine, other, delta = [], [], []
    for row in rows:
        base = row["comparators"].get(name)
        if base is None:
            continue
        ours = row["metrics"]
        key = row["cluster_id"]
        engine.append({"cluster_id": key, "metrics": ours})
        other.append({"cluster_id": key, "metrics": base})
        delta.append({"cluster_id": key, "metrics": {
            k: ours[k] - base[k] if base[k] is not None else None for k in keys
        }})
    if not engine:
        return {"status": "unavailable", "paired_fixtures": 0}
    return {"status": "compared_on_shared_fixtures", "paired_fixtures": len(engine),
            "engine": summarize_scores(engine, draws, keys),
            "baseline": summarize_scores(other, draws, keys),
            "engine_minus_baseline": summarize_scores(delta, draws, keys)}


def aggregate(rows, draws, include_stats=False):
    totals = {"fixtures": len(rows), "fixture_clusters": len({r["cluster_id"] for r in rows}),
              "mc_runs_not_independent_fixtures": sum(r["mc_runs"] for r in rows)}
    if not rows:
        return {**totals, "status": "unavailable_no_scored_fixtures", "scores": None, "calibration": None}
    comps = {k: compare(rows, draws, k) for k in ("elo", "poisson")}
    keys = CORE + ("home_goals_mae", "away_goals_mae")
    return {**totals, "status": "scored", "actual_wdl_counts":
            {k: sum(r["observed_wdl"] == k for r in rows) for k in CLASSES},
            "scores": summarize_scores(rows, draws, keys), "calibration": calibration(rows),
            "comparators": comps, **({"stats_90": aggregate_stats(rows)} if include_stats else {})}


def score_documents(forecasts, results, draws=2000):
    require(type(draws) is int and 0 <= draws <= 20_000, "bootstrap replicates must be in 0..20000")
    fst, rst = index_rows(forecasts, "forecasts"), index_rows(results, "results")
    scored, skipped = [], []
    for key in sorted(set(fst) | set(rst)):
        f, r = fst.get(key), rst.get(key)
        if f is None:
            issue = "no_frozen_forecast"
        elif r is None:
            issue = "no_official_result"
        elif r.get("score_90") is None:
            issue = "regulation_result_unavailable"
        elif not f.get("samples"):
            issue = "no_completed_regulation_samples"
        else:
            require(isinstance(f["samples"], list), f"{key}: samples must be a list")
            scored.append(score_one(f, r, forecasts.get("score_scope")))
            continue
        skipped.append({"fixture_id": key, "reason": issue})
    grouped = {}
    for kind in ("group", "competition_tier"):
        labels = sorted({r[kind] for r in scored if r[kind] is not None})
        grouped[kind] = {label: aggregate([r for r in scored if r[kind] == label], draws) for label in labels}
    return {"schema": VERSION, "score_scope": REGULATION_SCOPE,
            "probability_order": list(CLASSES), "dirichlet_alpha_per_class": DIRICHLET_ALPHA,
            "method": {"wdl_brier": "sum of squared errors over 3 classes, 0 to 2",
                       "wdl_log_loss": "negative natural log of realized regulation result probability",
                       "ties": "fractional credit across tied modes for WDL and exact score",
                       "goal_errors": "absolute error of Monte Carlo predictive means",
                       "calibration": "one-vs-rest five fixed left-closed equal-width bins, last includes 1",
                       "bootstrap": {"estimator": "resample whole fixture clusters with replacement",
                                     "replicates": draws, "seed": BOOTSTRAP_SEED,
                                     "minimum_clusters": 2, "interval": "percentile 2.5%/97.5%"},
                       "comparators": "only optional frozen Elo/Poisson probabilities; same matched fixtures",
                       "scope_warning": "ET/shootouts are never treated as regulation. Scoring does not prove pre-match provenance."},
            "coverage": {"frozen_forecasts": len(fst), "official_result_rows": len(rst),
                         "scored": len(scored), "not_scored": skipped},
            "overall": aggregate(scored, draws, include_stats=True),
            "by": grouped, "fixtures": scored}


def read(path):
    data = path.read_bytes()
    return json.loads(data), hashlib.sha256(data).hexdigest()


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--forecasts", type=Path, required=True)
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--bootstrap", type=int, default=2000)
    args = ap.parse_args()
    try:
        f, fh = read(args.forecasts)
        r, rh = read(args.results)
        output = score_documents(f, r, args.bootstrap)
        output["document_sha256"] = {"frozen_forecasts": fh, "official_results": rh}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, AttributeError) as err:
        ap.exit(2, f"historical_score: {err}\n")


if __name__ == "__main__":
    main()
