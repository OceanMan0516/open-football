#!/usr/bin/env python3
"""Reproducible Match Lab smoke: closed input audit, native replay, offline browser."""
import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from native_actions_runner import check

HERE = Path(__file__).resolve().parent
UI = HERE / "match_lab"
EXAMPLE = HERE / "match_input_examples" / "real_madrid_barcelona_20251026.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def input_check(out):
    command = [sys.executable, "-B", str(HERE / "match_input.py"), "validate", str(EXAMPLE), "--db", str(HERE.parent / "src/database/src/data/database.db")]
    audit = subprocess.run(command, check=True, capture_output=True, text=True, timeout=60)
    dump(out / "historical-input-audit.json", json.loads(audit.stdout))
    strict = subprocess.run(command + ["--require-ready"], capture_output=True, text=True, timeout=60)
    try:
        negative = json.loads(strict.stdout)
    except ValueError:
        raise ValueError(f"unexpected strict input response: rc={strict.returncode}; {strict.stderr}") from None
    require(strict.returncode == 2 and negative.get("status") == "blocked" and negative.get("blockers"),
            f"historical partial input must be blocked explicitly, got {strict.returncode}: {negative}")
    dump(out / "historical-input-forecast-blocked.json", negative)
    print("Historical kickoff audit passed; pre-match readiness correctly blocked.", flush=True)


def recorded_series(series, duration, label):
    require(isinstance(series, list) and len(series) >= 2, f"missing series: {label}")
    prev = -1
    for row in series:
        require(isinstance(row, list) and len(row) >= 3 and
                all(type(x) in (int, float) and math.isfinite(x) for x in row),
                f"invalid recorded point: {label}")
        require(prev <= row[0] <= duration + 2000, f"bad timeline: {label}")
        prev = row[0]


def replay_check(path, native):
    replay = load(path)
    require(replay.get("schema") == "open-football-native-replay/v1", "bad replay schema")
    require(replay.get("receipt") == native, "replay receipt differs from native match receipt")
    duration = replay["duration_ms"]
    require(type(duration) is int and duration >= 5_400_000, "replay is not a complete match")
    require(duration == native["match_time_ms"], "replay time differs from native full-time")
    pitch = replay["pitch"]
    require(pitch["width"] > 0 and pitch["height"] > 0 and pitch["xy_meters_per_unit"] > 0,
            "pitch units missing")
    ball = replay["ball"]
    recorded_series(ball, duration, "ball")
    require(ball[0][0] <= 5000 and ball[-1][0] >= duration - 5000,
            "ball frames do not cover kickoff to full-time")
    players = replay["players"]
    starters = {str(p["id"]) for side in ("home", "away") for p in native[side]["starters"]}
    require(len(starters) == 22 and starters <= players.keys(), "missing starting players in replay")
    for name, points in players.items():
        recorded_series(points, duration, name)
    return replay


def render(out, binary, manifest):
    data = load(manifest)
    pinned = os.environ.get("NATIVE_DB_SHA256")
    require(pinned is None or data["database_sha256"] == pinned, "manifest DB digest mismatch")
    ordinary = [r for r in data["smoke"] if r["category"] == "strong-strong"]
    outlier = [r for r in data["batch"] if r["id"] == "strong-weak-01-a-04"]
    require(len(ordinary) == len(outlier) == 1, "reference fixtures not found")
    row = outlier[0]
    require((row["home_id"], row["away_id"], row["seed"], data["simulation_date"]) ==
            (59001469, 1708, 612060203, "2026-08-01"), "recorded diagnostic outlier inputs changed")
    rows = [("strong-strong", ordinary[0], [1, 2]), ("outlier", row, [0, 17])]
    report = {"engine_commit": os.getenv("GITHUB_SHA"), "run_id": os.getenv("GITHUB_RUN_ID"),
              "database_version": data["database_version"], "database_sha256": data["database_sha256"],
              "simulation_date": data["simulation_date"], "scope": "native simulation, not historical forecast",
              "samples": []}
    for tag, row, baseline_score in rows:
        row = {**row, "simulation_date": data["simulation_date"]}
        receipt = out / (tag + ".receipt.json")
        replay = out / (tag + ".replay.json")
        control = out / (tag + ".control.json")
        command = [str(binary.resolve()), "native-match", str(row["home_id"]), str(row["away_id"]),
                   str(row["seed"]), data["simulation_date"]]

        with (out / (tag + ".log")).open("w", encoding="utf-8") as log:
            subprocess.run(command + [str(receipt), "--replay", str(replay)], stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=150)
            subprocess.run(command + [str(control)], stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=60)
        native = load(receipt)
        check(native, row)
        check_plain = load(control)
        check(check_plain, row)
        parity_fields = ("home", "away", "score", "goals", "home_stats", "away_stats",
                         "match_time_ms", "ball_in_play_ms", "substitutions")
        require(all(native[k] == check_plain[k] for k in parity_fields),
                f"{tag}: enabling recording changed a native match result")
        replay_check(replay, native)
        subprocess.run(["node", str(UI / "check.cjs"), str(replay)], check=True, timeout=30)
        result = {"category": tag, "fixture_id": row["id"], "score": native["score"],
                  "home": native["home"]["club_name"], "away": native["away"]["club_name"],
                  "duration_ms": native["match_time_ms"], "elapsed_s": native["elapsed_s"],
                  "replay_sha256": sha256(replay), "receipt_sha256": sha256(receipt),
                  "capture_control_sha256": sha256(control), "capture_parity": True,
                  "historical_smoke_or_batch_score": baseline_score,
                  "score_matches_prior_baseline": native["score"] == baseline_score}
        report["samples"].append(result)
        dump(out / "match-lab-provenance.json", report)
        print(f"{tag}: {result['home']} {native['score']} {result['away']}; {native['match_time_ms']} ms",
              flush=True)


def browser(out):
    staged = out / "viewer"
    staged.mkdir(exist_ok=True)
    for name in ("index.html", "match.css", "match.js"):
        shutil.copy2(UI / name, staged / name)
    replay = out / "strong-strong.replay.json"
    subprocess.run([sys.executable, "-B", str(UI / "embed.py"), str(replay),
                    "--out", str(staged / "sample.js")], check=True, timeout=30)
    standalone = out / "Open-Football-Match-Lab.html"
    subprocess.run([sys.executable, "-B", str(UI / "embed.py"), str(replay),
                    "--html", str(standalone)], check=True, timeout=30)
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    require(chrome, "standard Linux runner has no Chrome or Chromium")
    with tempfile.TemporaryDirectory(prefix="match-lab-chrome-") as profile:
        probe = Path(profile) / "probe.html"
        action_check = """<script>
        (() => {
          const el = id => document.getElementById(id);
          const seek = el("seek"), initial = seek.value;
          el("next").click();
          if (Number(seek.value) !== Number(initial) + 1) throw Error("step did not advance");
          el("prev").click();
          if (seek.value !== initial) throw Error("step did not return");
          el("rate").value = ".25";
          el("play").click();
          if (el("play").textContent !== "暫停") throw Error("slow play did not start");
          el("play").click();
          if (el("play").textContent !== "播放") throw Error("pause did not work");
          seek.value = seek.max;
          seek.dispatchEvent(new Event("input"));
          const recorded = window.OPEN_FOOTBALL_SAMPLE.receipt.score.join(" : ");
          if (el("score").textContent !== recorded) throw Error("final score does not reconcile");
          el("replay").dataset.interactions = "verified";
        })();
        </script>"""
        probe.write_text(standalone.read_text(encoding="utf-8").replace("</body>", action_check + "</body>", 1), encoding="utf-8")
        with (out / "browser-stderr.log").open("w", encoding="utf-8") as stderr:
            rendered = subprocess.run(
                [chrome, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                 "--disable-background-networking", f"--user-data-dir={profile}/chrome",
                 "--window-size=390,844", "--virtual-time-budget=5000", "--dump-dom", probe.as_uri()],
                stdout=subprocess.PIPE, stderr=stderr, text=True, check=True, timeout=60,
            ).stdout
    # Verify a value written by JS only after inspecting the real replay.
    active = re.search(r'<section(?=[^>]*\bid="replay")(?=[^>]*\bdata-loaded="native")[^>]*>',
                      rendered)
    require(active and 'data-interactions="verified"' in active.group(0),
            "offline browser failed replay load or playback controls")
    (out / "browser-status.txt").write_text(active.group(0) + "\n", encoding="utf-8")
    with zipfile.ZipFile(out / "open-football-match-lab-offline.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for file in sorted(staged.iterdir()):
            z.write(file, file.name)
        z.write(out / "outlier.replay.json", "outlier.replay.json")
        z.write(out / "match-lab-provenance.json", "match-lab-provenance.json")
    print("Offline Chrome sample loaded; downloadable viewer packaged.", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("inputs", "render", "browser"):
        part = sub.add_parser(name)
        part.add_argument("--out", required=True, type=Path)
        if name == "render":
            part.add_argument("--bin", required=True, type=Path)
            part.add_argument("--manifest", required=True, type=Path)
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.mode == "inputs":
        input_check(out)
    elif args.mode == "render":
        render(out, args.bin, args.manifest)
    else:
        browser(out)


if __name__ == "__main__":
    main()
