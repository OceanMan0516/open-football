use super::{Result, fail};
use core::MatchRuntime;
use core::r#match::{
    MatchEventData, MatchResultRaw, MatchStatisticType, PassEventData, RecordingScope,
    ResultPositionDataItem,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashSet};
use std::io::{BufReader, BufWriter, Write};
use std::path::Path;

const BALL_EXPORT_INTERVAL_MS: u64 = 120;
const PLAYER_EXPORT_INTERVAL_MS: u64 = 240;
const MAX_BALL_EDGE_OR_GAP_MS: u64 = 2_000;

#[derive(Serialize)]
struct Replay<'a> {
    schema: &'static str,
    pitch: Value,
    duration_ms: u64,
    provenance: Value,
    receipt: &'a Value,
    ball: Vec<&'a ResultPositionDataItem>,
    players: BTreeMap<u32, Vec<&'a ResultPositionDataItem>>,
    states: BTreeMap<u32, Vec<(u64, String)>>,
    events: Vec<&'a MatchEventData>,
    passes: Vec<&'a PassEventData>,
    cards: Vec<Value>,
}

#[derive(Deserialize)]
struct NativeStateSection {
    #[serde(default)]
    states: BTreeMap<u32, Vec<(u64, String)>>,
}

pub(super) struct NativeReplay;

impl NativeReplay {
    pub(super) fn enable() {
        MatchRuntime::set_recording_scope(RecordingScope::Full);
        MatchRuntime::set_events_mode(true);
    }

    /// Retain original recorder samples only; no frame interpolation occurs in export.
    fn compact(track: &[ResultPositionDataItem], interval: u64) -> Vec<&ResultPositionDataItem> {
        let mut rows = Vec::with_capacity(track.len() / 4 + 2);
        let mut last = None::<&ResultPositionDataItem>;
        for (index, row) in track.iter().enumerate() {
            let z_change = last.is_some_and(|prev| (prev.position.z > 0.01) != (row.position.z > 0.01));
            if index + 1 == track.len()
                || z_change
                || last.is_none_or(|prev| row.timestamp.saturating_sub(prev.timestamp) >= interval)
            {
                rows.push(row);
                last = Some(row);
            }
        }
        rows
    }

    fn validate_ball(track: &[ResultPositionDataItem], duration: u64) -> Result<()> {
        let valid_edges = track.first().is_some_and(|first| first.timestamp <= MAX_BALL_EDGE_OR_GAP_MS)
            && track.last().is_some_and(|last| {
                last.timestamp <= duration
                    && duration - last.timestamp <= MAX_BALL_EDGE_OR_GAP_MS
            });
        if !valid_edges || track.windows(2).any(|pair| {
            pair[1].timestamp < pair[0].timestamp
                || pair[1].timestamp - pair[0].timestamp > MAX_BALL_EDGE_OR_GAP_MS
        }) {
            return Err(fail("full replay lacks continuous native ball coverage").into());
        }
        Ok(())
    }

    fn cards(raw: &MatchResultRaw) -> Vec<Value> {
        let mut cards = Vec::new();
        let mut seen = HashSet::new();
        if let Some(score) = &raw.score {
            let mut details: Vec<_> = score.detail().iter().collect();
            details.sort_by_key(|event| event.time);
            for event in details {
                let kind = match event.stat_type {
                    MatchStatisticType::YellowCard => "yellow",
                    MatchStatisticType::RedCard => "red",
                    _ => continue,
                };
                if seen.insert((event.time, event.player_id, kind)) {
                    cards.push(json!({"time_ms":event.time, "player_id":event.player_id, "kind":kind}));
                }
            }
        }
        cards
    }

    pub(super) fn write(path: &Path, raw: &MatchResultRaw, receipt: &Value) -> Result<()> {
        let source = &raw.position_data;
        let duration = raw.match_time_ms;
        if source.recorded_segments().is_some() || !source.is_tracking_positions() || !source.is_tracking_events() {
            return Err(fail("native full tracking was not enabled").into());
        }
        Self::validate_ball(source.ball_track(), duration)?;
        let players: BTreeMap<_, _> = source.get_player_ids().into_iter().filter_map(|id| {
            source.player_track(id).map(|track| (id, Self::compact(track, PLAYER_EXPORT_INTERVAL_MS)))
        }).collect();
        for side in ["home", "away"] {
            let starters = receipt[side]["starters"].as_array().ok_or_else(|| fail("missing replay starters"))?;
            if starters.len() != 11 || !starters.iter().all(|player| {
                player["id"].as_u64().and_then(|id| u32::try_from(id).ok()).is_some_and(|id| {
                    players.get(&id)
                        .and_then(|track| track.first())
                        .is_some_and(|first| first.timestamp <= MAX_BALL_EDGE_OR_GAP_MS)
                })
            }) {
                return Err(fail(format!("missing native kickoff player trajectories for {side}")).into());
            }
        }
        // The existing native wire format already exposes state transitions.
        // Stream its JSON through a scratch file, reading only that section.
        // This avoids changing the core engine or allocating a giant JSON Value.
        let state_path = path.with_extension("states.partial");
        let state_result = (|| -> Result<NativeStateSection> {
            let mut writer = BufWriter::new(std::fs::File::create(&state_path)?);
            serde_json::to_writer(&mut writer, source)?;
            writer.flush()?;
            Ok(serde_json::from_reader(BufReader::new(std::fs::File::open(&state_path)?))?)
        })();
        let _ = std::fs::remove_file(&state_path);
        let states = state_result?.states;
        let mut events: Vec<_> = source.match_events().iter().collect();
        events.sort_by_key(|event| event.timestamp);
        let mut passes = source.get_passes_in_window(0, duration);
        passes.sort_by_key(|event| event.timestamp);
        let replay = Replay {
            schema: "open-football-native-replay/v1",
            pitch: json!({"width":840,"height":545,"xy_meters_per_unit":0.125,"z_unit":"metres"}),
            duration_ms: duration,
            provenance: json!({
                "position_source":"Open Football full position recorder",
                "timestamp_unit":"millisecond",
                "position_quantization":"native serialization; missing z means grounded/near-zero",
                "coverage":"start to full time; player tracks may include inactive touchline positions",
                "native_sampling_ms":30,
                "ball_export_interval_ms":BALL_EXPORT_INTERVAL_MS,
                "player_export_interval_ms":PLAYER_EXPORT_INTERVAL_MS,
                "export_selection":"native rows retained at nominal intervals and height transitions; stationary tracks naturally sparse",
                "states":"native engine state transitions, not model logits",
                "passes":"native pass event records intent/recipient; successful reception is not implied",
                "unavailable":["frame-synced owner", "body orientation", "instantaneous velocity", "ball spin", "true biometric data", "neural outputs"],
            }),
            receipt,
            ball: Self::compact(source.ball_track(), BALL_EXPORT_INTERVAL_MS),
            players,
            states,
            events,
            passes,
            cards: Self::cards(raw),
        };
        let tmp = path.with_extension("replay.json.partial");
        let mut file = BufWriter::new(std::fs::File::create(&tmp)?);
        serde_json::to_writer(&mut file, &replay)?;
        file.flush()?;
        std::fs::rename(tmp, path)?;
        Ok(())
    }
}
