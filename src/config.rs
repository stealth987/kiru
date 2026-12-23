use serde::Deserialize;
use std::{fs, path::{Path, PathBuf}};

/// Written to config.toml on first run. User values are laid over these,
/// so deleting a line brings its default back.
const DEFAULT: &str = r#"# Kiru config. Delete a line to get its default back.
ffmpeg = "ffmpeg"            # full path to ffmpeg.exe if it is not on PATH
ffprobe = "ffprobe"
monitor = 0                  # which screen to record (0 = primary)
bitrate = "24M"             # at 1440p and 60 fps; lower resolutions and frame rates scale it down (12M looked blocky)
encoder = "h264_nvenc"       # h264_amf (AMD) or h264_qsv (Intel): also set encoder_args
encoder_args = ["-preset", "p4", "-tune", "ll", "-rc", "cbr"]
audio = "on"                 # "on" or "off". On records three tracks: game, friends (chat_app) and me (your mic)
mic = true                   # false = never open your microphone (the "me" track stays silent)
chat_app = "Discord.exe"     # whose voices go on the "friends" track. Empty = no split, everything is "game"
clip_audio = ["game", "friends", "me"]   # what is mixed into a clip's main track; save and remix can override
clip_stems = true            # also keep game, friends and me as their own tracks inside the clip
mic_denoise = true           # take keyboard clicks and background noise off your voice in the main track (the separate "me" track stays as recorded)
sync_ms = 160                # raise this if sound lands after the picture, lower if before
buffer_seconds = 240        # how far back you can clip (max 4 min is the plan)
buffer_dir = ""              # empty = <home>\buffer. Point at a RAM disk to spare the SSD
beep = true                  # sound when a clip, screenshot or recording is saved: sound.wav in this folder if there is one, else a beep
filmcraft_dir = "C:\\Program Files\\FilmCraft"   # where FilmCraft is installed, for the Edit Clips button
clip_time = ""               # the Clip Time button runs this (Clip Time.cmd). Empty = no button
app = []                     # a program (then its arguments) to open for clips and settings. Empty = kiru_app.py if setup.cmd installed it, else the built-in windows
ai = ""                      # starts the optional local AI. Empty = ai\\start-ai.cmd beside Kiru.exe, if setup-ai.cmd installed it
"#;

#[derive(Deserialize, Clone)]
pub struct Config {
    pub ffmpeg: String,
    pub ffprobe: String,
    pub monitor: u32,
    #[serde(default)]
    pub fps: u32, // set from the Settings window (app.toml) when the recorder starts
    #[serde(default)]
    pub resolution: String,
    pub bitrate: String,
    pub encoder: String,
    pub encoder_args: Vec<String>,
    pub audio: String,
    pub mic: bool,
    pub chat_app: String,
    pub clip_audio: Vec<String>,
    pub clip_stems: bool,
    pub mic_denoise: bool,
    pub sync_ms: u32,
    pub buffer_seconds: u32,
    pub buffer_dir: String,
    pub beep: bool,
    #[serde(default)]
    pub filmcraft_dir: String,
    #[serde(default)]
    pub clip_time: String,
    #[serde(default)]
    pub app: Vec<String>,
}

/// Everything Kiru owns lives here. KIRU_HOME overrides, mostly for tests.
pub fn home() -> PathBuf {
    match std::env::var_os("KIRU_HOME") {
        Some(h) => PathBuf::from(h),
        None => pick_home(&PathBuf::from(std::env::var_os("USERPROFILE").unwrap_or_default())),
    }
}

/// Kiru was called Clipper until December 2026. That folder stays in use until `adopt_old_home` has renamed it.
fn pick_home(user: &Path) -> PathBuf {
    let (new, old) = (user.join("Kiru"), user.join("Clipper"));
    if !new.exists() && old.join("config.toml").exists() { old } else { new }
}

/// Give the old Clipper folder its new name. Only the recorder does this, as it starts, when no other one is using
/// the folder. If Windows refuses (a file in it is open), the old folder keeps working and the next start tries again.
pub fn adopt_old_home() {
    let old = home();
    if std::env::var_os("KIRU_HOME").is_none() && old.ends_with("Clipper") {
        let new = old.with_file_name("Kiru");
        if fs::rename(&old, &new).is_ok() {
            let _ = fs::rename(new.join("clipper.log"), new.join("kiru.log"));
            let _ = fs::remove_file(new.join("clipper.pid"));
        }
    }
}

impl Config {
    pub fn load() -> Result<Config, String> {
        let mut table: toml::Table = DEFAULT.parse().expect("built-in config is valid");
        let path = home().join("config.toml");
        if path.exists() {
            let text = fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
            // Windows PowerShell and some editors start UTF-8 files with a BOM, which TOML rejects
            let user: toml::Table = text.trim_start_matches('\u{feff}').parse().map_err(|e| format!("{}: {e}", path.display()))?;
            table.extend(user);
        } else {
            let _ = fs::create_dir_all(home());
            let _ = fs::write(&path, DEFAULT);
        }
        let mut cfg: Config = table.try_into().map_err(|e| format!("{}: {e}", path.display()))?;
        // a ffmpeg.exe sitting next to Kiru.exe wins over one on PATH, so the app can be shared as one folder
        let beside = |name: &str| std::env::current_exe().ok().and_then(|e| Some(e.parent()?.join(name))).filter(|p| p.exists());
        if cfg.ffmpeg == "ffmpeg" {
            cfg.ffmpeg = beside("ffmpeg.exe").map_or(cfg.ffmpeg, |p| p.to_string_lossy().into());
        }
        if cfg.ffprobe == "ffprobe" {
            cfg.ffprobe = beside("ffprobe.exe").map_or(cfg.ffprobe, |p| p.to_string_lossy().into());
        }
        // setup.cmd puts Python and the app beside Kiru.exe; without them the built-in windows open
        if cfg.app.is_empty() {
            if let (Some(python), Some(app)) = (beside(".venv\\Scripts\\pythonw.exe"), beside("kiru_app.py")) {
                cfg.app = vec![python.to_string_lossy().into(), app.to_string_lossy().into()];
            }
        }
        if cfg.buffer_seconds == 0 {
            return Err("buffer_seconds must be above 0".into());
        }
        Ok(cfg)
    }

    #[cfg(test)]
    pub fn load_default() -> Config {
        DEFAULT.parse::<toml::Table>().unwrap().try_into().unwrap()
    }

    pub fn buffer(&self) -> PathBuf {
        if self.buffer_dir.is_empty() { home().join("buffer") } else { PathBuf::from(&self.buffer_dir) }
    }
    /// What the recorder saved, never changed.
    pub fn clips(&self) -> PathBuf { home().join("raw") }
    /// Everything made from those clips: cuts, trims, remixes, the frames an AI looked at, Clip Time's notes.
    pub fn val(&self) -> PathBuf { home().join("Val") }
    pub fn triggers(&self) -> PathBuf { home().join("triggers") }
    pub fn log_file(&self) -> PathBuf { home().join("kiru.log") }
    pub fn pid_file(&self) -> PathBuf { home().join(if home().ends_with("Clipper") { "clipper.pid" } else { "kiru.pid" }) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn old_folder_is_used_until_there_is_a_new_one() {
        let user = std::env::temp_dir().join(format!("kiru-home-{}", std::process::id()));
        assert!(pick_home(&user).ends_with("Kiru"));
        fs::create_dir_all(user.join("Clipper")).unwrap();
        assert!(pick_home(&user).ends_with("Kiru")); // some other program's folder
        fs::write(user.join("Clipper/config.toml"), "").unwrap();
        assert!(pick_home(&user).ends_with("Clipper"));
        fs::create_dir_all(user.join("Kiru")).unwrap();
        assert!(pick_home(&user).ends_with("Kiru"));
        fs::remove_dir_all(user).unwrap();
    }

    #[test]
    fn built_in_default_deserializes() {
        let t: toml::Table = DEFAULT.parse().unwrap();
        let c: Config = t.try_into().unwrap();
        assert_eq!(c.encoder, "h264_nvenc");
        assert_eq!(c.audio, "on");
        assert_eq!(c.clip_audio, ["game", "friends", "me"]);
    }
}
