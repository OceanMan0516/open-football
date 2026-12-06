"""Frozen Liverpool–Leeds prospective forecast; this program never receives answers."""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess

FIXTURE = 'pl-liverpool-leeds-20261212'
DATE = '2026-12-12'
KICKOFF = datetime.fromisoformat('2026-12-12T15:00:00+00:00')
CORE = '50fb981f08c8ab54151ede5f957acfffa0e94461'
DATABASE = 'a10a86ab7ed27a96c67c97f4518e0274cd612bfc12198224e3abd649e4f46099'
ARCHIVE = '533b49fd9fb4d08aa1a34fa25be2ebdb9d1c185c'
CLUBS = [676, 671]
SEEDS = [int.from_bytes(hashlib.sha256(f'prospective-v1|{FIXTURE}|{i}'.encode()).digest()[:8], 'big') >> 1
         for i in range(20)]


def now():
    return datetime.now(timezone.utc)


def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def require(ok, error):
    if not ok:
        raise ValueError(error)


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('binary', 'database', 'out'):
        p.add_argument('--' + name, required=True, type=Path)
    p.add_argument('--official', type=Path)
    p.add_argument('--source', type=Path, help='Raw official capture or envelope of pre-kick captures')
    a = p.parse_args()
    started = now()
    require(started < KICKOFF, 'kickoff cutoff reached; cannot run prospective forecast')
    require(git('rev-parse', 'HEAD:src/core') == CORE and not git('status', '--porcelain', '--', 'src/core'),
            'core differs from frozen baseline')
    require(sha(a.database) == DATABASE, 'unverified database bytes')
    require(not Path('experiments/match_input_results').exists(), 'answer files must be isolated')
    require(bool(a.official) == bool(a.source), 'official mode needs staged source capture')
    official = json.loads(a.official.read_text()) if a.official else None
    if official is not None:
        require(official['fixture_id'] == FIXTURE and not official.get('exploratory', False)
                and datetime.fromisoformat(official['kickoff_utc']) == KICKOFF
                and official['source_sha256'] == sha(a.source)
                and [official[s]['club_id'] for s in ('home', 'away')] == CLUBS, 'wrong fixture or source bytes')
        require(datetime.fromisoformat(official['lineups_published_utc']) <= started,
                'official confirmation was not available at forecast start')
        require(all(len(official[s]['bench']) == 9 for s in ('home', 'away')), 'official bench incomplete')
    a.out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, OPEN_FOOTBALL_VERIFIED_DB_SHA256=DATABASE)
    env.pop('OPEN_FOOTBALL_EXPLORATORY_ONLY', None)
    def match(item):
        i, seed = item
        path = a.out / f'seed-{i:02d}.json'
        args = [str(a.binary.resolve()), 'native-match', *(str(c) for c in CLUBS), str(seed), DATE, str(path)]
        if official is not None:
            args += ['--lineups', str(a.official)]
        with (a.out / f'seed-{i:02d}.log').open('w') as log:
            subprocess.run(args, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=120, env=env)
        r = json.loads(path.read_text())
        require(r['completed'] and r['seed'] == seed and r['match_time_ms'] >= 5400000, 'incomplete match')
        g = collections.Counter(e['side'] for e in r['goals'])
        require(r['score'] == [g['home'], g['away']], 'inconsistent goal ledger')
        if official is not None:
            for s in ('home','away'):
                require([x['id'] for x in r[s]['starters']] == [x['id'] for x in official[s]['starters']]
                        and [x['id'] for x in r[s]['bench']] == official[s]['bench'], 'unexpected roster')
        return r
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(match, enumerate(SEEDS)))
    sealed = now()
    require(sealed < KICKOFF, 'forecast ended too late; do not score as prospective')
    results = collections.Counter(tuple(r['score']) for r in rows)
    counts = [sum(n for (h,a),n in results.items() if rule(h,a)) for rule in
              (lambda h,a: h>a, lambda h,a: h==a, lambda h,a: h<a)]
    doc = dict(fixture_id=FIXTURE, kickoff_utc=KICKOFF.isoformat(), started_utc=started.isoformat(),
               forecast_written_utc=sealed.isoformat(), game_commit=git('rev-parse','HEAD'), core_tree=CORE,
               database_commit=ARCHIVE, database_sha256=DATABASE, binary_sha256=sha(a.binary),
               run_id=os.getenv('GITHUB_RUN_ID'), answers_read=False, seeds=SEEDS, completed=len(rows),
               lane='official-xi-prospective' if official else 'native-squad-prospective-control',
               lineup_sha256=sha(a.official) if official else None,
               lineup_source_sha256=sha(a.source) if official else None,
               home_draw_away=counts, score_counts=[[h,a,n] for (h,a),n in sorted(results.items())],
               raw_sha256={f'seed-{i:02d}.json':sha(a.out/f'seed-{i:02d}.json') for i in range(len(rows))})
    (a.out/'forecast.json').write_text(json.dumps(doc,indent=2)+'\n')
    print(f"{doc['lane']}: {len(rows)} completed; forecast SHA256 {sha(a.out/'forecast.json')}")


if __name__ == '__main__':
    main()
