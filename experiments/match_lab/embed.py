"""Embed a trusted local Open Football native replay as an offline sample."""
import argparse
import json
from pathlib import Path

root = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("replay", type=Path)
target = parser.add_mutually_exclusive_group()
target.add_argument("--out", type=Path, help="write an external sample.js")
target.add_argument("--html", type=Path, help="write a portable single HTML file")
args = parser.parse_args()
replay = json.loads(args.replay.read_text(encoding="utf-8"))
if (replay.get("schema") != "open-football-native-replay/v1"
        or not replay.get("ball") or not replay.get("players") or not replay.get("receipt")):
    parser.error("expected Open Football native replay v1 with positions and match receipt")
payload = json.dumps(replay, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
# A team/player name from the input must never close an inline script.
payload = payload.replace("<", "\\u003c")
sample = "window.OPEN_FOOTBALL_SAMPLE = " + payload + ";\n"
out = args.html or args.out or root / "sample.js"
if args.html:
    page = (root / "index.html").read_text(encoding="utf-8")
    css = (root / "match.css").read_text(encoding="utf-8")
    ui = (root / "match.js").read_text(encoding="utf-8")
    page = page.replace('<link rel="stylesheet" href="match.css">', "<style>" + css + "</style>")
    page = page.replace('<script src="match.js"></script>', "<script>" + ui + "</script>")
    page = page.replace('<script src="sample.js"></script>', "<script>" + sample + "</script>")
    out.write_text(page, encoding="utf-8")
else:
    out.write_text(sample, encoding="utf-8")
print(out)
