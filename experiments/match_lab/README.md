# Open Football Match Lab

A static, independently runnable viewer for the native `open-football-native-replay/v1` Rust exporter. Open `index.html` locally and choose **匯入回放 JSON**. A score-only native receipt cannot be replayed. No server, service keys, external resources, or main project are needed.

To stage a package with a known native example:

```sh
python3 experiments/match_lab/embed.py path/to/native-replay.json --out experiments/match_lab/sample.js
node experiments/match_lab/check.cjs path/to/native-replay.json
```

Ship index.html, match.css, match.js, and sample.js in the same folder (the default sample.js is a null placeholder, not a fabricated example). Opening an embedded sample works offline, including with `file://` on desktop. If iOS Files previews HTML without executing scripts, open the static folder using a browser-capable local or trusted static host; this change does not deploy one.

Replay controls run off the native ball-axis clock and draw latest observed player samples at or before the selected ball timestamp. No future samples, physics, or rendering interpolation are used. A player appears based on starters and native substitution records; native red-card timestamps remove the player when present; substitution walkoff timing is not inferred. Numeric markers identify slots in the exported roster, **not** jersey numbers. The active drawing is an instrumentation view, not official match video. Only timestamped, goal-reconciled events can advance the score. Unknown values, including absent provenance, are explicitly shown as missing.

To package an already validated replay and the viewer into a **single HTML** for distribution:

```sh
node experiments/match_lab/check.cjs path/to/native-replay.json
python3 experiments/match_lab/embed.py path/to/native-replay.json --html Open-Football-Match-Lab.html
```

With Chrome installed, check the standalone page at a mobile viewport without a server:

```sh
google-chrome --headless --no-sandbox --disable-background-networking \
  --window-size=390,844 --dump-dom "file://$(realpath Open-Football-Match-Lab.html)" \
  | grep -E 'id="replay"[^>]*data-loaded="native"'
```

iPhone/iPad Files or a chat attachment preview may display the HTML without running JavaScript. A standalone HTML avoids loose folder dependencies but still needs a browser that executes local JavaScript.
