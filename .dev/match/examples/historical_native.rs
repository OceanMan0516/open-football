#[path = "historical/lineups.rs"]
mod lineups;

#[path = "../src/bin/native_match/replay.rs"]
mod replay;

use core::context::NaiveDate;
use core::r#match::squad::SelectionContext;
use core::r#match::{FootballEngine, MatchEngineConfig, MatchPlayer, MatchResultRaw, MatchSquad, MatchStatisticType};
use core::utils::random::engine::RandomEngine;
use database::{DatabaseGenerator, DatabaseLoader, OdbPlayer, WorldStart};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::error::Error;
use std::io;
use std::path::Path;
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

fn fail(msg: impl Into<String>) -> io::Error {
    io::Error::other(msg.into())
}

fn player(club_id: u32, p: &MatchPlayer, indexed: &HashMap<u32, &OdbPlayer>) -> Result<Value> {
    let row = indexed.get(&p.id).ok_or_else(|| fail(format!(
        "club {club_id}: selected player {} is not a native source row", p.id
    )))?;
    let registered = row.loan.as_ref().map_or(row.club_id, |loan| loan.to_club_id);
    if registered != club_id {
        return Err(fail(format!("player {} source club {registered} does not match {club_id}", p.id)).into());
    }
    Ok(json!({
        "id": p.id,
        "name": format!("{} {}", row.first_name, row.last_name).trim(),
        "source_club_id": row.club_id,
        "registered_club_id": registered,
        "source_ca": row.current_ability,
        "engine_ca": p.player_attributes.current_ability,
        "source_height_cm": row.height,
        "source_weight_kg": row.weight,
        "source_primary_position": row.recorded_position().map(|pos| format!("{pos:?}")),
        "tactical_position": format!("{:?}", p.tactical_position),
        "source_skills": row.recorded_skills(),
        "engine_skills": p.skills,
    }))
}

fn side(club_id: u32, club_name: &str, squad: &MatchSquad, indexed: &HashMap<u32, &OdbPlayer>) -> Result<Value> {
    if squad.main_squad.len() != 11 {
        return Err(fail(format!("{} selected {} starters, expected 11", squad.team_name, squad.main_squad.len())).into());
    }
    let starters: Vec<_> = squad.main_squad.iter().map(|p| player(club_id, p, indexed)).collect::<Result<_>>()?;
    let bench: Vec<_> = squad.substitutes.iter().map(|p| player(club_id, p, indexed)).collect::<Result<_>>()?;
    let mut ca: Vec<_> = squad.main_squad.iter().map(|p| p.player_attributes.current_ability).collect();
    ca.sort_unstable();
    Ok(json!({
        "club_id": club_id, "club_name": club_name, "team_id": squad.team_id, "name": squad.team_name,
        "formation": format!("{:?}", squad.tactics.tactic_type),
        "starters": starters, "bench": bench, "starting_ca_sorted": ca,
        "native_source_player_ids_only": true,
        "coach_source": "native world staff/engine fallback; not confirmed as a real-life coach",
        "skill_provenance": "source_skills zero denotes missing; engine_skills include CA-anchored generation and native fitting",
    }))
}

fn stats(raw: &MatchResultRaw, ids: &HashSet<u32>, idx: usize) -> Value {
    let lines: Vec<_> = ids.iter().filter_map(|id| raw.player_stats.get(id)).collect();
    macro_rules! sum {
        ($field:ident) => { lines.iter().map(|s| u32::from(s.$field)).sum::<u32>() };
    }
    let attempts = sum!(passes_attempted);
    let completed = sum!(passes_completed);
    let ticks = |i: usize| raw.tally.team_census.ledger[i].iter().map(|s| s.possession_ticks).sum::<u64>();
    let own = ticks(idx);
    let total = own + ticks(1 - idx);
    json!({
        "shots": sum!(shots_total), "shots_on_target": sum!(shots_on_target),
        "passes_attempted": attempts, "passes_completed": completed,
        "pass_completion_pct": (attempts != 0).then(|| completed as f64 * 100.0 / attempts as f64),
        "possession_ticks": own,
        "possession_pct": (total != 0).then(|| own as f64 * 100.0 / total as f64),
        "tackles": sum!(tackles), "interceptions": sum!(interceptions),
        "miscontrols": sum!(miscontrols), "keeper_saves": sum!(saves),
        "fouls": sum!(fouls), "blocks": sum!(blocks), "clearances": sum!(clearances)
    })
}

fn member_ids(s: &MatchSquad) -> HashSet<u32> {
    s.main_squad.iter().chain(&s.substitutes).map(|p| p.id).collect()
}

#[derive(Default)]
struct Options<'a> {
    replay: Option<&'a Path>,
    lineups: Option<lineups::HistoricalLineups>,
    validate_only: bool,
}

impl<'a> Options<'a> {
    fn parse(args: &'a [String], date: NaiveDate) -> Result<Self> {
        let mut out = Self::default();
        let mut args_iter = args[5..].iter();
        while let Some(flag) = args_iter.next() {
            match flag.as_str() {
                "--replay" if out.replay.is_none() => {
                    let path = args_iter.next().ok_or_else(|| fail("--replay requires path"))?;
                    if path == &args[4] { return Err(fail("replay and receipt paths must be different").into()); }
                    out.replay = Some(Path::new(path));
                }
                "--lineups" if out.lineups.is_none() => {
                    let path = args_iter.next().ok_or_else(|| fail("--lineups requires path"))?;
                    if path == &args[4] { return Err(fail("lineups and receipt paths must be different").into()); }
                    out.lineups = Some(lineups::HistoricalLineups::read(
                        Path::new(path), date, [args[0].parse()?, args[1].parse()?],
                    )?);
                }
                "--validate-lineups-only" if !out.validate_only => out.validate_only = true,
                flag => return Err(fail(format!("unknown/repeated flag {flag}")).into()),
            }
        }
        if out.validate_only && (out.lineups.is_none() || out.replay.is_some()) {
            return Err(fail("--validate-lineups-only needs --lineups and forbids --replay").into());
        }
        Ok(out)
    }
}

fn one(args: &[String], opts: &Options<'_>, date: NaiveDate, world: &core::SimulatorData, indexed: &HashMap<u32, &OdbPlayer>, hydration_s: f64) -> Result<()> {
    let home_club: u32 = args[0].parse()?;
    let away_club: u32 = args[1].parse()?;
    if home_club == away_club {
        return Err(fail("home and away must be distinct clubs").into());
    }
    let seed: u64 = args[2].parse()?;
    let home_club_row = world.club(home_club).ok_or_else(|| fail(format!("world does not contain club {home_club}")))?;
    let away_club_row = world.club(away_club).ok_or_else(|| fail(format!("world does not contain club {away_club}")))?;
    let home = home_club_row.teams.main().ok_or_else(|| fail(format!("no native main team for club {home_club}")))?;
    let away = away_club_row.teams.main().ok_or_else(|| fail(format!("no native main team for club {away_club}")))?;
    let ctx = SelectionContext { date, ..SelectionContext::default() };
    let [home, away] = match &opts.lineups {
        Some(historical) => historical.squads((home_club_row, home), (away_club_row, away), indexed, &ctx)?,
        None => [home.get_enhanced_match_squad(&[], &ctx), away.get_enhanced_match_squad(&[], &ctx)],
    };
    let home_json = side(home_club, &home_club_row.name, &home, indexed)?;
    let away_json = side(away_club, &away_club_row.name, &away, indexed)?;
    let h = member_ids(&home);
    let a = member_ids(&away);
    if home.team_id == away.team_id || h.len() != 11 + home.substitutes.len() || a.len() != 11 + away.substitutes.len() || !h.is_disjoint(&a) {
        return Err(fail("duplicate team or ambiguous native player membership").into());
    }
    let teams = [home.team_id, away.team_id];
    let out = Path::new(&args[4]);
    let tmp = out.with_extension("json.partial");
    let historical = opts.lineups.as_ref().map(lineups::HistoricalLineups::provenance);
    if opts.validate_only {
        let validated = json!({
            "schema":"open-football-lineup-validation/v1", "lineup_validated":true, "completed":false,
            "simulation_executed":false, "date":date.to_string(), "home":home_json, "away":away_json,
            "historical_inputs":historical,
        });
        serde_json::to_writer_pretty(std::fs::File::create(&tmp)?, &validated)?;
        std::fs::rename(tmp, out)?;
        return Ok(());
    }
    let replay_path = opts.replay;
    if replay_path.is_some() {
        replay::NativeReplay::enable();
    }
    let started = Instant::now();
    let raw = FootballEngine::<840,545>::play_with_config(home, away, MatchEngineConfig {
        today: date, match_recordings: replay_path.is_some(), ..MatchEngineConfig::seeded(seed)
    });
    let elapsed_s = started.elapsed().as_secs_f64();
    if raw.match_time_ms < 90 * 60 * 1000 || raw.tally.ball_in_play_ms == 0 {
        return Err(fail(format!("native engine did not produce a complete timed match: {} ms", raw.match_time_ms)).into());
    }
    let score = raw.score.as_ref().ok_or_else(|| fail("no final score"))?;
    if [score.home_team.team_id, score.away_team.team_id] != teams {
        return Err(fail("result team IDs do not match kickoff teams").into());
    }
    let totals = [score.home_team.get(), score.away_team.get()];
    let mut goals = Vec::new();
    let mut seen_events = HashSet::new();
    let mut counted = [0u8; 2];
    let mut details: Vec<_> = score.detail().iter().filter(|g| g.stat_type == MatchStatisticType::Goal).collect();
    details.sort_by_key(|g| g.time);
    for g in details {
        // The engine records at impact and again from player statistics at full time.
        if !seen_events.insert((g.time, g.player_id, g.is_auto_goal)) {
            continue;
        }
        let owner = if h.contains(&g.player_id) { 0 } else if a.contains(&g.player_id) { 1 } else {
            return Err(fail(format!("goal actor {} is absent from both native squads", g.player_id)).into());
        };
        let scored_for = owner ^ usize::from(g.is_auto_goal);
        counted[scored_for] = counted[scored_for].checked_add(1).ok_or_else(|| fail("goal count overflow"))?;
        goals.push(json!({
            "time_ms": g.time, "player_id": g.player_id, "player_team_id": teams[owner],
            "scoring_team_id": teams[scored_for], "side": (if scored_for == 0 { "home" } else { "away" }),
            "own_goal": g.is_auto_goal, "origin": g.origin,
        }));
    }
    if counted != totals {
        return Err(fail(format!("goal events {counted:?} do not reconcile with engine score {totals:?}")).into());
    }
    let mut receipt = json!({
        "schema": "open-football-native-match/v1", "completed": true,
        "seed": seed, "date": date.to_string(), "hydration_s": hydration_s, "elapsed_s": elapsed_s,
        "home": home_json, "away": away_json, "score": totals, "goals": goals,
        "match_time_ms": raw.match_time_ms, "additional_time_ms": raw.additional_time_ms,
        "ball_in_play_ms": raw.tally.ball_in_play_ms,
        "home_stats": stats(&raw, &h, 0), "away_stats": stats(&raw, &a, 1),
        "substitutions": raw.substitutions, "home_coach": raw.coach_home, "away_coach": raw.coach_away,
        "home_final_formation": raw.final_home_tactic, "away_final_formation": raw.final_away_tactic,
        "standard_of_football": raw.standard_of_football,
    });
    if let Some(provenance) = historical {
        receipt["historical_inputs"] = provenance;
    }
    if let Some(path) = replay_path {
        replay::NativeReplay::write(path, &raw, &receipt)?;
    }
    serde_json::to_writer_pretty(std::io::BufWriter::new(std::fs::File::create(&tmp)?), &receipt)?;
    std::fs::rename(tmp, out)?;
    println!("native match {home_club}–{away_club}: {}–{}, {} ms ({elapsed_s:.2}s)", totals[0], totals[1], raw.match_time_ms);
    Ok(())
}

fn run(args: &[String]) -> Result<()> {
    if args.len() < 5 {
        return Err(fail("usage: historical_native native-match HOME AWAY SEED DATE RECEIPT_JSON [--replay REPLAY_JSON] [--lineups VERIFIED_JSON [--validate-lineups-only]]").into());
    }
    let date = NaiveDate::parse_from_str(&args[3], "%Y-%m-%d")?;
    let opts = Options::parse(args, date)?;
    WorldStart::pin_generation_date(date).map_err(fail)?;
    let start = Instant::now();
    let db = DatabaseLoader::load();
    let odb = db.players_odb.as_ref().ok_or_else(|| fail("compiled database has no native players"))?;
    let indexed: HashMap<_,_> = odb.records().map(|row| (row.id, row)).collect();
    if indexed.is_empty() {
        return Err(fail("compiled database contains zero native rows").into());
    }
    // One generation worker makes the fixed hydration seed independent of Rayon scheduling.
    rayon::ThreadPoolBuilder::new().num_threads(1).build()?.install(|| {
        RandomEngine::set_seed(20261206);
        let world = DatabaseGenerator::generate(&db);
        RandomEngine::set_seed(20261207);
        one(args, &opts, date, &world, &indexed, start.elapsed().as_secs_f64())
    })
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let args = match args.split_first() {
        Some((mode, tail)) if mode == "native-match" => tail,
        _ => &[],
    };
    if let Err(err) = run(args) {
        eprintln!("native-match: {err}");
        std::process::exit(2);
    }
}
