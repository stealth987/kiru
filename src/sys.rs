//! The few Win32 calls Kiru needs, kept in one place.
use std::{
    ffi::c_void,
    mem,
    os::windows::{ffi::OsStrExt, process::CommandExt},
    process::{Child, Command},
    ptr,
    thread::sleep,
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::{CloseHandle, GetLastError, SetHandleInformation, ERROR_ALREADY_EXISTS, HANDLE_FLAG_INHERIT, INVALID_HANDLE_VALUE, SYSTEMTIME},
    System::{
        Console::{GetStdHandle, STD_ERROR_HANDLE, STD_INPUT_HANDLE, STD_OUTPUT_HANDLE},
        Diagnostics::ToolHelp::{CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS},
        JobObjects::*,
        SystemInformation::GetLocalTime,
        Threading::{
            CreateMutexW, GetCurrentProcess, GetExitCodeProcess, OpenProcess, QueryFullProcessImageNameW, TerminateProcess,
            PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE, CREATE_BREAKAWAY_FROM_JOB,
        },
    },
    UI::{Input::KeyboardAndMouse::GetAsyncKeyState, WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW}},
};
use windows_sys::Win32::{
    Media::Audio::{PlaySoundW, SND_FILENAME, SND_NODEFAULT, SND_SYNC},
    System::Diagnostics::Debug::MessageBeep,
};

fn local() -> SYSTEMTIME {
    unsafe {
        let mut t: SYSTEMTIME = mem::zeroed();
        GetLocalTime(&mut t);
        t
    }
}

/// "20261220-105301", sorts by time, safe in file names.
pub fn stamp() -> String {
    let t = local();
    format!("{:04}{:02}{:02}-{:02}{:02}{:02}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond)
}

pub fn iso() -> String {
    let t = local();
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond)
}

pub fn fg_title() -> Option<String> {
    unsafe {
        let h = GetForegroundWindow();
        if h.is_null() {
            return None;
        }
        let mut b = [0u16; 256];
        let n = GetWindowTextW(h, b.as_mut_ptr(), 256);
        (n > 0).then(|| String::from_utf16_lossy(&b[..n as usize]))
    }
}

/// The sound for a clip, screenshot or recording: sound.wav in the Kiru folder if there is one, else the
/// Windows beep. It plays to the end before returning: a command-line save exits right after, which would cut it off.
pub fn beep() {
    let wav: Vec<u16> = crate::config::home().join("sound.wav").as_os_str().encode_wide().chain([0]).collect();
    let played = unsafe { PlaySoundW(wav.as_ptr(), ptr::null_mut(), SND_FILENAME | SND_NODEFAULT | SND_SYNC) } != 0;
    if !played {
        unsafe { MessageBeep(0) };
    }
}

/// A live Kiru process (Kiru.exe, kiru-cli.exe, or a Clipper.exe from before the rename). The image name is checked because a
/// pid file left by a crash can name a pid Windows has since given to another program, which `stop` would kill.
pub fn pid_alive(pid: u32) -> bool {
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h.is_null() {
            return false;
        }
        let (mut code, mut buf, mut len) = (0u32, [0u16; 1024], 1024u32);
        let alive = GetExitCodeProcess(h, &mut code) != 0 && code == 259; // STILL_ACTIVE
        let named = QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len) != 0;
        CloseHandle(h);
        let exe = String::from_utf16_lossy(&buf[..len as usize]).to_lowercase();
        alive && named && exe.rsplit('\\').next().is_some_and(|f| f.starts_with("kiru") || f.starts_with("clipper"))
    }
}

/// True for the first process to ask for this Kiru home; the named mutex lives until the process exits.
/// The pid file alone can't stop two copies started at the same moment (a double double-click).
pub fn first_instance(home: &std::path::Path) -> bool {
    let name: String = home.to_string_lossy().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '_' }).collect();
    let w: Vec<u16> = format!("Local\\Kiru-{name}").encode_utf16().chain([0]).collect();
    unsafe {
        let h = CreateMutexW(ptr::null(), 0, w.as_ptr());
        !h.is_null() && GetLastError() != ERROR_ALREADY_EXISTS
    }
}

pub fn kill(pid: u32) {
    unsafe {
        let h = OpenProcess(PROCESS_TERMINATE, 0, pid);
        if !h.is_null() {
            TerminateProcess(h, 0);
            CloseHandle(h);
        }
    }
}

/// The top process of an app (Discord runs a tree of Discord.exe; per-app audio capture wants the root).
pub fn find_root_pid(exe: &str) -> Option<u32> {
    let mut all: Vec<(u32, u32, String)> = vec![];
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE {
            return None;
        }
        let mut e: PROCESSENTRY32W = mem::zeroed();
        e.dwSize = mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = Process32FirstW(snap, &mut e);
        while ok != 0 {
            let name: Vec<u16> = e.szExeFile.iter().take_while(|&&c| c != 0).copied().collect();
            all.push((e.th32ProcessID, e.th32ParentProcessID, String::from_utf16_lossy(&name)));
            ok = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    root_of(&all, exe)
}

fn root_of(all: &[(u32, u32, String)], exe: &str) -> Option<u32> {
    let same: Vec<_> = all.iter().filter(|p| p.2.eq_ignore_ascii_case(exe)).collect();
    same.iter().find(|p| !same.iter().any(|q| q.0 == p.1)).map(|p| p.0)
}

/// Keep a child we are about to detach from inheriting our stdio pipes. Otherwise whoever reads
/// our output (a shell pipeline, an agent tool) waits for EOF until the daemon exits.
pub fn hide_stdio_from_children() {
    unsafe {
        for std in [STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE] {
            let h = GetStdHandle(std);
            if !h.is_null() && h != INVALID_HANDLE_VALUE {
                SetHandleInformation(h, HANDLE_FLAG_INHERIT, 0);
            }
        }
    }
}

/// Start a program that stays open when Kiru quits, outside the job below.
pub fn spawn_free(c: &mut Command, flags: u32) -> std::io::Result<Child> {
    // Windows refuses to leave the job of a program that started us, if that one doesn't allow it
    c.creation_flags(flags | CREATE_BREAKAWAY_FROM_JOB).spawn().or_else(|_| c.creation_flags(flags).spawn())
}

/// Put this process in a job that kills every child (the ffmpegs) when it dies,
/// however it dies. Without this `stop` would leave recorders running.
pub fn kill_children_on_exit() {
    unsafe {
        let job = CreateJobObjectW(ptr::null(), ptr::null());
        if job.is_null() {
            return;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const c_void,
            mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        AssignProcessToJobObject(job, GetCurrentProcess()); // handle stays open on purpose
    }
}

/// Wait for the user to press a key or combo, whatever it is, and say which. The menu uses this
/// because a browser window can't see keys like F11, or ones another program has claimed.
pub fn capture_combo(timeout: Duration) -> Option<String> {
    let flag = crate::config::home().join("capturing");
    let _ = std::fs::write(&flag, "");
    let key = capture_inner(timeout);
    sleep(Duration::from_millis(300)); // a hotkey message for the same press may still be queued
    let _ = std::fs::remove_file(flag);
    key
}

/// True while the settings window is waiting for a key, so choosing F9 there doesn't also save a clip.
/// A file, because the window can be a second process. Old flags (a crash) are ignored after 20 s.
pub fn capturing() -> bool {
    std::fs::metadata(crate::config::home().join("capturing"))
        .and_then(|m| m.modified())
        .is_ok_and(|t| t.elapsed().is_ok_and(|e| e < Duration::from_secs(20)))
}

fn capture_inner(timeout: Duration) -> Option<String> {
    let down = |vk: u32| unsafe { GetAsyncKeyState(vk as i32) as u16 & 0x8000 != 0 };
    let skip = |vk: u32| matches!(vk, 0x01..=0x07 | 0x10..=0x12 | 0x5B | 0x5C | 0xA0..=0xA5);
    let start = Instant::now();
    // let the click or Enter that started the capture finish first, or Enter would be bound as the key
    while (1u32..=254).any(down) && start.elapsed() < Duration::from_secs(2) {
        sleep(Duration::from_millis(10));
    }
    while start.elapsed() < timeout {
        for vk in 8u32..=254 {
            if skip(vk) || !down(vk) {
                continue;
            }
            let mods = [(0x11, 2), (0x12, 1), (0x10, 4)].iter().filter(|(k, _)| down(*k)).map(|(_, f)| f).sum::<u32>()
                | if down(0x5B) || down(0x5C) { 8 } else { 0 };
            if let Some(name) = crate::keys::name_of(mods, vk) {
                while down(vk) && start.elapsed() < timeout + Duration::from_secs(2) {
                    sleep(Duration::from_millis(20)); // wait for release so it isn't read twice
                }
                return Some(name);
            }
        }
        sleep(Duration::from_millis(10));
    }
    None
}

/// A message box, for the one case a window-less app has nothing else to say it with.
pub fn alert(text: &str) {
    use windows_sys::Win32::UI::WindowsAndMessaging::MessageBoxW;
    let w: Vec<u16> = text.encode_utf16().chain([0]).collect();
    let t: Vec<u16> = "Kiru".encode_utf16().chain([0]).collect();
    unsafe { MessageBoxW(ptr::null_mut(), w.as_ptr(), t.as_ptr(), 0x10) };
}

/// Pixel size of monitor number `idx` in Windows' enumeration order (the same order ffmpeg's monitor_idx uses on one-GPU setups).
/// shortcut: with several monitors on different GPUs the order can differ; then the picture is scaled to the wrong shape, so check config.toml monitor.
pub fn screen_size(idx: u32) -> Option<(i32, i32)> {
    use windows_sys::Win32::Foundation::{LPARAM, RECT};
    use windows_sys::Win32::Graphics::Gdi::{EnumDisplayMonitors, HDC, HMONITOR};
    unsafe extern "system" fn cb(_: HMONITOR, _: HDC, r: *mut RECT, data: LPARAM) -> i32 {
        let v = &mut *(data as *mut Vec<(i32, i32)>);
        v.push(((*r).right - (*r).left, (*r).bottom - (*r).top));
        1
    }
    let mut v: Vec<(i32, i32)> = vec![];
    unsafe { EnumDisplayMonitors(std::ptr::null_mut(), std::ptr::null(), Some(cb), &mut v as *mut _ as LPARAM) };
    v.get(idx as usize).copied()
}

/// The DPI to lay out a window of `w` x `h` logical pixels at: the screen's, lowered if the window would
/// not fit the work area (a 1080p laptop at 175% has about 590 logical pixels of height).
pub fn layout_dpi(w: i32, h: i32) -> i32 {
    use windows_sys::Win32::{Foundation::RECT, Graphics::Gdi::{GetDC, GetDeviceCaps, ReleaseDC, LOGPIXELSX}};
    use windows_sys::Win32::UI::WindowsAndMessaging::{SystemParametersInfoW, SPI_GETWORKAREA};
    unsafe {
        let dc = GetDC(ptr::null_mut());
        let dpi = GetDeviceCaps(dc, LOGPIXELSX as i32).max(96);
        ReleaseDC(ptr::null_mut(), dc);
        let mut r: RECT = mem::zeroed();
        if SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut r as *mut _ as *mut c_void, 0) == 0 {
            return dpi;
        }
        // + 60 for the title bar and borders
        dpi.min((r.right - r.left) * 96 / (w + 20)).min((r.bottom - r.top) * 96 / (h + 60)).max(72)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn root_process_is_the_one_whose_parent_is_not_the_same_app() {
        let p = |pid, ppid, n: &str| (pid, ppid, n.to_string());
        let all = [p(1, 0, "explorer.exe"), p(10, 1, "Discord.exe"), p(11, 10, "Discord.exe"), p(12, 11, "discord.exe"), p(20, 1, "DiscordSystemHelper.exe")];
        assert_eq!(root_of(&all, "Discord.exe"), Some(10));
        assert_eq!(root_of(&all, "Steam.exe"), None);
    }

}
