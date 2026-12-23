//! Kiru, the double-clickable app: records in the background, lives in the tray, and opens its window.
//! Closing the window leaves it recording in the tray. No console window. (`kiru-cli.exe` is the command line version.)
#![windows_subsystem = "windows"]

use kiru::{config::Config, daemon, edit, rec, sys, ui, viewer};

fn main() {
    let cfg = match Config::load() {
        Ok(c) => c,
        Err(e) => return sys::alert(&format!("Kiru can't read its settings:\n{e}")),
    };
    // `Kiru.exe clips` and `Kiru.exe edit` are for the Island and shortcuts: open that window and leave
    let arg = std::env::args().nth(1);
    match arg.as_deref() {
        Some("clips") => return viewer::serve(&cfg),
        Some("edit") => return edit::run(&cfg),
        _ => {}
    }
    let quiet = arg.as_deref() == Some("tray"); // `Kiru.exe tray` records without opening the window
    // Already running (the tray app, or `kiru-cli start`): open the app on its clips, or else the settings window.
    if daemon::is_running(&cfg) {
        if !quiet && !ui::in_app(&cfg, "clips") {
            ui::serve(&cfg);
        }
        return;
    }
    if let Err(e) = rec::encoder_works(&cfg) {
        return sys::alert(&format!("Kiru can't start: {e}\nIt needs ffmpeg.exe next to it (setup.cmd fetches it) and an NVIDIA graphics card (AMD and Intel need the encoder line in config.toml changed)."));
    }
    if let Err(e) = daemon::run(cfg, true, !quiet) {
        sys::alert(&format!("Kiru stopped:\n{e}"));
    }
}
