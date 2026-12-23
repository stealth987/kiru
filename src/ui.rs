//! The settings window: plain Windows controls, no browser. Three actions, a list of keybinds each,
//! Add key (press whatever you want), Remove, the clip length, Save. Save writes app.toml and the
//! running app picks it up within a second.
//! Rule for this file: never hold the ST lock while calling Windows, because many calls send messages
//! straight back into wndproc, which would lock again.
use crate::{config::Config, keys, sys};
use std::{collections::BTreeMap, fs, mem, process::Command, ptr, sync::{atomic::{AtomicBool, Ordering}, Mutex}, thread, time::Duration};
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM},
    Graphics::Gdi::{CreateFontW, DeleteObject},
    System::LibraryLoader::GetModuleHandleW,
    UI::WindowsAndMessaging::*,
};

struct St {
    keys: BTreeMap<String, Vec<String>>,
    adding: bool, // a key is being captured
    cfg: Config,
    mics: Vec<String>, // device ids behind the microphone menu; item 0 is "" = Windows default
}
static ST: Mutex<Option<St>> = Mutex::new(None);
static CAUGHT: Mutex<Option<String>> = Mutex::new(None);
/// One window per process: two would share ST, and closing one would make the other's buttons panic.
static OPEN: AtomicBool = AtomicBool::new(false);

const CAPTURED: u32 = WM_APP + 2;
const LIST: usize = 100; // + action index, likewise ADD and DEL
const ADD: usize = 110;
const DEL: usize = 120;
const SECS: usize = 130;
const SAVE: usize = 140;
const MSG: usize = 150;
const RES: usize = 160; // resolution menu
const FPS: usize = 161; // frame rate menu
const MIC: usize = 162; // microphone menu
const RES_LABELS: [&str; 4] = ["Native (screen size)", "1440p", "1080p", "720p"]; // same order as keys::SIZES
const CLASS: &str = "KiruSettings";
const TITLES: [&str; 4] = ["Clip: saves the last few seconds", "Screenshot: saves a picture of the screen", "Full record: press once to start, again to stop and save", "Bookmark: marks a moment in a full recording"];

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}

fn item(hwnd: HWND, id: usize) -> HWND {
    unsafe { GetDlgItem(hwnd, id as i32) }
}

fn set_text(hwnd: HWND, id: usize, s: &str) {
    unsafe { SetWindowTextW(item(hwnd, id), wide(s).as_ptr()) };
}

fn get_text(hwnd: HWND, id: usize) -> String {
    let mut buf = [0u16; 32];
    let n = unsafe { GetWindowTextW(item(hwnd, id), buf.as_mut_ptr(), 32) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// Fill the three lists from the state, marking keys Windows refused.
fn refill(hwnd: HWND) {
    let (keys, taken) = {
        let g = ST.lock().unwrap();
        let st = g.as_ref().unwrap();
        let status = fs::read_to_string(keys::status_file(&st.cfg)).ok().and_then(|t| serde_json::from_str::<BTreeMap<String, bool>>(&t).ok());
        (st.keys.clone(), status.unwrap_or_default())
    };
    for (i, action) in keys::ACTIONS.iter().enumerate() {
        let list = item(hwnd, LIST + i);
        unsafe { SendMessageW(list, LB_RESETCONTENT, 0, 0) };
        for k in keys.get(*action).into_iter().flatten() {
            let line = if taken.get(k) == Some(&false) { format!("{k}   (taken by another program)") } else { k.clone() };
            unsafe { SendMessageW(list, LB_ADDSTRING, 0, wide(&line).as_ptr() as LPARAM) };
        }
    }
}

fn command(hwnd: HWND, id: usize) {
    match id {
        ADD..=113 => {
            let i = id - ADD;
            let first = !mem::replace(&mut ST.lock().unwrap().as_mut().unwrap().adding, true);
            if first {
                set_text(hwnd, id, "Press a key...");
                let h = hwnd as usize;
                thread::spawn(move || {
                    *CAUGHT.lock().unwrap() = sys::capture_combo(Duration::from_secs(10));
                    unsafe { PostMessageW(h as HWND, CAPTURED, i, 0) };
                });
            }
        }
        DEL..=123 => {
            let i = id - DEL;
            let sel = unsafe { SendMessageW(item(hwnd, LIST + i), LB_GETCURSEL, 0, 0) };
            if sel >= 0 {
                if let Some(l) = ST.lock().unwrap().as_mut().unwrap().keys.get_mut(keys::ACTIONS[i]) {
                    if (sel as usize) < l.len() {
                        l.remove(sel as usize);
                    }
                }
                refill(hwnd);
            }
        }
        SAVE => {
            let secs = get_text(hwnd, SECS).trim().parse().unwrap_or(0);
            let pick = |id: usize| unsafe { SendMessageW(item(hwnd, id), CB_GETCURSEL, 0, 0) }.max(0) as usize;
            let before = keys::load().video();
            let result = {
                let mut g = ST.lock().unwrap();
                let st = g.as_mut().unwrap();
                let mut s = keys::Settings {
                    clip_seconds: secs,
                    fps: keys::FPS[pick(FPS).min(keys::FPS.len() - 1)],
                    resolution: keys::SIZES[pick(RES).min(keys::SIZES.len() - 1)].0.to_string(),
                    mic_device: st.mics.get(pick(MIC)).cloned().unwrap_or_default(),
                    keys: st.keys.clone(),
                };
                let r = s.check().and_then(|_| keys::save(&s)).map(|_| s.video());
                if r.is_ok() {
                    st.keys = s.keys;
                }
                r
            };
            match result {
                Ok(video) => {
                    let note = if video == before {
                        "Saved. The microphone switches within a few seconds."
                    } else if crate::rec::record_since().is_some() {
                        "Saved. The picture changes apply when the full recording stops."
                    } else {
                        "Saved. The recorder restarts for a few seconds."
                    };
                    set_text(hwnd, MSG, note);
                    refill(hwnd);
                    unsafe { SetTimer(hwnd, 1, 1500, None) }; // then show which keys Windows accepted
                }
                Err(e) => set_text(hwnd, MSG, &e),
            }
        }
        _ => {}
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    match msg {
        WM_COMMAND if (w >> 16) & 0xFFFF == 0 => {
            command(hwnd, w & 0xFFFF);
            0
        }
        CAPTURED => {
            let key = CAUGHT.lock().unwrap().take().filter(|k| k != "esc"); // Esc cancels
            if let Some(st) = ST.lock().unwrap().as_mut() {
                st.adding = false;
                let list = st.keys.entry(keys::ACTIONS[w].to_string()).or_default();
                if let Some(k) = key.filter(|k| !list.contains(k)) {
                    list.push(k);
                }
            }
            set_text(hwnd, ADD + w, "Add key");
            refill(hwnd);
            0
        }
        WM_TIMER => {
            KillTimer(hwnd, 1);
            refill(hwnd);
            0
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            0
        }
        _ => DefWindowProcW(hwnd, msg, w, l),
    }
}

/// Open `page` ("clips" or "settings", or "quit" to close its window) in the program config.toml names as `app`. False if there is none or it
/// won't start; the caller then shows its built-in window.
pub fn in_app(cfg: &Config, page: &str) -> bool {
    cfg.app.split_first().is_some_and(|(exe, args)| sys::spawn_free(Command::new(exe).args(args).arg(page), 0).is_ok())
}

/// Open the settings window from another thread (the tray app).
pub fn open(cfg: Config) {
    thread::spawn(move || serve(&cfg));
}

/// Show the settings window and run it until it is closed. If one is already open, bring it forward.
pub fn serve(cfg: &Config) {
    if in_app(cfg, "settings") {
        return;
    }
    unsafe {
        let existing = FindWindowW(wide(CLASS).as_ptr(), ptr::null());
        if !existing.is_null() || OPEN.swap(true, Ordering::SeqCst) {
            if !existing.is_null() {
                ShowWindow(existing, SW_RESTORE);
                SetForegroundWindow(existing);
            }
            return;
        }
        serve_window(cfg);
        *ST.lock().unwrap() = None;
        OPEN.store(false, Ordering::SeqCst);
    }
}

unsafe fn serve_window(cfg: &Config) {
    {
        let s = keys::load();
        let mut found = crate::audio::mics();
        if !s.mic_device.is_empty() && !found.iter().any(|m| m.0 == s.mic_device) {
            found.push((s.mic_device.clone(), "Saved microphone (not plugged in)".into())); // keep the choice instead of dropping it
        }
        let mic_at = found.iter().position(|m| m.0 == s.mic_device).map_or(0, |i| i + 1);
        let mut mic_names = vec!["Windows default microphone".to_string()];
        mic_names.extend(found.iter().map(|m| m.1.clone()));
        let mic_ids: Vec<String> = std::iter::once(String::new()).chain(found.into_iter().map(|m| m.0)).collect();
        *ST.lock().unwrap() = Some(St { keys: s.keys.clone(), adding: false, cfg: cfg.clone(), mics: mic_ids });

        let hinst = GetModuleHandleW(ptr::null());
        let mut wc: WNDCLASSW = mem::zeroed();
        wc.lpfnWndProc = Some(wndproc);
        wc.hInstance = hinst;
        wc.hIcon = LoadIconW(hinst, ptr::without_provenance(1));
        wc.hCursor = LoadCursorW(ptr::null_mut(), IDC_ARROW);
        wc.hbrBackground = 16 as _; // COLOR_BTNFACE + 1
        let class = wide(CLASS);
        wc.lpszClassName = class.as_ptr();
        RegisterClassW(&wc); // fails harmlessly if a previous window already registered it

        // the manifest makes the app DPI aware, so lay out in pixels scaled by the screen's DPI
        let dpi = sys::layout_dpi(440, 660);
        let d = |v: i32| v * dpi / 96;

        let style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
        let mut r = RECT { left: 0, top: 0, right: d(440), bottom: d(660) };
        AdjustWindowRect(&mut r, style, 0);
        let hwnd = CreateWindowExW(0, class.as_ptr(), wide("Kiru settings").as_ptr(), style, CW_USEDEFAULT, CW_USEDEFAULT, r.right - r.left, r.bottom - r.top, ptr::null_mut(), ptr::null_mut(), hinst, ptr::null());
        if hwnd.is_null() {
            return sys::alert("Can't open the settings window.");
        }
        let font = CreateFontW(-d(15), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, wide("Segoe UI").as_ptr());
        let mk = |class: &str, text: &str, ex: u32, style: u32, x: i32, y: i32, w: i32, h: i32, id: usize| {
            let c = CreateWindowExW(ex, wide(class).as_ptr(), wide(text).as_ptr(), WS_CHILD | WS_VISIBLE | style, d(x), d(y), d(w), d(h), hwnd, id as *mut _, hinst, ptr::null());
            SendMessageW(c, WM_SETFONT, font as WPARAM, 1);
        };
        let (edge, tab) = (WS_EX_CLIENTEDGE, WS_TABSTOP);
        for (i, title) in TITLES.iter().enumerate() {
            let y = 14 + i as i32 * 116;
            mk("STATIC", title, 0, 0, 16, y, 408, 20, 0);
            mk("LISTBOX", "", edge, tab | WS_VSCROLL | 0x101, 16, y + 24, 296, 72, LIST + i); // LBS_NOTIFY | LBS_NOINTEGRALHEIGHT
            mk("BUTTON", "Add key", 0, tab, 324, y + 24, 100, 32, ADD + i);
            mk("BUTTON", "Remove", 0, tab, 324, y + 64, 100, 32, DEL + i);
        }
        mk("STATIC", "Clip length in seconds (5 to 240):", 0, 0, 16, 482, 250, 20, 0);
        mk("EDIT", &s.clip_seconds.to_string(), edge, tab | 0x2080, 274, 478, 60, 26, SECS); // ES_NUMBER | ES_AUTOHSCROLL
        mk("STATIC", "Resolution:", 0, 0, 16, 518, 80, 20, 0);
        mk("COMBOBOX", "", 0, tab | WS_VSCROLL | 3, 96, 514, 150, 200, RES); // CBS_DROPDOWNLIST
        mk("STATIC", "Frame rate:", 0, 0, 256, 518, 84, 20, 0);
        mk("COMBOBOX", "", 0, tab | WS_VSCROLL | 3, 344, 514, 80, 200, FPS);
        mk("STATIC", "Microphone:", 0, 0, 16, 558, 90, 20, 0);
        mk("COMBOBOX", "", 0, tab | WS_VSCROLL | 3, 110, 554, 314, 200, MIC);
        mk("STATIC", "", 0, 0, 16, 610, 300, 40, MSG);
        mk("BUTTON", "Save", 0, tab, 324, 608, 100, 32, SAVE);
        let (res_at, fps_at) = (keys::SIZES.iter().position(|(n, _)| *n == s.resolution).unwrap_or(0), keys::FPS.iter().position(|f| *f == s.fps).unwrap_or(1));
        for (id, items, at) in [(RES, RES_LABELS.iter().map(|x| x.to_string()).collect::<Vec<_>>(), res_at), (FPS, keys::FPS.iter().map(|f| f.to_string()).collect(), fps_at)] {
            for text in items {
                SendMessageW(item(hwnd, id), CB_ADDSTRING, 0, wide(&text).as_ptr() as LPARAM);
            }
            SendMessageW(item(hwnd, id), CB_SETCURSEL, at, 0);
        }
        for name in &mic_names {
            SendMessageW(item(hwnd, MIC), CB_ADDSTRING, 0, wide(name).as_ptr() as LPARAM);
        }
        SendMessageW(item(hwnd, MIC), CB_SETCURSEL, mic_at, 0);
        refill(hwnd);
        ShowWindow(hwnd, SW_SHOW);
        SetForegroundWindow(hwnd);

        let mut m: MSG = mem::zeroed();
        while GetMessageW(&mut m, ptr::null_mut(), 0, 0) > 0 {
            if IsDialogMessageW(hwnd, &m) == 0 {
                TranslateMessage(&m);
                DispatchMessageW(&m);
            }
        }
        DeleteObject(font);
    }
}
