//! The part that listens: a hidden window that owns the global keybinds, plus (for the app) a tray icon.
//! Keybinds are re-read from app.toml once a second, so saving in the menu takes effect at once.
use crate::{config::Config, daemon, edit, keys, rec, sys, ui, viewer};
use serde_json::json;
use std::{collections::BTreeMap, ffi::c_void, fs, mem, process::Command, ptr, sync::Mutex, thread, time::SystemTime};
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM},
    System::LibraryLoader::GetModuleHandleW,
    UI::{
        Input::KeyboardAndMouse::{RegisterHotKey, UnregisterHotKey, MOD_NOREPEAT},
        Shell::{Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW},
        WindowsAndMessaging::*,
    },
};

const TRAY_MSG: u32 = WM_APP + 1;
const M_SETTINGS: usize = 1;
const M_FOLDER: usize = 2;
const M_QUIT: usize = 3;
const M_VIEW: usize = 4;
const M_EDIT: usize = 5;
const M_CLIP_TIME: usize = 6;

struct Ctx {
    cfg: Config,
    tray: bool,
    bound: Vec<(i32, String)>, // hotkey id -> action
    seen: Option<SystemTime>,  // app.toml as last loaded
    refused: bool,             // Windows refused a keybind (another program had it); retried every 10 s
    ticks: u32,
}

static CTX: Mutex<Option<Ctx>> = Mutex::new(None);

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}

/// Register every keybind in app.toml and write down which ones Windows accepted.
fn rebind(hwnd: HWND, ctx: &mut Ctx) {
    ctx.seen = keys::mtime(); // before reading: a save that lands during the read is picked up next second
    let settings = match keys::read() {
        Ok(s) => s,
        Err(e) => {
            daemon::log(&ctx.cfg, &format!("app.toml can't be used, so its changes are ignored: {e}"));
            if !ctx.bound.is_empty() {
                return; // keep the keys that work
            }
            keys::Settings::default()
        }
    };
    for (id, _) in ctx.bound.drain(..) {
        unsafe { UnregisterHotKey(hwnd, id) };
    }
    let mut accepted: BTreeMap<String, bool> = BTreeMap::new();
    for (id, b) in (1..).zip(keys::bindings(&settings)) {
        let ok = unsafe { RegisterHotKey(hwnd, id, b.mods | MOD_NOREPEAT, b.vk) } != 0;
        if ok {
            ctx.bound.push((id, b.action.to_string()));
        }
        // an extra combination another program owns is no problem; the keybind itself is
        if let Some(key) = b.key {
            if !ok && !ctx.refused {
                daemon::log(&ctx.cfg, &format!("keybind {key} for {} is taken by another program", b.action));
            }
            accepted.insert(key, ok);
        }
    }
    let _ = fs::write(keys::status_file(&ctx.cfg), json!(accepted).to_string());
    ctx.refused = accepted.values().any(|ok| !ok);
}

fn do_action(cfg: Config, action: String, window: Option<String>) {
    let log = |what: &str, r: Result<serde_json::Value, String>| match r {
        Ok(v) => daemon::log(&cfg, &format!("{what}: {}", v["id"].as_str().or(v["file"].as_str()).unwrap_or("ok"))),
        Err(e) => daemon::log(&cfg, &format!("{what} failed: {e}")),
    };
    match action.as_str() {
        "clip" => log("clip", rec::save(&cfg, keys::load().clip_seconds, "hotkey", window, &rec::Pick::from(&cfg))),
        "screenshot" => log("screenshot", rec::screenshot(&cfg)),
        "record" => log("record", rec::record_toggle(&cfg, window)),
        "bookmark" => log("bookmark", rec::bookmark(&cfg)),
        _ => {}
    }
}

fn add_tray(hwnd: HWND) {
    unsafe {
        let hinst = GetModuleHandleW(ptr::null());
        let mut icon = LoadIconW(hinst, ptr::without_provenance(1)); // the icon built into the exe
        if icon.is_null() {
            icon = LoadIconW(ptr::null_mut(), IDI_APPLICATION);
        }
        let mut nid: NOTIFYICONDATAW = mem::zeroed();
        nid.cbSize = mem::size_of::<NOTIFYICONDATAW>() as u32;
        nid.hWnd = hwnd;
        nid.uID = 1;
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP;
        nid.uCallbackMessage = TRAY_MSG;
        nid.hIcon = icon;
        for (i, c) in "Kiru".encode_utf16().enumerate() {
            nid.szTip[i] = c;
        }
        Shell_NotifyIconW(NIM_ADD, &nid);
    }
}

fn remove_tray(hwnd: HWND) {
    unsafe {
        let mut nid: NOTIFYICONDATAW = mem::zeroed();
        nid.cbSize = mem::size_of::<NOTIFYICONDATAW>() as u32;
        nid.hWnd = hwnd;
        nid.uID = 1;
        Shell_NotifyIconW(NIM_DELETE, &nid);
    }
}

fn show_menu(hwnd: HWND, clip_time: bool) {
    unsafe {
        let menu = CreatePopupMenu();
        let items = [(M_VIEW, "View clips"), (M_CLIP_TIME, "Clip Time"), (M_EDIT, "Edit clips"), (M_SETTINGS, "Settings"), (M_FOLDER, "Open clips folder"), (M_QUIT, "Quit Kiru")];
        for (id, text) in items.into_iter().filter(|(id, _)| clip_time || *id != M_CLIP_TIME) {
            AppendMenuW(menu, MF_STRING, id, wide(text).as_ptr());
        }
        let mut p: POINT = mem::zeroed();
        GetCursorPos(&mut p);
        SetForegroundWindow(hwnd); // otherwise the menu won't close when you click elsewhere
        TrackPopupMenu(menu, TPM_RIGHTBUTTON, p.x, p.y, 0, hwnd, ptr::null());
        PostMessageW(hwnd, WM_NULL, 0, 0);
        DestroyMenu(menu);
    }
}

/// Rule: drop the CTX guard before any Windows call that can send a message, because this function would then run
/// again on the same thread and wait for its own lock forever. Reading a window title is one: it may be our own.
unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    let mut guard = CTX.lock().unwrap();
    let Some(ctx) = guard.as_mut() else { return DefWindowProcW(hwnd, msg, w, l) };
    match msg {
        WM_HOTKEY => {
            if sys::capturing() {
                return 0;
            }
            if let Some((_, action)) = ctx.bound.iter().find(|(id, _)| *id == w as i32) {
                let (cfg, action) = (ctx.cfg.clone(), action.clone());
                drop(guard);
                let window = sys::fg_title(); // now, not in the thread: focus may move
                thread::spawn(move || do_action(cfg, action, window));
            }
            0
        }
        WM_TIMER => {
            ctx.ticks += 1;
            if keys::mtime() != ctx.seen || (ctx.refused && ctx.ticks.is_multiple_of(10)) {
                rebind(hwnd, ctx);
            }
            0
        }
        TRAY_MSG => {
            let (event, cfg) = ((l as u32) & 0xFFFF, ctx.cfg.clone());
            drop(guard); // the menu runs its own message loop, which would need the lock again
            match event {
                WM_RBUTTONUP => show_menu(hwnd, !cfg.clip_time.is_empty()),
                WM_LBUTTONDBLCLK => viewer::open(cfg),
                _ => {}
            }
            0
        }
        WM_CLOSE => {
            drop(guard); // DestroyWindow sends WM_DESTROY straight back into this function
            DestroyWindow(hwnd);
            0
        }
        WM_COMMAND => {
            let cfg = ctx.cfg.clone();
            drop(guard);
            match w & 0xFFFF {
                M_SETTINGS => ui::open(cfg),
                M_VIEW => viewer::open(cfg),
                M_EDIT => edit::open(cfg),
                M_CLIP_TIME => edit::clip_time(&cfg),
                M_FOLDER => {
                    let _ = Command::new("explorer").arg(cfg.clips()).spawn();
                }
                M_QUIT => {
                    ui::in_app(&cfg, "quit");
                    PostMessageW(hwnd, WM_CLOSE, 0, 0);
                }
                _ => {}
            }
            0
        }
        WM_DESTROY => {
            let tray = ctx.tray;
            drop(guard);
            if tray {
                remove_tray(hwnd);
            }
            PostQuitMessage(0);
            0
        }
        _ => {
            let tray = ctx.tray;
            drop(guard);
            // explorer restarted: its tray is empty again
            if tray && msg == RegisterWindowMessageW(wide("TaskbarCreated").as_ptr()) {
                add_tray(hwnd);
            }
            DefWindowProcW(hwnd, msg, w, l)
        }
    }
}

/// Runs until Quit (or the process is killed). Call on the main thread.
pub fn run_loop(cfg: &Config, tray: bool) -> Result<(), String> {
    unsafe {
        let hinst = GetModuleHandleW(ptr::null());
        let class = wide("KiruHiddenWindow");
        let mut wc: WNDCLASSW = mem::zeroed();
        wc.lpfnWndProc = Some(wndproc);
        wc.hInstance = hinst;
        wc.lpszClassName = class.as_ptr();
        if RegisterClassW(&wc) == 0 {
            return Err("can't register the window class".into());
        }
        let hwnd = CreateWindowExW(0, class.as_ptr(), wide("Kiru").as_ptr(), 0, 0, 0, 0, 0, ptr::null_mut(), ptr::null_mut(), hinst, ptr::null::<c_void>());
        if hwnd.is_null() {
            return Err("can't create the window".into());
        }
        {
            let mut ctx = Ctx { cfg: cfg.clone(), tray, bound: vec![], seen: None, refused: false, ticks: 0 };
            rebind(hwnd, &mut ctx);
            *CTX.lock().unwrap() = Some(ctx);
        }
        if tray {
            add_tray(hwnd);
        }
        SetTimer(hwnd, 1, 1000, None);
        let mut msg: MSG = mem::zeroed();
        while GetMessageW(&mut msg, ptr::null_mut(), 0, 0) > 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    Ok(())
}
