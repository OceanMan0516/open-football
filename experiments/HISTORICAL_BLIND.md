# Open Football historical pilot

This pilot tests eligibility, not competitive accuracy. The Rust core tree is frozen at
`50fb981f08c8ab54151ede5f957acfffa0e94461` (same as 360-run baseline `2d5584e`).
The production/replay binaries, App, and main simulator remain unchanged. The isolated
Rust example is an **input adapter**: it does not certify or import historical coaching,
venue conditions, set pieces or competition rules. It must not stand in for an exact historical forecast.

- `historical_inputs/cohort_pilot.json`: one **screening candidate** per stratum, selected by dated
  schedule/document availability or competition-stage criterion prior to scoring, not a random representative sample.
  Any expansion must freeze the eligible list (including exclusions) and use the versioned ID hash
  within stratum. Publish exclusion reasons without substituting based on realized scores.
- `historical_preflight.py`: pre-match inputs only, file fingerprints, core verification, no outcomes,
  20 deterministic seeds per fixture, and structured exclusion reasons. No date-qualified rating,
  coach/arena/rules parity, or verified as-of sources means no native historical simulation.
- `historical_score.py`: independent score stage; race requires a sealed forecast bundle before
  opening a separate official-results file. W/D/L is based on regulation with stoppage only.
  Missing ET, penalties, saves, shots or other metrics are not replaced with guesses. One case per
  competition is an integration gate, not a defensible league-level calibration sample.
- `historical_team_prior.py`: version-pinned public-domain 2024 Brazilian league results for a
  separate retrospective, team-level Elo / Poisson forecast. The archived file revision is dated
  after the target, so do not label it strict although its 380 underlying match dates all predate the target.
  No target outcome is fetched by this program. It is not a substitute for an individual ratings snapshot.
- States: data screened, input blocked, adapter verified, simulated, forecast sealed, and outcome scored
  are distinct. This workflow only certifies completed stages; no stub or extrapolated score.

Before expanding to 120 matches: verify data licensing and actual pre-kickoff timestamps for official lineup and
ability bytes, verify through the isolated native wrapper with the exact archived database, test that
historical competition/rules and calendar are actually applied, then preserve one immutable pre-match
forecast bundle per fixture before independent Brier/log-loss scoring. Days with equal kickoff should
not update Elo against concurrently played matches. Historic result aggregators' "starting XI" labels
do not establish when the roster was publicly available.
