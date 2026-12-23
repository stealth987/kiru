//! Recording, the rolling buffer, and everything you do to a clip.
//! ffmpeg does all the video work; this file builds its command lines and keeps files tidy.
use crate::{config::Config, daemon, keys::SIZES, sys};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::windows::process::CommandExt,
    path::{Path, PathBuf},
    process::Command,
    sync::Mutex,
    time::{Duration, SystemTime},
};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const SEGMENT_SECS: u32 = 2;

pub fn ff(cfg: &Config) -> Command {
    let mut c = Command::new(&cfg.ffmpeg);
    c.args(["-hide_banner", "-nostdin", "-loglevel", "error", "-y"]).creation_flags(CREATE_NO_WINDOW);
    if let Some(d) = exe_dir() {
        c.current_dir(d); // so arnndn finds DENOISE_MODEL by its bare name: a full Windows path needs filter escaping
    }
    c
}

/// RNNoise's own model (from Xiph's RNNoise), shipped beside Kiru's exe.
const DENOISE_MODEL: &str = "rnnoise.rnnn";

fn exe_dir() -> Option<PathBuf> {
    std::env::current_exe().ok()?.parent().map(Path::to_path_buf)
}

/// The filter graph for a clip's main track. With `denoise` the mic goes through RNNoise first; asetnsamples
/// fills out the last 10 ms block, which arnndn otherwise turns into a full-scale pop at the end of the clip.
fn mix_graph(idx: &[usize], base: usize, denoise: bool) -> String {
    let mut pre = String::new();
    let ins: String = idx
        .iter()
        .map(|&i| {
            if denoise && STEMS[i] == "me" {
                pre = format!("[0:a:{}]asetnsamples=n=480:p=1,arnndn=m={DENOISE_MODEL}[me];", base + i);
                "[me]".to_string()
            } else {
                format!("[0:a:{}]", base + i)
            }
        })
        .collect();
    match idx.len() {
        1 => format!("{pre}{ins}anull[mix]"),
        n => format!("{pre}{ins}amix=inputs={n}:normalize=0:duration=longest[mix]"),
    }
}

/// Encode one tiny frame with the configured encoder, so a PC without the right graphics card says so
/// at start instead of recording nothing.
pub fn encoder_works(cfg: &Config) -> Result<(), String> {
    run_ok(ff(cfg).args(["-f", "lavfi", "-i", "color=black:s=320x240", "-frames:v", "1", "-c:v", &cfg.encoder, "-f", "null", "-"]))
        .map_err(|e| format!("the video encoder {} doesn't work on this PC ({}).", cfg.encoder, e.lines().last().unwrap_or("")))
}

/// ffmpeg (or ffprobe) ran and exited 0, else its stderr as the error.
pub fn run_ok(c: &mut Command) -> Result<(), String> {
    let out = c.output().map_err(|e| format!("can't start ffmpeg: {e} (set ffmpeg = \"...\" in config.toml)"))?;
    if out.status.success() {
        Ok(())
    } else {
        Err(String::from_utf8_lossy(&out.stderr).trim().to_string())
    }
}

/// The configured bitrate is for 1440p at 60 fps; fewer pixels or frames need proportionally less (never below 3 Mbps).
pub fn bitrate_for(cfg: &Config, height: u32) -> String {
    let b = cfg.bitrate.trim();
    let n: f64 = b.trim_end_matches(['M', 'm', 'K', 'k']).parse().unwrap_or(12.0);
    let kbps = if b.ends_with(['K', 'k']) { n } else { n * 1000.0 };
    let pixels = if height == 0 { 1.0 } else { (height as f64 / 1440.0).powi(2) };
    format!("{}k", (kbps * pixels * cfg.fps as f64 / 60.0).max(3000.0).round() as u32)
}

/// The long-running recorder: desktop duplication -> GPU encoder -> 2 s .ts segments.
/// Segments are named by time and the daemon deletes the old ones, so there is no wrap-around.
pub fn record_cmd(cfg: &Config) -> Command {
    let mut c = ff(cfg);
    let audio = cfg.audio != "off";
    if audio && cfg.sync_ms > 0 {
        // the audio pipe starts counting before the first video frame exists; delay the picture to match
        c.args(["-itsoffset", &format!("{:.3}", cfg.sync_ms as f64 / 1000.0)]);
    }
    let height = SIZES.iter().find(|(n, _)| *n == cfg.resolution).map_or(0, |s| s.1);
    let source = if height == 0 {
        format!("ddagrab=output_idx={}:framerate={}:draw_mouse=1", cfg.monitor, cfg.fps)
    } else {
        // gfxcapture resizes on the graphics card (about 9% of a core at 1440p -> 720p; scaling on the CPU took 60 to 140%).
        // It only sends frames when the picture changes, so fps= repeats them to keep a steady rate.
        let (w, h) = sys::screen_size(cfg.monitor).unwrap_or((16, 9));
        let width = (height as u64 * w as u64 / h as u64 / 2 * 2).max(2);
        format!("gfxcapture=monitor_idx={}:max_framerate={}:width={width}:height={height}:resize_mode=scale,fps={}", cfg.monitor, cfg.fps, cfg.fps)
    };
    c.args(["-f", "lavfi", "-i"]).arg(source);
    if audio {
        // audio::feed writes 3 stereo pairs (game, friends, me) as 6 raw channels; split them back into 3 tracks
        c.args(["-f", "f32le", "-ar", "48000", "-ac", "6", "-probesize", "32", "-analyzeduration", "0", "-i", "pipe:0"]);
        c.args(["-filter_complex", "[1:a]pan=stereo|c0=c0|c1=c1[g];[1:a]pan=stereo|c0=c2|c1=c3[f];[1:a]pan=stereo|c0=c4|c1=c5[m]"]);
        c.args(["-map", "0:v", "-map", "[g]", "-map", "[f]", "-map", "[m]"]);
    }
    c.args(["-c:v", &cfg.encoder]).args(&cfg.encoder_args);
    c.args(["-b:v", &bitrate_for(cfg, height), "-g", &(cfg.fps * SEGMENT_SECS).to_string()]);
    c.args(["-force_key_frames", &format!("expr:gte(t,n_forced*{SEGMENT_SECS})")]);
    if audio {
        c.args(["-c:a", "aac", "-b:a", "128k"]);
    }
    c.args(["-f", "segment", "-segment_time", &SEGMENT_SECS.to_string()]);
    c.args(["-segment_format", "mpegts", "-reset_timestamps", "1", "-strftime", "1"]);
    c.arg(cfg.buffer().join("seg_%Y%m%d_%H%M%S.ts"));
    c
}

/// Non-empty .ts files in the buffer, oldest first. Time comes from mtime, which for a
/// segment is when ffmpeg last wrote it, so it is the end of that segment.
pub fn segments(dir: &Path) -> Vec<(PathBuf, SystemTime)> {
    let mut v: Vec<_> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x == "ts"))
        .filter_map(|e| {
            // not e.metadata(): the folder listing says 0 bytes for the segment ffmpeg still has open, and leaving
            // that one out would end every clip up to 2 s before the key was pressed
            let m = fs::metadata(e.path()).ok()?;
            if m.len() == 0 {
                return None;
            }
            Some((e.path(), m.modified().ok()?))
        })
        .collect();
    v.sort_by_key(|s| s.1);
    v
}

/// Segments covering the last `secs` seconds. The first one kept holds the start of the
/// window, so a clip can begin up to one segment (2 s) earlier than asked. Never later.
pub fn pick(segs: &[(PathBuf, SystemTime)], now: SystemTime, secs: u32) -> Vec<PathBuf> {
    let cut = now - Duration::from_secs(secs as u64);
    segs.iter().skip_while(|s| s.1 <= cut).map(|s| s.0.clone()).collect()
}

/// Delete every segment (and join list) in the buffer. Only Kiru's own files: buffer_dir may be a shared folder.
pub fn clear_buffer(cfg: &Config) {
    for e in fs::read_dir(cfg.buffer()).into_iter().flatten().flatten() {
        if e.file_name().to_str().is_some_and(|n| n.starts_with("seg_") || n.starts_with("list_")) {
            let _ = fs::remove_file(e.path());
        }
    }
}

pub fn clean_buffer(cfg: &Config) {
    if record_file().exists() {
        return; // a full recording is keeping every segment
    }
    let old = SystemTime::now() - Duration::from_secs(cfg.buffer_seconds as u64 + 30);
    for (p, t) in segments(&cfg.buffer()) {
        if t < old {
            let _ = fs::remove_file(p);
        }
    }
}

fn probe_duration(cfg: &Config, file: &Path) -> Option<f64> {
    let out = Command::new(&cfg.ffprobe)
        .args(["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"])
        .arg(file)
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .ok()?;
    String::from_utf8_lossy(&out.stdout).trim().parse().ok()
}

/// Ids come from outside (CLI, MCP), so only plain characters are allowed in them.
pub fn clip_file(cfg: &Config, id: &str) -> Result<PathBuf, String> {
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err(format!("bad clip id '{id}'"));
    }
    let name = format!("{id}.mp4");
    [cfg.clips(), cfg.val()].iter().map(|d| d.join(&name)).find(|p| p.exists()).ok_or(format!("no clip '{id}' (try: kiru-cli list)"))
}

/// A clip made from others goes in Val\, so raw\ only ever holds what the recorder saved.
fn new_in_val(cfg: &Config, base: &str) -> Result<(String, PathBuf), String> {
    fs::create_dir_all(cfg.val()).map_err(|e| e.to_string())?;
    let id = free_id(&cfg.val(), base);
    let out = cfg.val().join(format!("{id}.mp4"));
    Ok((id, out))
}

/// Before raw\ and Val\ every clip lived in clips\: sort what is left there into the two.
pub fn move_old_clips(old: &Path, raw: &Path, val: &Path) {
    for e in fs::read_dir(old).into_iter().flatten().flatten() {
        let name = e.file_name();
        let made = ["-cut", "-trim", "-mix", "_frames"].iter().any(|k| name.to_string_lossy().contains(k));
        let _ = fs::rename(e.path(), if made { val } else { raw }.join(&name));
    }
    let _ = fs::remove_dir(old); // only goes if it is empty now
}

/// Claims a new clip name by creating its empty .mp4, so two saves in the same second (a hotkey and a
/// trigger, say) can't pick the same name and overwrite each other. ffmpeg's -y then fills the file.
fn free_id(dir: &Path, base: &str) -> String {
    let mut id = base.to_string();
    let mut n = 2;
    while fs::OpenOptions::new().write(true).create_new(true).open(dir.join(format!("{id}.mp4"))).is_err() && n < 10_000 {
        id = format!("{base}-{n}");
        n += 1;
    }
    id
}

/// ffmpeg into `out`, removing the claimed (or half-written) file if it fails.
fn run_into(c: &mut Command, out: &Path) -> Result<(), String> {
    run_ok(c).inspect_err(|_| {
        let _ = fs::remove_file(out);
    })
}

pub const STEMS: [&str; 3] = ["game", "friends", "me"];

/// Which tracks go into a clip's main (first) audio track, and whether the three tracks are kept too.
pub struct Pick {
    pub mix: Vec<String>,
    pub stems: bool,
}

impl Pick {
    pub fn from(cfg: &Config) -> Pick {
        Pick { mix: cfg.clip_audio.clone(), stems: cfg.clip_stems }
    }
}

/// ffmpeg arguments that build a clip's audio. `base` is where the three tracks start in the input:
/// 0 in the buffer, 1 in a saved clip (its track 0 is the old mix). The video is always copied.
fn audio_args(cfg: &Config, p: &Pick, base: usize) -> Result<Vec<String>, String> {
    let s = |x: &str| x.to_string();
    if cfg.audio == "off" {
        return Ok(["-map", "0:v", "-c:v", "copy", "-an"].map(s).to_vec());
    }
    let mut idx = vec![];
    for name in &p.mix {
        let i = STEMS.iter().position(|t| t == name).ok_or_else(|| format!("unknown track '{name}' (use game, friends, me)"))?;
        if !idx.contains(&i) {
            idx.push(i);
        }
    }
    if idx.is_empty() {
        return Err("pick at least one track to mix: game, friends, me".into());
    }
    let denoise = cfg.mic_denoise && exe_dir().is_some_and(|d| d.join(DENOISE_MODEL).exists());
    let graph = mix_graph(&idx, base, denoise);
    let mut v: Vec<String> = ["-filter_complex", &graph, "-map", "0:v", "-map", "[mix]"].map(s).to_vec();
    if p.stems {
        for i in 0..3 {
            v.extend([s("-map"), format!("0:a:{}", base + i)]);
        }
    }
    v.extend(["-c:v", "copy", "-c:a", "copy", "-c:a:0", "aac", "-b:a:0", "160k", "-metadata:s:a:0", "title=mix"].map(s));
    if p.stems {
        for (i, name) in STEMS.iter().enumerate() {
            v.extend([format!("-metadata:s:a:{}", i + 1), format!("title={name}")]);
        }
    }
    Ok(v)
}

fn write_meta(cfg: &Config, id: &str, reason: &str, window: Option<String>, source: Option<&str>, pick: Option<&Pick>) -> Result<Value, String> {
    let file = clip_file(cfg, id)?;
    let meta = json!({
        "id": id,
        "file": file.to_string_lossy(),
        "created": sys::iso(),
        "duration": probe_duration(cfg, &file).map(|d| (d * 10.0).round() / 10.0),
        "reason": reason,
        "window": window,
        "source": source,
        "audio_mix": pick.filter(|_| cfg.audio != "off").map(|p| &p.mix),
        "audio_tracks": pick.filter(|p| p.stems && cfg.audio != "off").map(|_| STEMS),
    });
    fs::write(file.with_extension("json"), serde_json::to_string_pretty(&meta).unwrap()).map_err(|e| e.to_string())?;
    Ok(meta)
}

/// Cut the last `secs` seconds out of the buffer into raw\<id>.mp4, no re-encode.
pub fn save(cfg: &Config, secs: u32, reason: &str, window: Option<String>, tracks: &Pick) -> Result<Value, String> {
    save_inner(cfg, secs.clamp(1, cfg.buffer_seconds), reason, window, tracks, &[])
}

fn save_inner(cfg: &Config, secs: u32, reason: &str, window: Option<String>, tracks: &Pick, marks_ms: &[u64]) -> Result<Value, String> {
    let aargs = audio_args(cfg, tracks, 0)?;
    let all = segments(&cfg.buffer());
    let segs = pick(&all, SystemTime::now(), secs);
    // a segment's time is when it ended, so it began SEGMENT_SECS earlier
    let first_start_ms = all.iter().find(|(p, _)| segs.first() == Some(p)).map(|(_, t)| to_ms(*t).saturating_sub(SEGMENT_SECS as u64 * 1000));
    if segs.is_empty() {
        return Err("the buffer is empty or stale. Is the recorder running? try: kiru-cli status".into());
    }
    fs::create_dir_all(cfg.clips()).map_err(|e| e.to_string())?;
    let id = free_id(&cfg.clips(), &sys::stamp());
    let list = cfg.buffer().join(format!("list_{id}.txt"));
    let text: String = segs
        .iter()
        .map(|p| format!("file '{}'\n", p.to_string_lossy().replace('\\', "/").replace('\'', "'\\''")))
        .collect();
    let out = cfg.clips().join(format!("{id}.mp4"));
    fs::write(&list, text).map_err(|e| {
        let _ = fs::remove_file(&out);
        e.to_string()
    })?;
    let r = run_into(ff(cfg).args(["-f", "concat", "-safe", "0", "-i"]).arg(&list).args(&aargs).args(["-movflags", "+faststart"]).arg(&out), &out);
    let _ = fs::remove_file(&list);
    r?;
    if cfg.beep {
        sys::beep();
    }
    let mut meta = write_meta(cfg, &id, reason, window, None, Some(tracks))?;
    if let (false, Some(start)) = (marks_ms.is_empty(), first_start_ms) {
        meta["bookmarks"] = json!(offsets(marks_ms, start));
        fs::write(cfg.clips().join(format!("{id}.json")), serde_json::to_string_pretty(&meta).unwrap()).map_err(|e| e.to_string())?;
    }
    Ok(meta)
}

fn to_ms(t: SystemTime) -> u64 {
    t.duration_since(SystemTime::UNIX_EPOCH).unwrap_or_default().as_millis() as u64
}

/// Bookmark times as seconds into the clip (to 0.1 s). Marks from before the clip's first segment are dropped.
fn offsets(marks_ms: &[u64], clip_start_ms: u64) -> Vec<f64> {
    marks_ms.iter().filter_map(|m| m.checked_sub(clip_start_ms)).map(|d| (d as f64 / 100.0).round() / 10.0).collect()
}

/// A new copy of a saved clip with a different main track, built from its game/friends/me tracks.
/// The video is copied, so it takes a moment. Needs a clip saved with its tracks kept (clip_stems).
pub fn remix(cfg: &Config, id: &str, pick: &Pick) -> Result<Value, String> {
    let src = clip_file(cfg, id)?;
    let probe = Command::new(&cfg.ffprobe)
        .args(["-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0"])
        .arg(&src)
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| e.to_string())?;
    if String::from_utf8_lossy(&probe.stdout).lines().filter(|l| !l.trim().is_empty()).count() < 4 {
        return Err("this clip has no separate game/friends/me tracks to remix (it was saved with stems off)".into());
    }
    let aargs = audio_args(cfg, pick, 1)?;
    let (new_id, out) = new_in_val(cfg, &format!("{id}-mix"))?;
    run_into(ff(cfg).arg("-i").arg(&src).args(&aargs).args(["-movflags", "+faststart"]).arg(&out), &out)?;
    write_meta(cfg, &new_id, "remix", None, Some(id), Some(pick))
}

pub fn list(cfg: &Config, limit: usize) -> Vec<Value> {
    let mut v: Vec<Value> = [cfg.clips(), cfg.val()]
        .iter()
        .flat_map(|d| fs::read_dir(d).into_iter().flatten().flatten())
        .filter(|e| e.path().extension().is_some_and(|x| x == "json"))
        .filter_map(|e| Some((e.path(), serde_json::from_str::<Value>(&fs::read_to_string(e.path()).ok()?).ok()?)))
        .filter(|(_, m)| m["id"].is_string()) // Val\ also keeps Clip Time's own JSON
        .map(|(json, mut m)| {
            m["file"] = json!(json.with_extension("mp4").to_string_lossy()); // the one written down is wrong once the folder moves
            m
        })
        .collect();
    v.sort_by(|a, b| b["id"].as_str().cmp(&a["id"].as_str()));
    v.truncate(limit);
    v
}

/// Lossless cut into a new clip; the original stays. Starts snap to the keyframe before `start`.
pub fn trim(cfg: &Config, id: &str, start: f64, end: f64) -> Result<Value, String> {
    let src = clip_file(cfg, id)?;
    if !(start >= 0.0 && end > start) {
        return Err("need 0 <= start < end (seconds)".into());
    }
    if let Some(d) = probe_duration(cfg, &src).filter(|d| start >= *d) {
        return Err(format!("start {start} is past the end of the clip ({d:.1} s)"));
    }
    let (new_id, out) = new_in_val(cfg, &format!("{id}-trim"))?;
    run_into(
        ff(cfg)
            .args(["-ss", &start.to_string(), "-i"])
            .arg(&src)
            .args(["-t", &(end - start).to_string(), "-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart"])
            .arg(&out),
        &out,
    )?;
    write_meta(cfg, &new_id, "trim", None, Some(id), None)
}

/// One part of a cut: a whole clip, or the stretch from `start` to `end` seconds of it.
pub struct Part {
    pub id: String,
    pub range: Option<(f64, f64)>,
}

/// What ffprobe says about a clip's streams (codecs, picture size, audio channels). Clips join without
/// re-encoding only when these match, so a 1080p clip and a 1440p one, or one with stems and one without, can't.
fn layout(cfg: &Config, file: &Path) -> Result<String, String> {
    let out = Command::new(&cfg.ffprobe)
        .args(["-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,channels", "-of", "csv=p=0"])
        .arg(file)
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("can't start ffprobe: {e}"))?;
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

/// Join clips, or parts of them, in order into one new clip. It is re-encoded on the graphics card: copying
/// can only start a part on a keyframe, and the frames before the cut then pile up on one timestamp, which
/// plays as a freeze at every join. Each part is read from its exact start, and the concat filter lines them up.
pub fn combine(cfg: &Config, parts: &[Part]) -> Result<Value, String> {
    if parts.is_empty() {
        return Err("give at least one clip to combine".into());
    }
    let mut c = ff(cfg);
    let mut first: Option<(String, String)> = None;
    for p in parts {
        let file = clip_file(cfg, &p.id)?;
        let l = layout(cfg, &file)?;
        match &first {
            None => first = Some((p.id.clone(), l)),
            Some((id0, l0)) if *l0 != l => {
                return Err(format!("{} and {id0} were recorded with different settings (picture size or audio tracks), so they can't be joined", p.id))
            }
            _ => {}
        }
        if let Some((s, e)) = p.range {
            if !(s >= 0.0 && e > s) {
                return Err(format!("{}: need 0 <= start < end", p.id));
            }
            c.args(["-ss", &s.to_string(), "-to", &e.to_string()]);
        }
        c.arg("-i").arg(file);
    }
    let l0 = first.map(|f| f.1).unwrap_or_default();
    let tracks = l0.lines().filter(|l| l.contains("audio")).count();
    let height = l0.lines().find(|l| l.contains("video")).and_then(|l| l.split(',').filter_map(|x| x.parse::<u32>().ok()).nth(1)).unwrap_or(0);
    let mut graph = String::new();
    for i in 0..parts.len() {
        graph += &format!("[{i}:v]");
        for a in 0..tracks {
            graph += &format!("[{i}:a:{a}]");
        }
    }
    graph += &format!("concat=n={}:v=1:a={tracks}[v]", parts.len());
    c.args(["-filter_complex", &(graph + &(0..tracks).map(|a| format!("[a{a}]")).collect::<String>()), "-map", "[v]"]);
    for a in 0..tracks {
        c.args(["-map", &format!("[a{a}]")]);
        let title = if a == 0 { "mix" } else { STEMS.get(a - 1).copied().unwrap_or("audio") };
        c.args([format!("-metadata:s:a:{a}"), format!("title={title}")]);
    }
    c.args(["-c:v", &cfg.encoder]).args(&cfg.encoder_args).args(["-b:v", &bitrate_for(cfg, height)]);
    c.args(["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]);
    let (id, out) = new_in_val(cfg, &format!("{}-cut", sys::stamp()))?;
    run_into(c.arg(&out), &out)?;
    let ids: Vec<&str> = parts.iter().map(|p| p.id.as_str()).collect();
    write_meta(cfg, &id, "combine", None, Some(&ids.join(",")), None)
}

/// JPEGs an agent can look at: one every `every` seconds, or at the given times.
pub fn frames(cfg: &Config, id: &str, every: Option<f64>, at: &[f64]) -> Result<Value, String> {
    let src = clip_file(cfg, id)?;
    let dir = cfg.val().join(format!("{id}_frames"));
    let _ = fs::remove_dir_all(&dir); // frames from an earlier call would be listed as this one's
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let mut paths = vec![];
    if at.is_empty() {
        let every = every.unwrap_or(2.0).max(0.1);
        run_ok(
            ff(cfg)
                .arg("-i")
                .arg(&src)
                .args(["-vf", &format!("fps=1/{every},scale=960:-2"), "-q:v", "4", "-frames:v", "60"])
                .arg(dir.join("f_%03d.jpg")),
        )?;
        let mut v: Vec<_> = fs::read_dir(&dir).map_err(|e| e.to_string())?.flatten().map(|e| e.path()).collect();
        v.sort();
        paths = v;
    } else {
        for t in at.iter().take(60) {
            let p = dir.join(format!("t_{:.2}.jpg", t));
            run_ok(
                ff(cfg).args(["-ss", &t.to_string(), "-i"]).arg(&src).args(["-frames:v", "1", "-vf", "scale=960:-2", "-q:v", "4"]).arg(&p),
            )?;
            if p.exists() {
                paths.push(p); // a time past the end gives no picture, and ffmpeg doesn't call that an error
            }
        }
    }
    Ok(json!({ "clip": id, "frames": paths.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>() }))
}

pub fn record_file() -> PathBuf {
    crate::config::home().join("record.json")
}

/// When a full recording started (it is the file's content, ms since 1970), or None if none is running.
pub fn record_since() -> Option<SystemTime> {
    let ms: u64 = fs::read_to_string(record_file()).ok()?.trim().parse().ok()?;
    Some(SystemTime::UNIX_EPOCH + Duration::from_millis(ms))
}

/// A full recording needs no second encoder: the buffer already holds everything, so starting one only
/// stops the cleaner from deleting segments. Stopping joins every segment since the start into one clip.
pub fn record_start(cfg: &Config) -> Result<Value, String> {
    if !daemon::is_running(cfg) {
        return Err("the recorder isn't running. Start Kiru first (or: kiru-cli start)".into());
    }
    if record_since().is_some() {
        return Err("already recording; stop it first".into());
    }
    let ms = to_ms(SystemTime::now());
    let _ = fs::remove_file(marks_file());
    fs::write(record_file(), ms.to_string()).map_err(|e| e.to_string())?;
    if cfg.beep {
        sys::beep();
    }
    Ok(json!({ "recording": true }))
}

pub fn record_stop(cfg: &Config, window: Option<String>) -> Result<Value, String> {
    static SAVING: Mutex<()> = Mutex::new(()); // joining a long one takes a while; a second press must not save it twice
    let _one = SAVING.try_lock().map_err(|_| "the recording is already being saved")?;
    let since = record_since().ok_or("not recording")?;
    let secs = SystemTime::now().duration_since(since).unwrap_or_default().as_secs() as u32 + 1;
    let marks: Vec<u64> = fs::read_to_string(marks_file()).unwrap_or_default().lines().filter_map(|l| l.trim().parse().ok()).collect();
    // on failure the recording stays on, so the cleaner keeps its segments and stopping again retries
    let clip = save_inner(cfg, secs, "record", window, &Pick::from(cfg), &marks)?;
    let _ = fs::remove_file(record_file());
    let _ = fs::remove_file(marks_file());
    Ok(clip)
}

/// Kiru closed (or crashed, or the PC restarted) during a full recording: its segments are still in the buffer,
/// so save them before the start-up wipe. If they can't be joined they are moved to a folder of their own instead.
pub fn recover(cfg: &Config) -> Result<Option<Value>, String> {
    let Some(since) = record_since() else { return Ok(None) };
    let segs = pick(&segments(&cfg.buffer()), since, 0);
    let r = if segs.is_empty() { Ok(None) } else { record_stop(cfg, None).map(Some) };
    let r = r.map_err(|e| {
        let dir = cfg.buffer().join(format!("unsaved-{}", sys::stamp()));
        let _ = fs::create_dir_all(&dir);
        for s in &segs {
            let _ = fs::rename(s, dir.join(s.file_name().unwrap_or_default()));
        }
        format!("{e} (its pieces are in {})", dir.display())
    });
    let _ = fs::remove_file(record_file());
    let _ = fs::remove_file(marks_file());
    r
}

fn marks_file() -> PathBuf {
    crate::config::home().join("record.marks")
}

/// Mark this moment in the running full recording. The marks go into the clip's .json when the recording stops.
/// A file of its own, because record.json is just the start time and other code reads it as a number.
pub fn bookmark(cfg: &Config) -> Result<Value, String> {
    record_since().ok_or("bookmarks mark a moment in a full recording, and none is running (press the record key first)")?;
    let mut f = fs::OpenOptions::new().create(true).append(true).open(marks_file()).map_err(|e| e.to_string())?;
    writeln!(f, "{}", to_ms(SystemTime::now())).map_err(|e| e.to_string())?;
    if cfg.beep {
        sys::beep();
    }
    let n = fs::read_to_string(marks_file()).map(|t| t.lines().count()).unwrap_or(1);
    Ok(json!({ "bookmark": n }))
}

pub fn record_toggle(cfg: &Config, window: Option<String>) -> Result<Value, String> {
    if record_since().is_some() { record_stop(cfg, window) } else { record_start(cfg) }
}

/// A full-screen PNG in shots\. Also how you (or an agent) find the pixel region of a banner for a trigger.
pub fn screenshot(cfg: &Config) -> Result<Value, String> {
    let dir = crate::config::home().join("shots");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let mut out = dir.join(format!("{}.png", sys::stamp()));
    for n in 2.. {
        if !out.exists() {
            break;
        }
        out = dir.join(format!("{}-{n}.png", sys::stamp()));
    }
    run_ok(
        ff(cfg)
            .args(["-f", "lavfi", "-i"])
            .arg(format!("ddagrab=output_idx={}:framerate=1", cfg.monitor))
            .args(["-frames:v", "1", "-update", "1", "-vf", "hwdownload,format=bgra"])
            .arg(&out),
    )?;
    if cfg.beep {
        sys::beep();
    }
    Ok(json!({ "file": out.to_string_lossy() }))
}

#[cfg(test)]
mod tests {
    #[test]
    fn bookmarks_become_seconds_into_the_clip() {
        // clip starts at 10_000 ms; marks at 10_000, 12_340, 17_960 and one from before it
        assert_eq!(super::offsets(&[10_000, 12_340, 17_960, 9_000], 10_000), [0.0, 2.3, 8.0]);
    }

    #[test]
    fn bitrate_follows_pixels_and_frames() {
        let mut c = crate::config::Config::load_default();
        c.fps = 60;
        assert_eq!(super::bitrate_for(&c, 0), "24000k");
        assert_eq!(super::bitrate_for(&c, 1440), "24000k");
        assert_eq!(super::bitrate_for(&c, 1080), "13500k");
        c.fps = 30;
        assert_eq!(super::bitrate_for(&c, 720), "3000k"); // 24000 x .25 x .5 = 3000, the floor
        c.fps = 120;
        assert_eq!(super::bitrate_for(&c, 0), "48000k");
    }

    use super::*;

    fn seg(name: &str, t0: SystemTime, secs: u64) -> (PathBuf, SystemTime) {
        (PathBuf::from(name), t0 + Duration::from_secs(secs))
    }

    #[test]
    fn pick_keeps_the_segment_holding_the_start() {
        let t0 = SystemTime::UNIX_EPOCH + Duration::from_secs(1000);
        // segments end at +2, +4, ... +20; "now" is +20
        let segs: Vec<_> = (1..=10).map(|i| seg(&format!("s{i}"), t0, i * 2)).collect();
        let now = t0 + Duration::from_secs(20);
        // last 5 s = from +15: s8 ends at +16 and holds +14..+16, so s8..s10
        let got: Vec<_> = pick(&segs, now, 5).iter().map(|p| p.to_string_lossy().to_string()).collect();
        assert_eq!(got, ["s8", "s9", "s10"]);
        // asking for more than exists returns everything
        assert_eq!(pick(&segs, now, 240).len(), 10);
    }

    #[test]
    fn pick_is_empty_when_buffer_is_stale() {
        let t0 = SystemTime::UNIX_EPOCH + Duration::from_secs(1000);
        let segs = vec![seg("old", t0, 2)];
        assert!(pick(&segs, t0 + Duration::from_secs(600), 30).is_empty());
    }

    #[test]
    fn audio_args_mix_what_was_picked_and_keep_the_tracks() {
        let mut cfg = Config::load().unwrap();
        cfg.mic_denoise = false;
        let pick = |m: &[&str], stems| Pick { mix: m.iter().map(|x| x.to_string()).collect(), stems };
        // buffer: tracks at 0..2. Friends and me only:
        let a = audio_args(&cfg, &pick(&["friends", "me"], true), 0).unwrap().join(" ");
        assert!(a.contains("[0:a:1][0:a:2]amix=inputs=2:normalize=0"));
        assert!(a.contains("-map 0:a:0 -map 0:a:1 -map 0:a:2"));
        assert!(a.contains("title=mix") && a.contains("-metadata:s:a:3 title=me"));
        // saved clip: tracks start at 1, one track needs no mixing, no stems kept
        let b = audio_args(&cfg, &pick(&["game"], false), 1).unwrap().join(" ");
        assert!(b.contains("[0:a:1]anull[mix]") && !b.contains("-map 0:a:"));
        assert!(audio_args(&cfg, &pick(&[], true), 0).is_err());
        assert!(audio_args(&cfg, &pick(&["dog"], true), 0).is_err());
        // denoise touches only the mic, and only in the mix
        assert_eq!(
            mix_graph(&[0, 2], 1, true),
            "[0:a:3]asetnsamples=n=480:p=1,arnndn=m=rnnoise.rnnn[me];[0:a:1][me]amix=inputs=2:normalize=0:duration=longest[mix]"
        );
        assert_eq!(mix_graph(&[2], 0, true), "[0:a:2]asetnsamples=n=480:p=1,arnndn=m=rnnoise.rnnn[me];[me]anull[mix]");
        assert!(!mix_graph(&[0, 1], 0, true).contains("arnndn"));
    }

    #[test]
    fn the_segment_still_being_written_counts() {
        let dir = std::env::temp_dir().join(format!("kiru-open-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let mut f = fs::File::create(dir.join("seg_1.ts")).unwrap();
        f.write_all(b"video").unwrap();
        assert_eq!(segments(&dir).len(), 1); // f is still open, as ffmpeg's is
        drop(f);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn ids_are_claimed_and_the_buffer_wipe_spares_other_files() {
        let dir = std::env::temp_dir().join(format!("kiru-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        // two saves in the same second get different names
        assert_eq!(free_id(&dir, "20261220-120000"), "20261220-120000");
        assert_eq!(free_id(&dir, "20261220-120000"), "20261220-120000-2");
        // the buffer folder may be one the user points at: only seg_ and list_ files go
        for f in ["seg_20261220_120000.ts", "list_x.txt", "holiday.mp4"] {
            fs::write(dir.join(f), "x").unwrap();
        }
        let mut cfg = Config::load_default();
        cfg.buffer_dir = dir.to_string_lossy().into();
        clear_buffer(&cfg);
        assert!(dir.join("holiday.mp4").exists() && !dir.join("seg_20261220_120000.ts").exists() && !dir.join("list_x.txt").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn old_clips_folder_is_sorted_into_raw_and_val() {
        let dir = std::env::temp_dir().join(format!("kiru-move-{}", std::process::id()));
        let (old, raw, val) = (dir.join("clips"), dir.join("raw"), dir.join("Val"));
        for d in [&old, &raw, &val, &old.join("a_frames")] {
            fs::create_dir_all(d).unwrap();
        }
        for f in ["a.mp4", "a.json", "a-trim.mp4", "20261220-205205-cut.json"] {
            fs::write(old.join(f), "x").unwrap();
        }
        move_old_clips(&old, &raw, &val);
        assert!(raw.join("a.mp4").exists() && raw.join("a.json").exists() && !old.exists());
        assert!(val.join("a-trim.mp4").exists() && val.join("20261220-205205-cut.json").exists() && val.join("a_frames").is_dir());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn ids_cannot_escape_the_clips_folder() {
        let cfg = Config::load().unwrap();
        assert!(clip_file(&cfg, "..\\..\\evil").is_err());
        assert!(clip_file(&cfg, "a/b").is_err());
        assert!(clip_file(&cfg, "").is_err());
    }
}
