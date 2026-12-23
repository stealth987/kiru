use kiru::{audio, config, daemon, keys, mcp, rec, sys, tools};
use serde_json::{json, Map, Value};
use std::{fs, time::Duration};

const HELP: &str = "kiru-cli: a tiny always-on screen clipper. Prints JSON, so people and agents use it the same way.

  start | stop | restart | status       run the background recorder
  save [seconds] [--audio game,me]      save the last N seconds (default 30); --audio picks the mixed track
                                        from game, friends, me; --stems false drops the separate tracks
  remix <id> --audio game,friends       new copy of a clip with a different mix
  list [limit]                          saved clips, newest first
  trim <id> --start S --end E           lossless cut into a new clip
  combine <id> <id>@3-9.5 <id> ...      join clips, or stretches of them, into one new clip
  frames <id> [--every S | --at 1,5,9]  JPEGs to look at
  shot | screenshot                     full-screen PNG into shots/ (also finds a banner's pixel region)
  record start | stop                   one long recording, saved as a single clip
  bookmark                              mark this moment in the running long recording
  trigger list | learn | set | score    auto-clip when a banner appears
      trigger learn <name> --region x,y,w,h [--clip <id> --at <sec>]
      trigger set <name> [--enabled false] [--threshold 0.9] [--pre 10] [--post 3]
      trigger score <name> --clip <id>
  settings ['<json>']                   what the Settings window shows, or save those settings
  key                                   wait for a key press and name it (for choosing a keybind)
  mcp                                   run as an MCP server on stdio
  run                                   run the recorder in this window (what start launches)

Files live in %USERPROFILE%\\Kiru (config.toml, clips, buffer, triggers, kiru.log).";

/// `--start 5 --end 9` -> {"start":"5","end":"9"}; the first bare word goes to `pos`. Values stay text (the
/// tools parse numbers and true/false themselves), so a clip or trigger named "007" isn't turned into 7.
fn flags(rest: &[String], pos: &str) -> Value {
    let mut m = Map::new();
    let mut i = 0;
    while i < rest.len() {
        if let Some(k) = rest[i].strip_prefix("--") {
            match rest.get(i + 1).filter(|n| !n.starts_with("--")) {
                Some(v) => {
                    m.insert(k.replace('-', "_"), json!(v));
                    i += 1;
                }
                None => {
                    m.insert(k.replace('-', "_"), json!(true));
                }
            }
        } else if !pos.is_empty() && !m.contains_key(pos) {
            m.insert(pos.into(), json!(rest[i]));
        }
        i += 1;
    }
    Value::Object(m)
}

/// What a settings screen needs: the settings, the microphones to choose from, and which keybinds Windows accepted.
fn settings(cfg: &config::Config) -> Result<Value, String> {
    let accepted: Value = fs::read_to_string(keys::status_file(cfg)).ok().and_then(|t| serde_json::from_str(&t).ok()).unwrap_or(json!({}));
    let mics: Vec<Value> = audio::mics().into_iter().map(|(id, name)| json!({ "id": id, "name": name })).collect();
    Ok(json!({ "settings": keys::read()?, "accepted": accepted, "mics": mics }))
}

/// Save settings given as JSON. `restarts`: the recorder has to restart for them ("later" = once the full recording stops).
fn set_settings(text: &str) -> Result<Value, String> {
    let mut s: keys::Settings = serde_json::from_str(text).map_err(|e| e.to_string())?;
    let before = keys::load().video();
    s.check()?;
    keys::save(&s)?;
    let restarts = if s.video() == before { "no" } else if rec::record_since().is_some() { "later" } else { "now" };
    Ok(json!({ "settings": s, "restarts": restarts }))
}

fn finish(r: Result<Value, String>) -> ! {
    match r {
        Ok(v) => {
            println!("{}", serde_json::to_string_pretty(&v).unwrap());
            std::process::exit(0)
        }
        Err(e) => {
            println!("{}", json!({ "error": e }));
            std::process::exit(1)
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cmd = args.first().map(String::as_str).unwrap_or("help");
    if matches!(cmd, "help" | "-h" | "--help") {
        println!("{HELP}");
        return;
    }
    let cfg = match config::Config::load() {
        Ok(c) => c,
        Err(e) => finish(Err(e)),
    };
    let rest = &args[1..];
    match cmd {
        "run" => finish(daemon::run(cfg, false, false).map(|_| json!({ "stopped": true }))),
        "start" => finish(daemon::start(&cfg)),
        "stop" => finish(daemon::stop(&cfg)),
        "restart" => finish(daemon::stop(&cfg).and_then(|_| daemon::start(&cfg))),
        "mcp" => mcp::serve(&cfg),
        "settings" => finish(rest.first().map_or_else(|| settings(&cfg), |t| set_settings(t))),
        "key" => finish(Ok(json!({ "key": sys::capture_combo(Duration::from_secs(10)).filter(|k| k != "esc") }))),
        "combine" => finish(tools::dispatch(&cfg, "combine_clips", &json!({ "clips": rest.join(",") }))),
        _ => {
            let (tool, pos, rest) = match cmd {
                "status" => ("status".to_string(), "", rest),
                "save" => ("save_clip".into(), "seconds", rest),
                "list" => ("list_clips".into(), "limit", rest),
                "trim" => ("trim_clip".into(), "id", rest),
                "remix" => ("remix_clip".into(), "id", rest),
                "frames" => ("extract_frames".into(), "id", rest),
                "shot" | "screenshot" => ("screenshot".into(), "", rest),
                "bookmark" => ("bookmark".into(), "", rest),
                "record" => match rest.first() {
                    Some(sub) => (format!("record_{sub}"), "", &rest[1..]),
                    None => finish(Err("record needs start or stop".into())),
                },
                "trigger" => match rest.first() {
                    Some(sub) => (format!("trigger_{sub}"), "name", &rest[1..]),
                    None => finish(Err("trigger needs list, learn, set or score".into())),
                },
                _ => finish(Err(format!("unknown command '{cmd}'. Try: kiru-cli help"))),
            };
            finish(tools::dispatch(&cfg, &tool, &flags(rest, pos)));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flags_turn_into_json() {
        let a: Vec<String> = ["abc", "--start", "5", "--end", "9.5", "--enabled", "false", "--flag"].map(String::from).to_vec();
        assert_eq!(flags(&a, "id"), json!({"id":"abc","start":"5","end":"9.5","enabled":"false","flag":true}));
        let a: Vec<String> = ["007"].map(String::from).to_vec();
        assert_eq!(flags(&a, "name"), json!({"name":"007"}));
        let a: Vec<String> = ["--region", "1,2,3,4"].map(String::from).to_vec();
        assert_eq!(flags(&a, "name"), json!({"region":"1,2,3,4"}));
    }
}
