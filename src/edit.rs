//! "Edit Clips": put the clips in a new FilmCraft project and open it in the FilmCraft app.
use crate::{config::{home, Config}, sys};
use std::{fs, os::windows::process::CommandExt, path::PathBuf, process::Command, thread};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const NEWEST: usize = 300; // the command line has a length limit, and hundreds of clips make a slow project

/// Runs on its own thread: the import takes a few seconds, and the tray must keep answering hotkeys.
pub fn open(cfg: Config) {
    thread::spawn(move || run(&cfg));
}

/// "Clip Time": the local AI cuts the clips it hasn't seen yet into one session video, in a window of its own
/// that shows its progress. Only PCs with the AI set up show the button (clip_time in config.toml).
pub fn clip_time(cfg: &Config) {
    // through `start`: spawned straight from this window-less app, the script would get our empty
    // input and output, so its window would show nothing and its closing `pause` would not wait
    let run = sys::spawn_free(Command::new("cmd").raw_arg(format!("/c start \"Clip Time\" \"{}\"", cfg.clip_time)).current_dir(home()), CREATE_NO_WINDOW);
    if let Err(e) = run {
        sys::alert(&format!("Clip Time can't start {}:\n{e}\nCheck clip_time in config.toml.", cfg.clip_time));
    }
}

/// The same, on the calling thread (for `Kiru.exe edit`, which has nothing else to do).
pub fn run(cfg: &Config) {
    if let Err(e) = build_and_open(cfg) {
        sys::alert(&format!("Edit clips: {e}"));
    }
}

fn build_and_open(cfg: &Config) -> Result<(), String> {
    let dir = PathBuf::from(&cfg.filmcraft_dir);
    let (app, cli) = (dir.join("filmcraft.exe"), dir.join("filmcraft-cli.exe"));
    if !app.exists() || !cli.exists() {
        return Err(format!("FilmCraft is not installed in {}.\nSet filmcraft_dir in config.toml to its folder.", dir.display()));
    }
    // FilmCraft keeps its project in memory and does not refuse a second window; two windows on one
    // project could overwrite each other's saved edits, so a new project per click and only one app at a time
    if sys::find_root_pid("filmcraft.exe").is_some() {
        return Err("FilmCraft is already open. Close it, then press Edit Clips again.".into());
    }
    let mut clips: Vec<PathBuf> = fs::read_dir(cfg.clips())
        .map_err(|e| e.to_string())?
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|x| x == "mp4"))
        .collect();
    clips.sort(); // the names are timestamps
    if clips.is_empty() {
        return Err("there are no clips yet.".into());
    }
    let clips = &clips[clips.len().saturating_sub(NEWEST)..];
    let projects = home().join("edit");
    fs::create_dir_all(&projects).map_err(|e| e.to_string())?;
    let project = projects.join(format!("Clips-{}.fcproj", sys::stamp()));
    let out = Command::new(&cli)
        .arg("--save-as")
        .arg(&project)
        .arg("import")
        .args(clips)
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() || !project.exists() {
        return Err(format!("FilmCraft could not import the clips:\n{}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    sys::spawn_free(Command::new(&app).arg(&project), 0).map_err(|e| e.to_string())?;
    Ok(())
}
