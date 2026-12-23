//! Every action Kiru offers, defined once. The CLI and the MCP server both go through `dispatch`,
//! so an agent and a person get exactly the same behavior.
use crate::{config::Config, daemon, rec, trig};
use serde_json::{json, Value};

/// (name, description, properties as JSON, required keys)
pub const TOOLS: &[(&str, &str, &str, &[&str])] = &[
    ("status", "Is the recorder running, how many seconds are buffered, how many clips exist, which triggers are on.", "{}", &[]),
    ("save_clip", "Save the last N seconds of the always-on buffer as an MP4 clip. May start up to 2 s early, never late. Audio has three sources: game, friends (Discord), me (mic). `audio` picks which are mixed into the clip's main track; `stems` keeps the three as their own tracks too.",
        r#"{"seconds":{"type":"integer","description":"How far back. Default 30, max is the buffer length."},"audio":{"type":"string","description":"comma list from game,friends,me. Default from config."},"stems":{"type":"boolean","description":"keep game/friends/me as separate tracks. Default from config."}}"#, &[]),
    ("remix_clip", "Make a new copy of a saved clip with a different main audio track, mixed from its game/friends/me tracks. Needs a clip saved with stems.",
        r#"{"id":{"type":"string"},"audio":{"type":"string","description":"comma list from game,friends,me"},"stems":{"type":"boolean"}}"#, &["id", "audio"]),
    ("list_clips", "List saved clips, newest first, with id, file path, duration, reason and source window.",
        r#"{"limit":{"type":"integer","description":"Default 20."}}"#, &[]),
    ("trim_clip", "Cut a clip losslessly (no re-encode) into a new clip. The original is kept. The start snaps to the keyframe before it.",
        r#"{"id":{"type":"string"},"start":{"type":"number","description":"seconds"},"end":{"type":"number","description":"seconds"}}"#, &["id", "start", "end"]),
    ("combine_clips", "Join clips, or parts of them, in order into one new clip (re-encoded on the graphics card, cut on the exact frame). Each entry is a clip id, or id@start-end for just that stretch in seconds. The clips must be recorded with the same settings. The originals are kept.",
        r#"{"clips":{"type":"array","items":{"type":"string"},"description":"in order, e.g. [\"20261220-191701\", \"20261220-191711@3-9.5\"]"}}"#, &["clips"]),
    ("extract_frames", "Write JPEGs from a clip so you can look at it. Give `every` (seconds between frames, max 60 frames) or `at` (list of seconds). Over MCP, up to 12 frames come back as images you can see; ask for fewer if you need to look.",
        r#"{"id":{"type":"string"},"every":{"type":"number"},"at":{"type":"array","items":{"type":"number"}}}"#, &["id"]),
    ("screenshot", "Save a full-screen PNG to the shots folder. Also how to find the pixel region of an on-screen banner for a trigger.", "{}", &[]),
    ("record_start", "Start a full recording: everything from now until record_stop becomes one clip. Costs no extra CPU, only disk.", "{}", &[]),
    ("record_stop", "Stop the full recording and save it as one clip.", "{}", &[]),
    ("bookmark", "Mark this moment in the running full recording. The marks (seconds into the clip) are saved in the clip's json under `bookmarks` when it stops.", "{}", &[]),
    ("trigger_list", "List auto-clip triggers (a screen region matched against a saved image).", "{}", &[]),
    ("trigger_learn", "Create or update a trigger from the pixels in a screen region: x,y,w,h. Learn from a saved clip (clip + at) or from the live screen after `delay` seconds. Crop just the word.",
        r#"{"name":{"type":"string"},"region":{"type":"string","description":"x,y,w,h in screen pixels"},"clip":{"type":"string"},"at":{"type":"number"},"delay":{"type":"number","description":"live only, default 3"}}"#, &["name", "region"]),
    ("trigger_set", "Change a trigger: enabled, threshold (0-1), pre/post seconds around the banner, cooldown seconds, fps. Takes effect after the recorder restarts.",
        r#"{"name":{"type":"string"},"enabled":{"type":"boolean"},"threshold":{"type":"number"},"pre":{"type":"integer"},"post":{"type":"integer"},"cooldown":{"type":"integer"},"fps":{"type":"integer"}}"#, &["name"]),
    ("trigger_score", "Run a trigger's template over a saved clip and report the best score and when it is above threshold. Use it to tune the threshold on real footage.",
        r#"{"name":{"type":"string"},"clip":{"type":"string"}}"#, &["name", "clip"]),
];

pub fn list() -> Vec<Value> {
    TOOLS
        .iter()
        .map(|(n, d, props, req)| {
            let props: Value = serde_json::from_str(props).expect("tool schema is valid JSON");
            json!({ "name": n, "description": d, "inputSchema": { "type": "object", "properties": props, "required": req } })
        })
        .collect()
}

/// A number argument: None if it wasn't given, an error if it was given but isn't a number.
fn num(a: &Value, k: &str) -> Result<Option<f64>, String> {
    match a.get(k).filter(|v| !v.is_null()) {
        None => Ok(None),
        Some(v) => v.as_f64().or_else(|| v.as_str()?.trim().parse().ok()).filter(|n: &f64| n.is_finite()).map(Some).ok_or_else(|| format!("'{k}' must be a number")),
    }
}

/// A true/false argument, same rules. Anything else is an error, not a quiet false.
fn flag(a: &Value, k: &str) -> Result<Option<bool>, String> {
    match a.get(k).filter(|v| !v.is_null()) {
        None => Ok(None),
        Some(v) => v.as_bool().or_else(|| match v.as_str()?.trim().to_ascii_lowercase().as_str() {
            "true" => Some(true),
            "false" => Some(false),
            _ => None,
        }).map(Some).ok_or_else(|| format!("'{k}' must be true or false")),
    }
}

/// Strings and numbers both read as text, because a JSON client may send an id like 7 as a number.
fn text(a: &Value, k: &str) -> Option<String> {
    a.get(k).filter(|v| !v.is_null()).map(|v| v.as_str().map(String::from).unwrap_or_else(|| v.to_string()))
}

fn need(a: &Value, k: &str) -> Result<String, String> {
    text(a, k).ok_or_else(|| format!("missing '{k}'"))
}

fn need_num(a: &Value, k: &str) -> Result<f64, String> {
    num(a, k)?.ok_or_else(|| format!("missing number '{k}'"))
}

fn list_of_nums(a: &Value, k: &str) -> Vec<f64> {
    match a.get(k) {
        Some(Value::Array(v)) => v.iter().filter_map(|x| x.as_f64()).collect(),
        Some(Value::String(s)) => s.split(',').filter_map(|x| x.trim().parse().ok()).collect(),
        Some(v) => v.as_f64().into_iter().collect(),
        None => vec![],
    }
}

fn region(a: &Value) -> Result<[u32; 4], String> {
    let v = list_of_nums(a, "region");
    match v[..] {
        [x, y, w, h] if v.iter().all(|n| *n >= 0.0) => Ok([x as u32, y as u32, w as u32, h as u32]),
        _ => Err("region must be four numbers: x,y,w,h".into()),
    }
}

/// "id" or "id@start-end" (seconds). Ids contain dashes too, so the range is only read after the @.
fn part(s: &str) -> Result<rec::Part, String> {
    let s = s.trim();
    let Some((id, range)) = s.split_once('@') else { return Ok(rec::Part { id: s.into(), range: None }) };
    let (a, b) = range.split_once('-').ok_or_else(|| format!("'{s}': a part is id@start-end"))?;
    let n = |x: &str| x.trim().parse::<f64>().ok().filter(|v| v.is_finite()).ok_or_else(|| format!("'{s}': start and end must be numbers"));
    Ok(rec::Part { id: id.trim().into(), range: Some((n(a)?, n(b)?)) })
}

fn parts(a: &Value) -> Result<Vec<rec::Part>, String> {
    match a.get("clips") {
        Some(Value::Array(v)) => v.iter().map(|x| part(x.as_str().ok_or("clips must be text like id or id@3-9")?)).collect(),
        Some(Value::String(s)) => s.split(',').filter(|x| !x.trim().is_empty()).map(part).collect(),
        _ => Err("missing 'clips' (a list of clip ids, or id@start-end)".into()),
    }
}

/// `audio` (list or "a,b") and `stems` from the arguments, falling back to the config.
fn pick(cfg: &Config, a: &Value) -> Result<rec::Pick, String> {
    let mix = match a.get("audio") {
        Some(Value::Array(v)) => v.iter().filter_map(|x| x.as_str().map(String::from)).collect(),
        Some(Value::String(s)) => s.split(',').map(|x| x.trim().to_string()).filter(|x| !x.is_empty()).collect(),
        _ => cfg.clip_audio.clone(),
    };
    Ok(rec::Pick { mix, stems: flag(a, "stems")?.unwrap_or(cfg.clip_stems) })
}

pub fn dispatch(cfg: &Config, name: &str, a: &Value) -> Result<Value, String> {
    match name {
        "status" => Ok(daemon::status(cfg)),
        "save_clip" => rec::save(cfg, num(a, "seconds")?.unwrap_or(30.0) as u32, "manual", None, &pick(cfg, a)?),
        "remix_clip" => rec::remix(cfg, &need(a, "id")?, &pick(cfg, a)?),
        "list_clips" => Ok(json!(rec::list(cfg, num(a, "limit")?.unwrap_or(20.0) as usize))),
        "trim_clip" => rec::trim(cfg, &need(a, "id")?, need_num(a, "start")?, need_num(a, "end")?),
        "combine_clips" => rec::combine(cfg, &parts(a)?),
        "extract_frames" => rec::frames(cfg, &need(a, "id")?, num(a, "every")?, &list_of_nums(a, "at")),
        "screenshot" => rec::screenshot(cfg),
        "record_start" => rec::record_start(cfg),
        "record_stop" => rec::record_stop(cfg, None),
        "bookmark" => rec::bookmark(cfg),
        "trigger_list" => Ok(json!(trig::list(cfg))),
        "trigger_learn" => trig::learn(cfg, &need(a, "name")?, region(a)?, text(a, "clip").as_deref(), num(a, "at")?.unwrap_or(0.0), num(a, "delay")?.unwrap_or(3.0)),
        "trigger_set" => {
            let n = need(a, "name")?;
            let mut t = trig::load(cfg, &n)?;
            if let Some(v) = flag(a, "enabled")? {
                t.enabled = v;
            }
            if let Some(v) = num(a, "threshold")? {
                // 0 would match a blank screen (a flat region scores 0) and save a clip every cooldown
                if !(v > 0.0 && v <= 1.0) {
                    return Err("threshold must be above 0 and at most 1".into());
                }
                t.threshold = v;
            }
            for (k, slot) in [("pre", &mut t.pre), ("post", &mut t.post), ("cooldown", &mut t.cooldown), ("fps", &mut t.fps)] {
                if let Some(v) = num(a, k)? {
                    *slot = v.max(if k == "fps" { 1.0 } else { 0.0 }) as u32;
                }
            }
            trig::save_trigger(cfg, &n, &t)?;
            Ok(json!({ "name": n, "trigger": t, "note": "restart the recorder (kiru-cli restart) to apply" }))
        }
        "trigger_score" => trig::score(cfg, &need(a, "name")?, &need(a, "clip")?),
        _ => Err(format!("unknown tool '{name}'")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_tool_has_a_valid_schema() {
        let l = list();
        assert_eq!(l.len(), TOOLS.len());
        for t in &l {
            assert_eq!(t["inputSchema"]["type"], "object");
        }
    }

    #[test]
    fn region_accepts_string_or_array() {
        assert_eq!(region(&json!({"region":"820,640,300,60"})).unwrap(), [820, 640, 300, 60]);
        assert_eq!(region(&json!({"region":[1,2,3,4]})).unwrap(), [1, 2, 3, 4]);
        assert!(region(&json!({"region":"1,2,3"})).is_err());
        assert!(region(&json!({})).is_err());
    }

    #[test]
    fn numeric_names_still_read_as_text() {
        assert_eq!(text(&json!({"name":7}), "name").as_deref(), Some("7"));
        assert_eq!(list_of_nums(&json!({"at":"1, 2.5"}), "at"), [1.0, 2.5]);
    }

    #[test]
    fn parts_read_ids_with_dashes_and_ranges() {
        let p = parts(&json!({"clips": ["20261220-191701", "20261220-191711-trim@3-9.5"]})).unwrap();
        assert_eq!((p[0].id.as_str(), p[0].range), ("20261220-191701", None));
        assert_eq!((p[1].id.as_str(), p[1].range), ("20261220-191711-trim", Some((3.0, 9.5))));
        assert_eq!(parts(&json!({"clips": "a, b@1-2"})).unwrap().len(), 2);
        assert!(parts(&json!({"clips": ["a@x-2"]})).is_err() && parts(&json!({"clips": ["a@5"]})).is_err() && parts(&json!({})).is_err());
    }

    #[test]
    fn bad_numbers_and_flags_are_errors_not_defaults() {
        assert_eq!(num(&json!({"x":"2.5"}), "x"), Ok(Some(2.5)));
        assert_eq!(num(&json!({}), "x"), Ok(None));
        assert!(num(&json!({"x":"abc"}), "x").is_err() && num(&json!({"x":"inf"}), "x").is_err());
        assert_eq!(flag(&json!({"x":"True"}), "x"), Ok(Some(true)));
        assert_eq!(flag(&json!({"x":false}), "x"), Ok(Some(false)));
        assert!(flag(&json!({"x":"yes"}), "x").is_err());
    }
}
