use super::{Result, fail};
use core::context::{DateTime, NaiveDate};
use core::r#match::squad::SelectionContext;
use core::r#match::{MatchPlayer, MatchSquad};
use core::{Club, MatchTacticType, Player, PlayerPositionType, Tactics, Team};
use database::OdbPlayer;
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::path::Path;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct HistoricalLineups {
    schema: String,
    fixture_id: String,
    date: String,
    kickoff_utc: String,
    lineups_published_utc: Option<String>,
    ratings_snapshot_utc: String,
    source_url: String,
    source_sha256: String,
    database_sha256: String,
    #[serde(default)]
    exploratory: bool,
    home: Roster,
    away: Roster,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Roster {
    club_id: u32,
    formation: MatchTacticType,
    starters: Vec<Starter>,
    bench: Vec<u32>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Starter {
    id: u32,
    role: PlayerPositionType,
}

impl HistoricalLineups {
    pub(super) fn read(path: &Path, date: NaiveDate, ids: [u32; 2]) -> Result<Self> {
        let input: Self = serde_json::from_reader(std::fs::File::open(path)?)?;
        // Only the verified external intake runner can attest that the exact compiled DB
        // embedded in this binary corresponds to the signed-off archive bytes.
        let verified_db = std::env::var("OPEN_FOOTBALL_VERIFIED_DB_SHA256")
            .map_err(|_| fail("pinned ratings archive has not been verified by the intake runner"))?;
        input.validate(date, ids, &verified_db)?;
        Ok(input)
    }

    fn sha256(s: &str) -> bool {
        s.len() == 64 && s.bytes().all(|value| value.is_ascii_hexdigit())
    }

    fn validate(&self, date: NaiveDate, ids: [u32; 2], verified_database_sha: &str) -> Result<()> {
        if self.schema != "open-football-native-lineups/v1"
            || self.fixture_id.trim().is_empty()
            || !self.source_url.starts_with("https://")
            || !Self::sha256(&self.source_sha256)
            || !Self::sha256(&self.database_sha256)
            || !self.database_sha256.eq_ignore_ascii_case(verified_database_sha)
        {
            return Err(fail("invalid fixture or source/ratings provenance; no simulation allowed").into());
        }
        let kickoff = DateTime::parse_from_rfc3339(&self.kickoff_utc)?;
        if self.exploratory && !matches!(std::env::var("OPEN_FOOTBALL_EXPLORATORY_ONLY").as_deref(), Ok("1")) {
            return Err(fail("exploratory lineups require explicit non-blind lane").into());
        }
        let published = self.lineups_published_utc.as_deref().map(DateTime::parse_from_rfc3339).transpose()?;
        if !self.exploratory && published.is_none() {
            return Err(fail("strict lineups require observed pre-kickoff publication time").into());
        }
        let ratings = DateTime::parse_from_rfc3339(&self.ratings_snapshot_utc)?;
        if [kickoff, ratings].iter().any(|value| value.offset().local_minus_utc() != 0)
            || published.as_ref().is_some_and(|p| p.offset().local_minus_utc() != 0 || *p >= kickoff)
            || self.date != date.to_string()
            || (date - kickoff.date_naive()).num_days().abs() > 1
            || ratings >= kickoff
        {
            return Err(fail("historical source timestamps do not qualify for this kickoff").into());
        }
        if [self.home.club_id, self.away.club_id] != ids || ids[0] == ids[1] {
            return Err(fail("historical clubs do not match the requested fixture").into());
        }
        let mut seen = HashSet::new();
        self.home.validate_roles_and_ids(&mut seen)?;
        self.away.validate_roles_and_ids(&mut seen)?;
        Ok(())
    }

    pub(super) fn squads(
        &self,
        home: (&Club, &Team),
        away: (&Club, &Team),
        indexed: &HashMap<u32, &OdbPlayer>,
        ctx: &SelectionContext,
    ) -> Result<[MatchSquad; 2]> {
        Ok([
            self.home.squad(home.0, home.1, indexed, ctx)?,
            self.away.squad(away.0, away.1, indexed, ctx)?,
        ])
    }

    pub(super) fn provenance(&self) -> Value {
        json!({
            "mode":if self.exploratory { "exploratory_not_blind" } else { "historical_lineup_input" },
            "fixture_id":self.fixture_id, "kickoff_utc":self.kickoff_utc,
            "lineups_published_utc":self.lineups_published_utc,
            "ratings_snapshot_utc":self.ratings_snapshot_utc,
            "source_url":self.source_url, "source_sha256":self.source_sha256,
            "database_sha256":self.database_sha256,
            "lineups":"explicit time-gated source IDs; no automatic replacement",
            "starting_formation":"explicit native shape and slots from verified intake; not live tactical reconstruction",
            "skills":"archived native inputs; engine may estimate missing specific ratings",
            "not_imported":["historical coach decisions","stadium/conditions","competition regulations","timed formations","set-piece assignments"]
        })
    }
}

impl Roster {
    fn validate_roles_and_ids(&self, seen: &mut HashSet<u32>) -> Result<()> {
        let tactics = Tactics::new(self.formation);
        if self.starters.len() != 11 || self.bench.is_empty() || self.bench.len() > 15
            || self.starters.iter().map(|starter| starter.role).ne(tactics.positions().iter().copied())
        {
            return Err(fail(format!("club {}: source XI does not match the supported native formation slots", self.club_id)).into());
        }
        if self.starters.iter().map(|starter| starter.id)
            .chain(self.bench.iter().copied())
            .any(|id| id == 0 || !seen.insert(id))
        {
            return Err(fail("native player IDs must be nonzero and unique across the fixture").into());
        }
        Ok(())
    }

    fn archived_player<'a>(
        &self, id: u32, players: &HashMap<u32, &'a Player>, indexed: &HashMap<u32, &OdbPlayer>,
    ) -> Result<(&'a Player, PlayerPositionType)> {
        let row = indexed.get(&id).ok_or_else(|| fail(format!("player {id} missing from the date-pinned native ratings archive")))?;
        let registered = row.loan.as_ref().map_or(row.club_id, |loan| loan.to_club_id);
        let player = players.get(&id)
            .filter(|_| registered == self.club_id && row.current_ability > 0)
            .ok_or_else(|| fail(format!("player {id} has no verified roster membership/rating for club {}", self.club_id)))?;
        let role = row.recorded_position().ok_or_else(|| fail(format!("player {id} has no native recorded role")))?;
        Ok((player, role))
    }

    fn squad(
        &self, club: &Club, team: &Team, indexed: &HashMap<u32, &OdbPlayer>, ctx: &SelectionContext,
    ) -> Result<MatchSquad> {
        let players: HashMap<_, _> = club.teams.iter().flat_map(|team| team.players.iter()).map(|p| (p.id,p)).collect();
        let to_match = |p: &Player, role| MatchPlayer::from_player(team.id, p, role, false, Some(ctx.date));
        let starters = self.starters.iter().map(|starter| {
            let (player, native_role) = self.archived_player(starter.id, &players, indexed)?;
            if native_role.is_goalkeeper() != starter.role.is_goalkeeper() {
                return Err(fail(format!("player {}: goalkeeper role does not match archive", starter.id)).into());
            }
            Ok(to_match(player, starter.role))
        }).collect::<Result<Vec<_>>>()?;
        let bench = self.bench.iter().map(|&id| {
            let (player, role) = self.archived_player(id, &players, indexed)?;
            Ok(to_match(player, role))
        }).collect::<Result<Vec<_>>>()?;
        let mut squad = team.get_enhanced_match_squad(&[], ctx);
        squad.tactics = Tactics::new(self.formation);
        squad.main_squad = starters;
        squad.substitutes = bench;
        squad.coach_snapshot = None;
        squad.familiarity = None;
        squad.captain_id = None;
        squad.vice_captain_id = None;
        squad.penalty_taker_id = None;
        squad.free_kick_taker_id = None;
        squad.selection_omissions.clear();
        squad.overlooked.clear();
        squad.selection = Default::default();
        Ok(squad)
    }
}
