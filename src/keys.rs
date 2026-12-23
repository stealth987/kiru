//! Key names, and the keybind settings the menu edits (app.toml in the Kiru folder).
//! A keybind is text like "F9" or "ctrl+shift+S". Any number of them can sit on one action.
use crate::config::{home, Config};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeMap, fs};

pub const ACTIONS: [&str; 4] = ["clip", "screenshot", "record", "bookmark"];
pub const FPS: [u32; 3] = [30, 60, 120];
/// What the resolution menu offers: its name in app.toml and the picture height. "native" records the screen as it is.
pub const SIZES: [(&str, u32); 4] = [("native", 0), ("1440p", 1440), ("1080p", 1080), ("720p", 720)];

// Modifier flags are the same numbers Windows uses for RegisterHotKey.
const MODS: [(&str, u32); 4] = [("ctrl", 2), ("alt", 1), ("shift", 4), ("win", 8)];

const NAMED: &[(&str, u32)] = &[
    ("space", 0x20), ("enter", 0x0D), ("tab", 0x09), ("esc", 0x1B), ("backspace", 0x08),
    ("insert", 0x2D), ("delete", 0x2E), ("home", 0x24), ("end", 0x23), ("pageup", 0x21), ("pagedown", 0x22),
    ("left", 0x25), ("up", 0x26), ("right", 0x27), ("down", 0x28),
    ("pause", 0x13), ("printscreen", 0x2C), ("scrolllock", 0x91),
    (";", 0xBA), ("=", 0xBB), (",", 0xBC), ("-", 0xBD), (".", 0xBE), ("/", 0xBF),
    ("`", 0xC0), ("[", 0xDB), ("\\", 0xDC), ("]", 0xDD), ("'", 0xDE),
];

fn key_vk(name: &str) -> Option<u32> {
    let n = name.to_ascii_lowercase();
    if let Some(&(_, vk)) = NAMED.iter().find(|(k, _)| *k == n) {
        return Some(vk);
    }
    if let Some(num) = n.strip_prefix('f').and_then(|d| d.parse::<u32>().ok()).filter(|d| (1..=24).contains(d)) {
        return Some(0x70 + num - 1);
    }
    if let Some(d) = n.strip_prefix("numpad").and_then(|d| d.parse::<u32>().ok()).filter(|d| *d <= 9) {
        return Some(0x60 + d);
    }
    match n.as_bytes() {
        [c] if c.is_ascii_alphanumeric() => Some(c.to_ascii_uppercase() as u32),
        _ => None,
    }
}

fn vk_key(vk: u32) -> Option<String> {
    Some(match vk {
        0x70..=0x87 => format!("F{}", vk - 0x6F),
        0x60..=0x69 => format!("numpad{}", vk - 0x60),
        0x30..=0x39 | 0x41..=0x5A => (vk as u8 as char).to_string(),
        _ => NAMED.iter().find(|(_, v)| *v == vk)?.0.to_string(),
    })
}

/// "Ctrl+f9" -> (modifier flags, virtual key)
pub fn parse(spec: &str) -> Option<(u32, u32)> {
    let (mut mods, mut vk) = (0u32, None);
    for part in spec.split('+').map(str::trim) {
        match MODS.iter().find(|(m, _)| m.eq_ignore_ascii_case(part)) {
            Some(&(_, f)) => mods |= f,
            None if vk.is_none() => vk = Some(key_vk(part)?),
            None => return None, // two non-modifier keys
        }
    }
    vk.map(|v| (mods, v))
}

pub fn name_of(mods: u32, vk: u32) -> Option<String> {
    let mut parts: Vec<String> = MODS.iter().filter(|(_, f)| mods & f != 0).map(|(m, _)| m.to_string()).collect();
    parts.push(vk_key(vk)?);
    Some(parts.join("+"))
}

/// One key combination to register with Windows.
pub struct Bind {
    pub mods: u32,
    pub vk: u32,
    pub action: &'static str,
    /// The keybind as written in the settings, or None for one of its extra combinations.
    pub key: Option<String>,
}

/// Everything to register. Windows only reports an exact combination, so F8 with Shift held (sprinting, say) is
/// not F8: each keybind is also registered with Ctrl, Alt and Shift added in every way. A combination that is
/// someone's own keybind stays theirs, and where two keybinds could claim one, the more specific gets it.
pub fn bindings(s: &Settings) -> Vec<Bind> {
    let mut all: Vec<Bind> = vec![];
    for action in ACTIONS {
        for key in s.keys.get(action).into_iter().flatten() {
            if let Some((mods, vk)) = parse(key) {
                all.push(Bind { mods, vk, action, key: Some(key.clone()) });
            }
        }
    }
    let mut exact: Vec<_> = all.iter().map(|b| (b.mods, b.vk, b.action)).collect();
    exact.sort_by_key(|b| std::cmp::Reverse(b.0.count_ones()));
    for (base, vk, action) in exact {
        for add in (1..8).filter(|add| add & base == 0) {
            let mods = base | add;
            // Alt+Tab, Alt+Space, Alt+F4 and the Esc combinations belong to Windows
            let system = vk == 0x1B || (add & 1 != 0 && matches!(vk, 0x09 | 0x20 | 0x73));
            if !system && !all.iter().any(|b| (b.mods, b.vk) == (mods, vk)) {
                all.push(Bind { mods, vk, action, key: None });
            }
        }
    }
    all
}

/// The one spelling of a keybind: "Ctrl+f9" and "f9+ctrl" both become "ctrl+F9".
pub fn canon(spec: &str) -> Option<String> {
    let (m, v) = parse(spec)?;
    name_of(m, v)
}

#[derive(Serialize, Deserialize, Clone, PartialEq, Debug)]
pub struct Settings {
    pub clip_seconds: u32,
    #[serde(default = "sixty")]
    pub fps: u32,
    #[serde(default = "native")]
    pub resolution: String,
    /// Which microphone the "me" track records: a Windows device id, or empty for the Windows default.
    #[serde(default)]
    pub mic_device: String,
    pub keys: BTreeMap<String, Vec<String>>,
}

fn sixty() -> u32 {
    60
}
fn native() -> String {
    "native".into()
}

impl Default for Settings {
    fn default() -> Self {
        let k = |a: &str, key: &str| (a.to_string(), vec![key.to_string()]);
        Settings { clip_seconds: 30, fps: 60, resolution: native(), mic_device: String::new(), keys: BTreeMap::from([k("clip", "F9"), k("screenshot", "F10"), k("record", "F11"), k("bookmark", "ctrl+F9")]) }
    }
}

impl Settings {
    /// The picture settings the recorder is running with; it restarts when these change.
    pub fn video(&self) -> (u32, String) {
        (self.fps, self.resolution.clone())
    }

    /// Tidy a settings value in place (spelling, duplicates) or say what is wrong with it.
    pub fn check(&mut self) -> Result<(), String> {
        if !(5..=240).contains(&self.clip_seconds) {
            return Err("clip length must be between 5 and 240 seconds".into());
        }
        if !FPS.contains(&self.fps) {
            return Err(format!("frame rate must be one of {FPS:?}"));
        }
        if !SIZES.iter().any(|(n, _)| *n == self.resolution) {
            return Err(format!("resolution '{}' is not one of the menu's choices", self.resolution));
        }
        self.keys.retain(|a, _| ACTIONS.contains(&a.as_str()));
        let mut seen: Vec<(String, &str)> = vec![];
        for action in ACTIONS {
            let missing = !self.keys.contains_key(action);
            let list = self.keys.entry(action.to_string()).or_default();
            if missing {
                // an app.toml from before this action existed: give it its default, unless that key is already taken
                let free = |d: &&String| canon(d).is_some_and(|c| !seen.iter().any(|(s, _)| *s == c));
                list.extend(Settings::default().keys.get(action).into_iter().flatten().filter(free).cloned());
            }
            let mut clean: Vec<String> = vec![];
            for k in list.iter() {
                let c = canon(k).ok_or_else(|| format!("can't read the key '{k}'"))?;
                if clean.contains(&c) {
                    continue;
                }
                if let Some((_, other)) = seen.iter().find(|(s, _)| *s == c) {
                    return Err(format!("{c} is used by both {other} and {action}"));
                }
                seen.push((c.clone(), action));
                clean.push(c);
            }
            *list = clean;
        }
        Ok(())
    }
}

fn path() -> std::path::PathBuf {
    home().join("app.toml")
}

/// app.toml, or the defaults if there is none yet. An error means it is there but can't be used (a typo, say).
pub fn read() -> Result<Settings, String> {
    if !path().exists() {
        return Ok(Settings::default());
    }
    let text = fs::read_to_string(path()).map_err(|e| e.to_string())?;
    let mut s: Settings = toml::from_str(text.trim_start_matches('\u{feff}')).map_err(|e| e.to_string())?;
    s.check()?;
    Ok(s)
}

pub fn load() -> Settings {
    read().unwrap_or_default()
}

pub fn save(s: &Settings) -> Result<(), String> {
    fs::create_dir_all(home()).map_err(|e| e.to_string())?;
    // written aside and swapped in, because the recorder reads this file every second and must never see half of it
    let tmp = path().with_extension("toml.new");
    fs::write(&tmp, toml::to_string(s).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    fs::rename(&tmp, path()).map_err(|e| e.to_string())
}

pub fn mtime() -> Option<std::time::SystemTime> {
    fs::metadata(path()).ok()?.modified().ok()
}

/// Which keybinds Windows accepted the last time they were registered, for the menu to show.
pub fn status_file(_cfg: &Config) -> std::path::PathBuf {
    home().join("keys.status.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spellings_are_normalised() {
        assert_eq!(canon("Ctrl+f9").as_deref(), Some("ctrl+F9"));
        assert_eq!(canon("f9+shift+CTRL").as_deref(), Some("ctrl+shift+F9"));
        assert_eq!(canon("alt+s").as_deref(), Some("alt+S"));
        assert_eq!(canon("PageUp").as_deref(), Some("pageup"));
        assert_eq!(canon("numpad3").as_deref(), Some("numpad3"));
        assert_eq!(parse("alt+f10"), Some((1, 0x79)));
        assert!(canon("ctrl").is_none() && canon("a+b").is_none() && canon("f99").is_none() && canon("banana").is_none());
    }

    #[test]
    fn every_name_round_trips() {
        for vk in (0x08..=0xDEu32).filter_map(|v| vk_key(v).map(|n| (v, n))).map(|(v, _)| v) {
            let n = vk_key(vk).unwrap();
            assert_eq!(key_vk(&n), Some(vk), "{n}");
        }
    }

    #[test]
    fn a_keybind_works_with_other_modifiers_held() {
        let mut s = Settings::default(); // clip F9, bookmark ctrl+F9
        s.keys.insert("screenshot".into(), vec!["F4".into()]);
        let b = bindings(&s);
        let who = |spec: &str| {
            let k = parse(spec).unwrap();
            let hits: Vec<_> = b.iter().filter(|b| (b.mods, b.vk) == k).map(|b| b.action).collect();
            assert!(hits.len() < 2, "{spec} is registered twice");
            hits.first().copied()
        };
        for held in ["F9", "shift+F9", "alt+F9", "alt+shift+F9"] {
            assert_eq!(who(held), Some("clip"), "{held}");
        }
        for held in ["ctrl+F9", "ctrl+shift+F9", "ctrl+alt+F9", "ctrl+alt+shift+F9"] {
            assert_eq!(who(held), Some("bookmark"), "{held}");
        }
        assert_eq!((who("shift+F4"), who("alt+F4"), who("win+F9")), (Some("screenshot"), None, None));
        assert_eq!(b.iter().filter(|b| b.key.is_some()).count(), 4);
    }

    #[test]
    fn settings_reject_conflicts_and_tidy_duplicates() {
        let mut s = Settings::default();
        s.keys.get_mut("clip").unwrap().extend(["f9".into(), "Ctrl+F8".into()]);
        s.check().unwrap();
        assert_eq!(s.keys["clip"], ["F9", "ctrl+F8"]);
        s.keys.get_mut("record").unwrap().push("ctrl+f8".into());
        assert_eq!(s.check().unwrap_err(), "ctrl+F8 is used by both clip and record");
        let mut s = Settings { clip_seconds: 2, ..Default::default() };
        assert!(s.check().is_err());
        let mut s = Settings { fps: 59, ..Default::default() };
        assert!(s.check().is_err());
        s.fps = 120;
        s.resolution = "1080p".into();
        s.check().unwrap();
        s.resolution = "9000p".into();
        assert!(s.check().is_err());
        // an app.toml written before these settings existed still loads, with the defaults
        let old: Settings = toml::from_str("clip_seconds = 45\n[keys]\nclip = [\"F9\"]\n").unwrap();
        assert_eq!((old.fps, old.resolution.as_str(), old.mic_device.as_str()), (60, "native", ""));
        // an old file that has no bookmark entry gets the default key, or none if that key is already used
        let mut old = old;
        old.check().unwrap();
        assert_eq!(old.keys["bookmark"], ["ctrl+F9"]);
        let mut busy: Settings = toml::from_str("clip_seconds = 45\n[keys]\nclip = [\"ctrl+F9\"]\n").unwrap();
        busy.check().unwrap();
        assert!(busy.keys["bookmark"].is_empty());
        let toml = toml::to_string(&Settings::default()).unwrap();
        assert_eq!(toml::from_str::<Settings>(&toml).unwrap(), Settings::default());
    }
}
