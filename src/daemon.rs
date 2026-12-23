//! The background process: records, cleans the buffer, listens for the hotkey and the triggers.
//! It talks to nobody. `save` and friends read the buffer folder directly, so there is no IPC to break.
use crate::{
    app, audio,
    config::{self, Config},
    keys, rec, sys,
    trig::{self, Hit},
    viewer,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::windows::process::CommandExt,
    process::{Command, Stdio},
    sync::mpsc::{self, Receiver, RecvTimeoutError},
    thread::{self, sleep},
    time::{Duration, Instant, SystemTime},
};

pub fn log(cfg: &Config, msg: &str) {
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(cfg.log_file()) {
        let _ = writeln!(f, "{} {}", sys::iso(), msg);
    }
}

pub fn is_running(cfg: &Config) -> bool {
    running(cfg).is_some()
}

fn running(cfg: &Config) -> Option<u32> {
    fs::read_to_string(cfg.pid_file()).ok()?.trim().parse().ok().filter(|&p| sys::pid_alive(p))
}

fn save_and_log(cfg: &Config, secs: u32, reason: &str, window: Option<String>) {
    match rec::save(cfg, secs, reason, window, &rec::Pick::from(cfg)) {
        Ok(m) => log(cfg, &format!("saved {} ({reason}, {}s)", m["id"], m["duration"])),
        Err(e) => log(cfg, &format!("save failed ({reason}): {e}")),
    }
}

fn recorder(cfg: Config) {
    loop {
        // frame rate and resolution come from the Settings window; a change restarts ffmpeg (below)
        let video = keys::load().video();
        let mut cfg = cfg.clone();
        (cfg.fps, cfg.resolution) = video.clone();
        let err = fs::OpenOptions::new().create(true).append(true).open(cfg.log_file()).map(Stdio::from).unwrap_or(Stdio::null());
        let stdin = if cfg.audio != "off" { Stdio::piped() } else { Stdio::null() };
        match rec::record_cmd(&cfg).stdin(stdin).stdout(Stdio::null()).stderr(err).spawn() {
            Ok(mut ch) => {
                if let Some(pipe) = ch.stdin.take() {
                    let c = cfg.clone();
                    thread::spawn(move || audio::feed(pipe, c));
                }
                let mut n = 0u32;
                let mut why = "recorder exited, restarting (see lines above for why)";
                while matches!(ch.try_wait(), Ok(None)) {
                    let before = Instant::now();
                    sleep(Duration::from_secs(1));
                    if before.elapsed() > Duration::from_secs(30) {
                        // the PC was asleep: audio::feed would pour in all those hours as silence
                        let _ = ch.kill();
                        let _ = ch.wait();
                        why = "the PC was asleep, restarting the recorder";
                        break;
                    }
                    n += 1;
                    if n.is_multiple_of(10) {
                        rec::clean_buffer(&cfg);
                    }
                    // not during a full recording: its segments would end up in different sizes
                    if keys::read().is_ok_and(|s| s.video() != video) && rec::record_since().is_none() {
                        let _ = ch.kill();
                        let _ = ch.wait();
                        rec::clear_buffer(&cfg); // clips are joined without re-encoding, so old and new sizes can't mix
                        why = "picture settings changed, restarting the recorder";
                        break;
                    }
                }
                log(&cfg, why);
            }
            Err(e) => log(&cfg, &format!("can't start ffmpeg: {e}")),
        }
        sleep(Duration::from_secs(3));
    }
}

/// Turns a stream of banner sightings into clips. Sightings that arrive while one is pending
/// stretch it, so a double kill is one clip. The hit already happened, so "pre" seconds come
/// from the buffer and "post" seconds are waited for.
fn coordinator(cfg: Config, rx: Receiver<Hit>) {
    let secs = Duration::from_secs;
    let mut pending: Option<(Instant, Instant, Hit)> = None; // first sighting, save-at, settings
    let mut last_save: Option<Instant> = None;
    loop {
        match rx.recv_timeout(Duration::from_millis(200)) {
            Ok(h) => {
                let now = Instant::now();
                let cooling = last_save.is_some_and(|t| now.duration_since(t) < secs(h.cooldown as u64));
                if pending.is_some() || !cooling {
                    let due = now + secs(h.post as u64);
                    pending = Some(match pending.take() {
                        None => (now, due, h),
                        Some((first, d, p)) => (first, d.max(due).min(first + secs(60)), Hit { pre: p.pre.max(h.pre), ..p }),
                    });
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return,
        }
        if pending.as_ref().is_some_and(|p| Instant::now() >= p.1) {
            let (first, _, h) = pending.take().unwrap();
            let len = h.pre + first.elapsed().as_secs() as u32 + 1;
            save_and_log(&cfg, len, &format!("trigger:{}", h.name), sys::fg_title());
            last_save = Some(Instant::now());
        }
    }
}

/// `tray` = show the tray icon and menu (the app does, `kiru-cli run` doesn't).
pub fn run(cfg: Config, tray: bool, window: bool) -> Result<(), String> {
    if let Some(p) = running(&cfg) {
        return Err(format!("already running (pid {p})"));
    }
    config::adopt_old_home();
    if !sys::first_instance(&config::home()) {
        return Err("already running".into());
    }
    for d in [cfg.buffer(), cfg.clips(), cfg.val()] {
        fs::create_dir_all(&d).map_err(|e| format!("{}: {e}", d.display()))?;
    }
    rec::move_old_clips(&config::home().join("clips"), &cfg.clips(), &cfg.val());
    match rec::recover(&cfg) {
        Ok(None) => {}
        Ok(Some(m)) => log(&cfg, &format!("saved the full recording that was running when Kiru last closed: {}", m["id"])),
        Err(e) => log(&cfg, &format!("the full recording that was running when Kiru last closed could not be joined: {e}")),
    }
    rec::clear_buffer(&cfg); // leftovers from a crash would read as recent footage
    if fs::metadata(cfg.log_file()).is_ok_and(|m| m.len() > 1_000_000) {
        let _ = fs::remove_file(cfg.log_file());
    }
    sys::kill_children_on_exit();
    fs::write(cfg.pid_file(), std::process::id().to_string()).map_err(|e| e.to_string())?;
    log(&cfg, &format!("started, pid {}", std::process::id()));

    let c = cfg.clone();
    thread::spawn(move || recorder(c));

    let (tx, rx) = mpsc::channel();
    for (name, t) in trig::load_all(&cfg).into_iter().filter(|(_, t)| t.enabled) {
        log(&cfg, &format!("watching for trigger '{name}'"));
        let (c, tx) = (cfg.clone(), tx.clone());
        thread::spawn(move || trig::watch(c, name, t, tx));
    }
    drop(tx);
    let c = cfg.clone();
    thread::spawn(move || coordinator(c, rx));

    if window {
        viewer::open(cfg.clone());
    }
    let r = app::run_loop(&cfg, tray);
    let _ = fs::remove_file(cfg.pid_file());
    log(&cfg, "stopped");
    r
}

pub fn status(cfg: &Config) -> Value {
    let pid = running(cfg);
    let segs = rec::segments(&cfg.buffer());
    let age = segs.last().and_then(|s| SystemTime::now().duration_since(s.1).ok()).map(|d| d.as_secs_f64());
    let span = match (segs.first(), segs.last()) {
        (Some(a), Some(b)) => b.1.duration_since(a.1).map(|d| d.as_secs_f64()).unwrap_or(0.0) + 2.0,
        _ => 0.0,
    };
    json!({
        "running": pid.is_some(),
        "pid": pid,
        "recording": pid.is_some() && age.is_some_and(|a| a < 6.0),
        "buffered_seconds": span.round(),
        "buffer_seconds_max": cfg.buffer_seconds,
        "last_write_secs_ago": age.map(|a| (a * 10.0).round() / 10.0),
        "keys": keys::load().keys,
        "clip_seconds": keys::load().clip_seconds,
        "full_recording": rec::record_since().is_some(),
        "full_recording_secs": rec::record_since().and_then(|t| t.elapsed().ok()).map_or(0, |d| d.as_secs()),
        "clips": rec::list(cfg, usize::MAX).len(),
        "triggers": trig::load_all(cfg).iter().map(|(n, t)| json!({ "name": n, "enabled": t.enabled })).collect::<Vec<_>>(),
        "home": config::home().to_string_lossy(),
        "log": cfg.log_file().to_string_lossy(),
    })
}

pub fn start(cfg: &Config) -> Result<Value, String> {
    if running(cfg).is_none() {
        let mut c = Command::new(std::env::current_exe().map_err(|e| e.to_string())?);
        c.arg("run").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        sys::hide_stdio_from_children();
        // detached, no window, and out of the caller's job so it survives the terminal that started it
        if c.creation_flags(0x0100_0000 | 0x0800_0008).spawn().is_err() {
            c.creation_flags(0x0800_0008).spawn().map_err(|e| e.to_string())?;
        }
        // wait for the first finished segment so the answer is "recording", not "starting"
        for _ in 0..20 {
            sleep(Duration::from_millis(500));
            if status(cfg)["recording"] == true {
                break;
            }
        }
    }
    Ok(status(cfg))
}

pub fn stop(cfg: &Config) -> Result<Value, String> {
    let pid = running(cfg);
    if let Some(p) = pid {
        sys::kill(p);
        sleep(Duration::from_millis(500));
    }
    let _ = fs::remove_file(cfg.pid_file());
    Ok(json!({ "stopped": pid }))
}
