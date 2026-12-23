//! The clip viewer: your saved clips in a list, and a plain player (play, pause, frame step, slow motion, seek).
//! Playback is Windows' own Media Foundation player (MFPlay), so it adds nothing to download and nothing runs
//! unless this window is open. It plays the clip's first audio track, which is the mix.
use crate::{config::Config, edit, rec, ui};
use std::{cell::{Cell, RefCell}, fs, mem, process::Command, ptr, sync::Mutex, thread, time::SystemTime};
use windows::{
    core::{GUID, PCWSTR},
    Win32::{
        Foundation::HWND as WinHwnd,
        Media::MediaFoundation::{IMFPMediaItem, IMFPMediaPlayer, MFPCreateMediaPlayer, MFP_OPTION_NONE},
        System::Com::{CoInitializeEx, StructuredStorage::PROPVARIANT, COINIT_APARTMENTTHREADED},
    },
};
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM},
    Graphics::Gdi::{CreateFontW, DeleteObject},
    System::LibraryLoader::GetModuleHandleW,
    UI::{
        Controls::{InitCommonControlsEx, INITCOMMONCONTROLSEX},
        Input::KeyboardAndMouse::GetCapture,
        WindowsAndMessaging::*,
    },
};

#[derive(Clone)]
struct Clip {
    id: String,
    path: String,
    bookmarks: Vec<f64>,
}

static CLIPS: Mutex<Vec<Clip>> = Mutex::new(Vec::new());
static CFG: Mutex<Option<Config>> = Mutex::new(None);
thread_local! { // COM objects belong to the window's thread
    static PLAYER: RefCell<Option<IMFPMediaPlayer>> = const { RefCell::new(None) };
    static DURATION: Cell<f64> = const { Cell::new(0.0) };
    static SHOWN: RefCell<(String, String)> = const { RefCell::new((String::new(), String::new())) }; // label and button text on screen
    static SEEN: Cell<Option<SystemTime>> = const { Cell::new(None) }; // clips folders as last listed
    static TICKS: Cell<u32> = const { Cell::new(0) };
    static MARKS: RefCell<Vec<f64>> = const { RefCell::new(Vec::new()) }; // bookmarks of the clip that is loaded
    static DPI: Cell<i32> = const { Cell::new(96) };
    static MIN_SIZE: Cell<(i32, i32)> = const { Cell::new((0, 0)) }; // the window can't be made smaller than it opens
}

const CLASS: &str = "KiruViewer";
const LIST: usize = 200;
const VIDEO: usize = 201;
const SEEK: usize = 202;
const TIME: usize = 203;
const PLAY: usize = 210;
const STEP: usize = 211;
const SPEED: usize = 212;
const EDIT: usize = 220;
const FOLDER: usize = 221;
const CLIP_TIME: usize = 222;
const MSG: usize = 230;
const SPEED_LABEL: usize = 231;
const SPEEDS: [(&str, f32); 4] = [("0.25x", 0.25), ("0.5x", 0.5), ("1x", 1.0), ("2x", 2.0)];
const STOPPED: i32 = 1;
const PLAYING: i32 = 2;

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain([0]).collect()
}
fn item(hwnd: HWND, id: usize) -> HWND {
    unsafe { GetDlgItem(hwnd, id as i32) }
}
fn set_text(hwnd: HWND, id: usize, s: &str) {
    unsafe { SetWindowTextW(item(hwnd, id), wide(s).as_ptr()) };
}
fn send(hwnd: HWND, id: usize, msg: u32, w: usize, l: isize) -> isize {
    unsafe { SendMessageW(item(hwnd, id), msg, w, l) }
}
fn secs(pv: &PROPVARIANT) -> f64 {
    unsafe { pv.Anonymous.Anonymous.Anonymous.hVal as f64 / 1e7 } // 100 ns units
}
fn clock(s: f64) -> String {
    let s = s.max(0.0) as u32;
    format!("{}:{:02}", s / 60, s % 60)
}
/// Calls run on a copy (a COM AddRef), not under the RefCell's borrow: a synchronous call such as opening a
/// clip pumps messages, and a close (WM_DESTROY's borrow_mut) arriving then would panic and abort the app.
fn player<R>(f: impl FnOnce(&IMFPMediaPlayer) -> R) -> Option<R> {
    PLAYER.with(|p| p.borrow().clone()).as_ref().map(f)
}
fn state() -> i32 {
    player(|p| unsafe { p.GetState().map(|s| s.0).unwrap_or(0) }).unwrap_or(0)
}
fn position() -> f64 {
    player(|p| unsafe { p.GetPosition(&GUID::zeroed()).map(|v| secs(&v)).unwrap_or(0.0) }).unwrap_or(0.0)
}
fn seek_to(t: f64) {
    player(|p| unsafe { p.SetPosition(&GUID::zeroed(), &PROPVARIANT::from((t.max(0.0) * 1e7) as i64)) });
}

/// "2026-12-20 17:12  0:30  record  2 bookmarks" from a clip's json.
fn describe(m: &serde_json::Value) -> String {
    let id = m["id"].as_str().unwrap_or("?");
    let when = match (id.get(..8), id.get(9..15)) {
        (Some(d), Some(t)) if id.len() >= 15 && id.as_bytes()[8] == b'-' => format!("{}-{}-{} {}:{}", &d[..4], &d[4..6], &d[6..], &t[..2], &t[2..4]),
        _ => id.to_string(),
    };
    let mut s = format!("{when}   {}", clock(m["duration"].as_f64().unwrap_or(0.0)));
    if let Some(r) = m["reason"].as_str() {
        s += &format!("   {r}");
    }
    match m["bookmarks"].as_array().map_or(0, Vec::len) {
        0 => {}
        1 => s += "   1 bookmark",
        n => s += &format!("   {n} bookmarks"),
    }
    s
}

/// Fill the list from raw\ and Val\, keeping the selection on the same clip.
fn refill(hwnd: HWND, keep: Option<String>) {
    let cfg = CFG.lock().unwrap().clone().unwrap();
    let metas = rec::list(&cfg, 2000);
    let clips: Vec<Clip> = metas
        .iter()
        .filter_map(|m| {
            let id = m["id"].as_str()?.to_string();
            let path = rec::clip_file(&cfg, &id).ok()?;
            Some(Clip {
                path: path.to_string_lossy().into(),
                bookmarks: m["bookmarks"].as_array().into_iter().flatten().filter_map(|b| b.as_f64()).collect(),
                id,
            })
        })
        .collect();
    send(hwnd, LIST, LB_RESETCONTENT, 0, 0);
    for m in metas.iter().filter(|m| clips.iter().any(|c| Some(c.id.as_str()) == m["id"].as_str())) {
        send(hwnd, LIST, LB_ADDSTRING, 0, wide(&describe(m)).as_ptr() as isize);
    }
    if let Some(i) = keep.and_then(|k| clips.iter().position(|c| c.id == k)) {
        send(hwnd, LIST, LB_SETCURSEL, i, 0);
    }
    *CLIPS.lock().unwrap() = clips;
    SEEN.with(|s| s.set(changed(&cfg)));
}

/// When either clips folder last changed: a new clip in raw\, or something Val made.
fn changed(cfg: &Config) -> Option<SystemTime> {
    [cfg.clips(), cfg.val()].iter().filter_map(|d| fs::metadata(d).and_then(|m| m.modified()).ok()).max()
}

fn rate(hwnd: HWND) -> f32 {
    SPEEDS[(send(hwnd, SPEED, CB_GETCURSEL, 0, 0).max(0) as usize).min(SPEEDS.len() - 1)].1
}

fn load(hwnd: HWND, i: usize) {
    let Some(clip) = CLIPS.lock().unwrap().get(i).cloned() else { return };
    let url = wide(&clip.path);
    let r = player(|p| unsafe {
        let mut it: Option<IMFPMediaItem> = None;
        p.CreateMediaItemFromURL(PCWSTR(url.as_ptr()), true, 0, Some(&mut it))?; // true = wait until it is ready
        p.SetMediaItem(it.as_ref().ok_or_else(windows::core::Error::empty)?)?;
        p.Play()?;
        let _ = p.SetRate(rate(hwnd));
        Ok::<(), windows::core::Error>(())
    });
    match r {
        Some(Ok(())) => set_text(hwnd, MSG, ""),
        Some(Err(e)) => set_text(hwnd, MSG, &format!("Windows can't play this clip: {}", e.message().trim())),
        None => {}
    }
    // the player reports the new clip's length a moment later (tick() picks it up and draws the bookmarks)
    DURATION.with(|d| d.set(0.0));
    MARKS.with(|m| *m.borrow_mut() = clip.bookmarks);
    send(hwnd, SEEK, 0x409, 1, 0); // TBM_CLEARTICS
}

/// One tick on the seek bar (which runs 0..1000) for every bookmark.
fn draw_ticks(hwnd: HWND, dur: f64) {
    send(hwnd, SEEK, 0x409, 1, 0); // TBM_CLEARTICS
    MARKS.with(|m| {
        for b in m.borrow().iter().filter(|_| dur > 0.0) {
            send(hwnd, SEEK, 0x404, 0, (b / dur * 1000.0).clamp(0.0, 1000.0) as isize); // TBM_SETTIC
        }
    });
}

fn toggle() {
    let (st, dur) = (state(), DURATION.with(Cell::get));
    if st == PLAYING {
        player(|p| unsafe { p.Pause() });
    } else {
        if st == STOPPED || (dur > 0.0 && position() >= dur - 0.2) {
            seek_to(0.0); // at the end: play again from the start
        }
        player(|p| unsafe { p.Play() });
    }
}

fn step() {
    if state() == PLAYING {
        player(|p| unsafe { p.Pause() });
    }
    player(|p| unsafe { p.FrameStep() });
}

/// Every 100 ms while the window is open: move the bar, the clock and the Play/Pause text.
fn tick(hwnd: HWND) {
    let reported = player(|p| unsafe { p.GetDuration(&GUID::zeroed()).map(|v| secs(&v)).ok() }).flatten().filter(|d| *d > 0.0);
    if let Some(d) = reported.filter(|d| (d - DURATION.with(Cell::get)).abs() > 0.01) {
        DURATION.with(|c| c.set(d));
        draw_ticks(hwnd, d);
    }
    let (st, dur) = (state(), DURATION.with(Cell::get));
    if st != PLAYING {
        player(|p| unsafe { p.UpdateVideo() }); // a paused picture isn't redrawn after the window was covered
    }
    let pos = if st == STOPPED && dur > 0.0 { dur } else { position().min(dur.max(0.01)) };
    if unsafe { GetCapture() } != item(hwnd, SEEK) && dur > 0.0 {
        send(hwnd, SEEK, 0x405, 1, (pos / dur * 1000.0) as isize); // TBM_SETPOS
    }
    let label = format!("{} / {}", clock(pos), clock(dur));
    let button = if st == PLAYING { "Pause" } else { "Play" }.to_string();
    SHOWN.with(|s| {
        let mut s = s.borrow_mut();
        if s.0 != label {
            set_text(hwnd, TIME, &label);
        }
        if s.1 != button {
            set_text(hwnd, PLAY, &button);
        }
        *s = (label, button);
    });
    // new clips: look at the folder about every 2 s and relist only if it changed
    if TICKS.with(|t| t.replace(t.get() + 1)) % 20 == 19 {
        let cfg = CFG.lock().unwrap().clone().unwrap();
        let now = changed(&cfg);
        if now != SEEN.with(Cell::get) {
            let keep = send(hwnd, LIST, LB_GETCURSEL, 0, 0);
            let id = CLIPS.lock().unwrap().get(keep.max(0) as usize).map(|c| c.id.clone());
            refill(hwnd, id);
        }
    }
}

/// Place every control for a client area of `w` x `h` pixels. Positions are in the 96-dpi units the window was
/// designed in (1000 x 560): the list grows down, the video takes all the extra room, the controls keep to the bottom.
fn layout(hwnd: HWND, w: i32, h: i32) {
    let dpi = DPI.with(Cell::get);
    let (w, h) = (w * 96 / dpi, h * 96 / dpi);
    let mv = |id: usize, x: i32, y: i32, cw: i32, ch: i32| unsafe {
        MoveWindow(item(hwnd, id), x * dpi / 96, y * dpi / 96, cw * dpi / 96, ch * dpi / 96, 1);
    };
    let right = w - 12;
    mv(LIST, 12, 12, 292, h - 24);
    mv(VIDEO, 316, 12, right - 316, h - 182);
    mv(SEEK, 316, h - 162, right - 316, 32);
    mv(PLAY, 316, h - 118, 90, 32);
    mv(STEP, 414, h - 118, 90, 32);
    mv(SPEED_LABEL, 520, h - 112, 50, 20);
    mv(SPEED, 574, h - 116, 90, 200);
    mv(TIME, 686, h - 112, 300, 20);
    mv(EDIT, 316, h - 66, 120, 34);
    mv(FOLDER, 444, h - 66, 120, 34);
    mv(CLIP_TIME, 572, h - 66, 110, 34);
    let msg_x = if item(hwnd, CLIP_TIME).is_null() { 576 } else { 690 };
    mv(MSG, msg_x, h - 58, right - msg_x, 40);
    player(|p| unsafe { p.UpdateVideo() }); // MFPlay rescales the picture only when told
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    match msg {
        WM_COMMAND => {
            let (id, code) = (w & 0xFFFF, (w >> 16) & 0xFFFF);
            match (id, code) {
                (LIST, 1) => {
                    // LBN_SELCHANGE
                    let i = send(hwnd, LIST, LB_GETCURSEL, 0, 0);
                    if i >= 0 {
                        load(hwnd, i as usize);
                    }
                }
                (PLAY, 0) => toggle(),
                (STEP, 0) => step(),
                (SPEED, 1) => {
                    // CBN_SELCHANGE
                    let r = rate(hwnd);
                    let ok = player(|p| p.SetRate(r).is_ok()).unwrap_or(true);
                    set_text(hwnd, MSG, if ok { "" } else { "This clip can't play at that speed." });
                }
                (EDIT, 0) => edit::open(CFG.lock().unwrap().clone().unwrap()),
                (CLIP_TIME, 0) => edit::clip_time(&CFG.lock().unwrap().clone().unwrap()),
                (FOLDER, 0) => {
                    let _ = Command::new("explorer").arg(CFG.lock().unwrap().clone().unwrap().clips()).spawn();
                }
                _ => {}
            }
            0
        }
        WM_HSCROLL if l as HWND == item(hwnd, SEEK) => {
            // the bar was moved by hand; seek when the thumb is let go (code 5 is mid-drag)
            if w & 0xFFFF != 5 {
                let dur = DURATION.with(Cell::get);
                seek_to(send(hwnd, SEEK, 0x400, 0, 0) as f64 / 1000.0 * dur); // TBM_GETPOS
            }
            0
        }
        WM_TIMER => {
            tick(hwnd);
            0
        }
        WM_SIZE => {
            layout(hwnd, (l & 0xFFFF) as i32, ((l >> 16) & 0xFFFF) as i32);
            0
        }
        WM_GETMINMAXINFO => {
            let (mw, mh) = MIN_SIZE.with(Cell::get);
            if mw > 0 {
                let mmi = &mut *(l as *mut MINMAXINFO);
                mmi.ptMinTrackSize.x = mw;
                mmi.ptMinTrackSize.y = mh;
            }
            0
        }
        WM_DESTROY => {
            PLAYER.with(|p| {
                if let Some(p) = p.borrow_mut().take() {
                    let _ = p.Shutdown();
                }
            });
            PostQuitMessage(0);
            0
        }
        _ => DefWindowProcW(hwnd, msg, w, l),
    }
}

/// Open the viewer from another thread (the tray app).
pub fn open(cfg: Config) {
    thread::spawn(move || serve(&cfg));
}

/// Show the viewer and run it until it is closed. If one is already open, bring it forward.
pub fn serve(cfg: &Config) {
    if ui::in_app(cfg, "clips") {
        return;
    }
    unsafe {
        let existing = FindWindowW(wide(CLASS).as_ptr(), ptr::null());
        if !existing.is_null() {
            ShowWindow(existing, SW_RESTORE);
            SetForegroundWindow(existing);
            return;
        }
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED); // the player needs a COM apartment on this thread
        InitCommonControlsEx(&INITCOMMONCONTROLSEX { dwSize: mem::size_of::<INITCOMMONCONTROLSEX>() as u32, dwICC: 4 }); // the seek bar
        *CFG.lock().unwrap() = Some(cfg.clone());

        let hinst = GetModuleHandleW(ptr::null());
        let mut wc: WNDCLASSW = mem::zeroed();
        wc.lpfnWndProc = Some(wndproc);
        wc.hInstance = hinst;
        wc.hIcon = LoadIconW(hinst, ptr::without_provenance(1));
        wc.hCursor = LoadCursorW(ptr::null_mut(), IDC_ARROW);
        wc.hbrBackground = 16 as _; // COLOR_BTNFACE + 1
        let class = wide(CLASS);
        wc.lpszClassName = class.as_ptr();
        RegisterClassW(&wc);

        let dpi = crate::sys::layout_dpi(1000, 560);
        DPI.with(|c| c.set(dpi));
        let d = |v: i32| v * dpi / 96;

        let style = WS_OVERLAPPEDWINDOW;
        let mut r = RECT { left: 0, top: 0, right: d(1000), bottom: d(560) };
        AdjustWindowRect(&mut r, style, 0);
        let hwnd = CreateWindowExW(0, class.as_ptr(), wide("Kiru clips").as_ptr(), style, CW_USEDEFAULT, CW_USEDEFAULT, r.right - r.left, r.bottom - r.top, ptr::null_mut(), ptr::null_mut(), hinst, ptr::null());
        if hwnd.is_null() {
            return crate::sys::alert("Can't open the clip viewer.");
        }
        MIN_SIZE.with(|c| c.set((r.right - r.left, r.bottom - r.top)));
        let font = CreateFontW(-d(15), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, wide("Segoe UI").as_ptr());
        // created at 0,0; layout() places them, here and on every resize
        let mk = |class: &str, text: &str, ex: u32, style: u32, id: usize| {
            let c = CreateWindowExW(ex, wide(class).as_ptr(), wide(text).as_ptr(), WS_CHILD | WS_VISIBLE | style, 0, 0, 0, 0, hwnd, id as *mut _, hinst, ptr::null());
            SendMessageW(c, WM_SETFONT, font as WPARAM, 1);
        };
        let (edge, tab) = (WS_EX_CLIENTEDGE, WS_TABSTOP);
        mk("LISTBOX", "", edge, tab | WS_VSCROLL | 0x101, LIST); // LBS_NOTIFY | LBS_NOINTEGRALHEIGHT
        mk("STATIC", "", 0, 0, VIDEO); // the player draws into this
        mk("msctls_trackbar32", "", 0, tab, SEEK);
        mk("BUTTON", "Play", 0, tab, PLAY);
        mk("BUTTON", "Frame >", 0, tab, STEP);
        mk("STATIC", "Speed:", 0, 0, SPEED_LABEL);
        mk("COMBOBOX", "", 0, tab | WS_VSCROLL | 3, SPEED); // CBS_DROPDOWNLIST
        mk("STATIC", "0:00 / 0:00", 0, 0, TIME);
        mk("BUTTON", "Edit Clips", 0, tab, EDIT);
        mk("BUTTON", "Open folder", 0, tab, FOLDER);
        if !cfg.clip_time.is_empty() {
            mk("BUTTON", "Clip Time", 0, tab, CLIP_TIME);
        }
        mk("STATIC", "", 0, 0, MSG);
        let mut client: RECT = mem::zeroed();
        GetClientRect(hwnd, &mut client);
        layout(hwnd, client.right, client.bottom);
        send(hwnd, SEEK, 0x406, 1, 1000 << 16); // TBM_SETRANGE 0..1000
        for (name, _) in SPEEDS {
            send(hwnd, SPEED, CB_ADDSTRING, 0, wide(name).as_ptr() as isize);
        }
        send(hwnd, SPEED, CB_SETCURSEL, 2, 0);

        let mut p: Option<IMFPMediaPlayer> = None;
        match MFPCreateMediaPlayer(PCWSTR::null(), false, MFP_OPTION_NONE, None, Some(WinHwnd(item(hwnd, VIDEO))), Some(&mut p)) {
            Ok(()) => PLAYER.with(|c| *c.borrow_mut() = p),
            Err(e) => set_text(hwnd, MSG, &format!("The player did not start: {}", e.message().trim())),
        }
        refill(hwnd, None);
        if !CLIPS.lock().unwrap().is_empty() {
            send(hwnd, LIST, LB_SETCURSEL, 0, 0);
            load(hwnd, 0); // the newest clip
        } else {
            set_text(hwnd, MSG, "No clips yet. Press your clip key in a game.");
        }
        SetTimer(hwnd, 1, 100, None);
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
