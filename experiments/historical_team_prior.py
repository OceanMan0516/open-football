#!/usr/bin/env python3
"""Retrospective team-only Elo/Poisson fit. Does not open target outputs or engine data."""
from datetime import datetime, date
from collections import Counter
from hashlib import file_digest
from math import exp, factorial, sqrt
import argparse
import json
from pathlib import Path
import re

PRE = re.compile(r'^\s*(?:\d{2}:\d{2}\s+)?([^\n]+?)\s+v\s+([^\n]+?)\s+(\d+)\s*[-–]\s*(\d+)(?:\s+\(.*\))?\s*$')
DAY = re.compile(r'^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2})\s+(\d{1,2})(?:\s+(\d{4}))?\s*$')
SOURCE_URL = "https://raw.githubusercontent.com/openfootball/south-america/18fcfc41566d30928f6a683b9cdf3973e22c7974/brazil/2024_br1.txt"
SOURCE_SHA = "9c39f868c78e85e53758482a2138d986b412606af541cc65cba88af211c1860d"
ALIAS = ("SE Palmeiras","SC Corinthians Paulista")

def build(path):
    with path.open("rb") as f: checksum=file_digest(f,"sha256").hexdigest()
    if checksum != SOURCE_SHA:
        raise ValueError("team prior file does not match the pinned source bytes")
    rows=[]
    current=None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        a=DAY.match(line)
        if a:
            current=datetime.strptime(f"{a[1]} {a[2]} {a[3] or 2024}","%b %d %Y").date()
        b=PRE.match(line)
        if b and current:
            rows.append((current,b[1].strip(),b[2].strip(),int(b[3]),int(b[4])))
    if len(rows)!=380 or len({(d,h,a) for d,h,a,*_ in rows})!=380:
        raise ValueError(f"380 unique completed training rows required, found {len(rows)}")
    if max(r[0] for r in rows) >= date(2025,1,1):
        raise ValueError("training data cross cutoff")
    rows.sort()
    rating=Counter()
    # Simultaneous dates are updated together since exact kickoff times are not available.
    from itertools import groupby
    for _, group in groupby(rows, lambda r:r[0]):
        delta=Counter()
        for _,h,a,hg,ag in group:
            expected=1/(1+10**(-(rating[h]-rating[a]+60)/400))
            result=float(hg>ag) if hg!=ag else 0.5
            step=20*(result-expected)
            delta[h]+=step
            delta[a]-=step
        rating.update(delta)
    h,a=ALIAS
    d=sum(hg==ag for _,_,_,hg,ag in rows)/len(rows)
    ratio=10**((rating[h]-rating[a]+60)/400)
    tie=2*d/(1-d)*sqrt(ratio)
    elo=[x/(ratio+tie+1) for x in [ratio,tie,1]]
    gm_h=sum(r[3] for r in rows)/len(rows); gm_a=sum(r[4] for r in rows)/len(rows)
    hh=[r for r in rows if r[1]==h]; aa=[r for r in rows if r[2]==a]
    mean=lambda records, k, prior:(sum(r[k] for r in records)+8*prior)/(len(records)+8)
    lam_h=mean(hh,3,gm_h)*mean(aa,3,gm_h)/gm_h
    lam_a=mean(aa,4,gm_a)*mean(hh,4,gm_a)/gm_a
    p=[0.,0.,0.]
    for i in range(25):
        for j in range(25):
            p[0 if i>j else 1 if i==j else 2]+=exp(-lam_h-lam_a)*lam_h**i*lam_a**j/(factorial(i)*factorial(j))
    total=sum(p)
    return {"schema":"open-football-team-prior/v1","fixture_id":"cbf:829003",
            "scope":"retrospective team-only comparison; not native engine and not strict input-ready",
            "kickoff_at":"2025-04-12T21:30:00Z","source":SOURCE_URL,"source_sha256":checksum,
            "source_version_first_verified":"2026-05-28T14:12:12Z","archive_timing_caveat":"Game records precede cutoff; this source revision does not.",
            "training_rows":len(rows),"max_training_date":max(r[0] for r in rows).isoformat(),
            "wdl_order":["home","draw","away"],"baselines":{"elo":{"wdl":elo},
             "poisson":{"wdl":[x/total for x in p],"home_goals_lambda":lam_h,"away_goals_lambda":lam_a}},
            "answers_read":False}

if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--prior-only",required=True,type=Path)
    cli.add_argument("--out",required=True,type=Path)
    args=cli.parse_args()
    result=build(args.prior_only)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(f"{result['training_rows']} older league results, 1 target team-prior forecast, no answer read.")
