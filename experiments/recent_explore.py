#!/usr/bin/env python3
"""Outcome-isolated native replay of an explicitly non-blind recent cohort."""
import argparse, collections, concurrent.futures, hashlib, json, os, pathlib
import re, subprocess, time
from datetime import datetime, timezone

FROZEN = "50fb981f08c8ab54151ede5f957acfffa0e94461"
ARCHIVE = "a10a86ab7ed27a96c67c97f4518e0274cd612bfc12198224e3abd649e4f46099"
ARCHIVE_COMMIT = "533b49fd9fb4d08aa1a34fa25be2ebdb9d1c185c"
N = 20
LANE = "exploratory-not-a-blind-test"

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def dump(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    tmp.replace(path)

def check(v, message):
    if not v:
        raise ValueError(message)

def load(path):
    return json.loads(path.read_text(encoding="utf-8"))

def git(*args):
    return subprocess.check_output(["git",*args],text=True).strip()

def seed(fixture_id, index):
    return int.from_bytes(hashlib.sha256(f"recent-explore-v1|{fixture_id}|{index}".encode()).digest()[:8],"big") & ((1<<63)-1)

def native(binary, env, case, idx, lineup_path, out, *, validate=False):
    doc=load(lineup_path)
    home,away=(doc[s]["club_id"] for s in ("home","away"))
    match_seed=seed(case[0],idx)
    tag="validation" if validate else f"seed-{idx:02d}"
    p=out/(tag+".json")
    args=[str(binary),"native-match",str(home),str(away),str(match_seed),case[2],str(p),"--lineups",str(lineup_path)]
    if validate:
        args.append("--validate-lineups-only")
    elif idx==0:
        args.extend(["--replay",str(out/"seed-00.replay.json")])
    with (out/(tag+".log")).open("w",encoding="utf-8") as log:
        pack=subprocess.run(args,text=True,stdout=log,stderr=subprocess.STDOUT,timeout=150,env=env)
    if pack.returncode != 0:
        msg=(out/(tag+".log")).read_text(encoding="utf-8",errors="replace")
        raise ValueError(msg.splitlines()[-1] if msg.strip() else f"native runner exit {pack.returncode}")
    r=load(p)
    for side in ("home","away"):
        check([a["id"] for a in r[side]["starters"]]==[a["id"] for a in doc[side]["starters"]],f"{side}: starter mismatch")
        check([a["id"] for a in r[side]["bench"]]==doc[side]["bench"],f"{side}: bench mismatch")
    check(r["historical_inputs"]["database_sha256"]==ARCHIVE,"native DB receipt mismatch")
    check(r["historical_inputs"]["mode"]=="exploratory_not_blind","unexpected evidence lane")
    if validate:
        check(r["lineup_validated"] and r["simulation_executed"] is False, "validator ran a match")
        return None
    check(r["completed"] and r["seed"] == match_seed and r["match_time_ms"]>=5_400_000,"not full native regulation")
    sides=collections.Counter(g["side"] for g in r["goals"])
    check(r["score"] == [sides["home"],sides["away"]], "score and goal ledger differ")
    if idx==0:
        replay=load(out/"seed-00.replay.json")
        check(replay["duration_ms"]==r["match_time_ms"] and len(replay["players"])>=22,"native replay incomplete")
    return r

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--binary",required=True,type=pathlib.Path)
    ap.add_argument("--inputs",required=True,type=pathlib.Path)
    ap.add_argument("--out",required=True,type=pathlib.Path)
    ap.add_argument("--database",required=True,type=pathlib.Path)
    a=ap.parse_args()
    check(git("rev-parse","HEAD:src/core")==FROZEN and not git("status","--porcelain","--","src/core"),"frozen core mismatch")
    check(digest(a.database)==ARCHIVE,"wrong archived ratings bytes")
    manifest=load(a.inputs/"cohort.json")
    check(manifest["schema"]=="recent-fixed-ten/v1" and manifest["archive_commit"]==ARCHIVE_COMMIT and manifest["archive_sha256"]==ARCHIVE,"invalid cohort")
    cases=manifest["cases"]
    check(len(cases)==10 and len({c[0] for c in cases})==10,"not the frozen ten cases")
    for c in cases:
        check(len(c)==6 and re.fullmatch(r"[a-z0-9-]+",c[0]) and c[5].startswith("https://"),"bad case")
    a.out.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,OPEN_FOOTBALL_VERIFIED_DB_SHA256=ARCHIVE,OPEN_FOOTBALL_EXPLORATORY_ONLY="1")
    check(not (pathlib.Path("experiments")/"match_input_results").exists(),"official results must not be present in the runner")
    notes=load(a.inputs/"coverage.json")
    summary={"schema":"recent-open-football-simulation-receipt/v1","lane":LANE,"core_tree":FROZEN,
        "native_database_sha256":ARCHIVE,"archive_commit":ARCHIVE_COMMIT,"commit":git("rev-parse","HEAD"),
        "run_id":os.getenv("GITHUB_RUN_ID"),"archived_at":datetime.now(timezone.utc).isoformat(),
        "cohort_sha256":digest(a.inputs/"cohort.json"),"answers_read":False,"strict_eligible":0,"strict_forecasts":0,"cases":[]}
    for c in cases:
        fid=c[0]
        row={"fixture_id":fid,"stratum":c[1],"date":c[2],"home":c[3],"away":c[4],"source":c[5],"strict_status":"blocked",**notes.get(fid,{})}
        lineup_path=a.inputs/(fid+".lineup.json")
        row["attempted"]=0
        if not lineup_path.is_file():
            row["exploratory_status"]="blocked_no_exact_XI_adapter_input"
            summary["cases"].append(row)
            continue
        doc=load(lineup_path)
        check(doc["fixture_id"]==fid and doc.get("exploratory") is True,"unsealed or nonexploratory fixture")
        row["input_sha256"]=digest(lineup_path)
        d=(a.out/fid).resolve()
        d.mkdir(exist_ok=True)
        dump(d/"input-lineups.json",doc)
        try:
            native(a.binary.resolve(),env,c,0,lineup_path.resolve(),d,validate=True)
        except (ValueError, subprocess.TimeoutExpired, OSError) as e:
            row["exploratory_status"]="native_validation_blocked"
            row["native_reason"]=str(e)
            summary["cases"].append(row);dump(a.out/"summary.json",summary)
            continue
        t=time.monotonic()
        rows=[]; failures={}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures={pool.submit(native,a.binary.resolve(),env,c,i,lineup_path.resolve(),d):i for i in range(N)}
            for future in concurrent.futures.as_completed(futures):
                idx=futures[future]
                try:rows.append(future.result())
                except (ValueError, subprocess.TimeoutExpired, OSError) as e:failures[str(idx)]=str(e)
        scores=collections.Counter(tuple(x["score"]) for x in rows)
        h=sum(n for (a0,a1),n in scores.items() if a0>a1)
        l=sum(n for (a0,a1),n in scores.items() if a0<a1)
        row.update(attempted=N,completed=len(rows),failed=len(failures),failure_reasons=failures,
            exploratory_status="complete" if len(rows)==N else "partial_or_failed", home_draw_away=[h,len(rows)-h-l,l],
            scores=[{"score":list(score),"count":n} for score,n in sorted(scores.items())],
            avg_shots=([sum(r[s+"_stats"]["shots"] for r in rows)/len(rows) for s in ("home","away")] if rows else None),
            total_match_cpu_reference_s=round(sum(r["elapsed_s"] for r in rows),2), wall_s=round(time.monotonic()-t,2))
        summary["cases"].append(row)
        dump(a.out/"summary.json",summary)
    summary["completed_exploratory_simulations"]=sum(x.get("completed",0) for x in summary["cases"])
    summary["completed_exploratory_fixtures"]=sum(x.get("completed",0)==N for x in summary["cases"])
    dump(a.out/"summary.json",summary)
    print(f"{len(cases)} screened; {summary['completed_exploratory_fixtures']} exploratory full sets, {summary['completed_exploratory_simulations']} matches; no blind score.")

if __name__=="__main__":
    main()
