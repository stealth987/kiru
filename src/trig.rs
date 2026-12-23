//! Auto-clip triggers: watch a small screen region and fire when it looks like a saved template
//! (say the word "ELIMINATED"). The region is the template's exact size, so matching is one
//! normalized correlation per frame, a few thousand multiplies at 6 fps.
use crate::{config::Config, daemon, rec};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fs,
    io::Read,
    path::Path,
    process::{Command, Stdio},
    sync::mpsc::Sender,
    thread::sleep,
    time::Duration,
};

#[derive(Serialize, Deserialize, Clone)]
pub struct Trigger {
    pub enabled: bool,
    pub region: [u32; 4], // x, y, width, height in screen pixels
    pub threshold: f64,   // 0.0..1.0, how close the pixels must look to the template
    pub pre: u32,         // seconds before the banner to keep
    pub post: u32,        // seconds after it
    pub cooldown: u32,    // seconds to ignore the banner after a save
    pub fps: u32,         // how often to look
}

pub struct Hit {
    pub name: String,
    pub pre: u32,
    pub post: u32,
    pub cooldown: u32,
}

fn name_ok(n: &str) -> Result<(), String> {
    if !n.is_empty() && n.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        Ok(())
    } else {
        Err(format!("bad trigger name '{n}' (letters, digits, - and _ only)"))
    }
}

pub fn load(cfg: &Config, name: &str) -> Result<Trigger, String> {
    name_ok(name)?;
    let p = cfg.triggers().join(format!("{name}.toml"));
    let text = fs::read_to_string(&p).map_err(|_| format!("no trigger '{name}' (try: kiru-cli trigger list)"))?;
    toml::from_str(&text).map_err(|e| format!("{}: {e}", p.display()))
}

pub fn save_trigger(cfg: &Config, name: &str, t: &Trigger) -> Result<(), String> {
    name_ok(name)?;
    fs::create_dir_all(cfg.triggers()).map_err(|e| e.to_string())?;
    fs::write(cfg.triggers().join(format!("{name}.toml")), toml::to_string(t).unwrap()).map_err(|e| e.to_string())
}

pub fn load_all(cfg: &Config) -> Vec<(String, Trigger)> {
    let mut v: Vec<_> = fs::read_dir(cfg.triggers())
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x == "toml"))
        .filter_map(|e| {
            let name = e.path().file_stem()?.to_string_lossy().to_string();
            Some((name.clone(), load(cfg, &name).ok()?))
        })
        .collect();
    v.sort_by(|a, b| a.0.cmp(&b.0));
    v
}

pub fn list(cfg: &Config) -> Vec<Value> {
    load_all(cfg).into_iter().map(|(n, t)| json!({ "name": n, "trigger": t })).collect()
}

/// Binary PGM (P5) is what ffmpeg writes for a gray frame, and about the simplest image format there is.
pub fn parse_pgm(b: &[u8]) -> Option<(usize, usize, &[u8])> {
    if !b.starts_with(b"P5") {
        return None;
    }
    let (mut i, mut n) = (2, [0usize; 3]);
    for v in n.iter_mut() {
        while b.get(i)?.is_ascii_whitespace() {
            i += 1;
        }
        let s = i;
        while b.get(i)?.is_ascii_digit() {
            i += 1;
        }
        *v = std::str::from_utf8(&b[s..i]).ok()?.parse().ok()?;
    }
    let d = b.get(i + 1..i + 1 + n[0] * n[1])?;
    Some((n[0], n[1], d))
}

fn template(cfg: &Config, name: &str, t: &Trigger) -> Result<Vec<u8>, String> {
    let bytes = fs::read(cfg.triggers().join(format!("{name}.pgm"))).map_err(|_| format!("trigger '{name}' has no template image; run: kiru-cli trigger learn {name}"))?;
    let (w, h, d) = parse_pgm(&bytes).ok_or("template is not a valid .pgm")?;
    if (w as u32, h as u32) != (t.region[2], t.region[3]) {
        return Err(format!("template is {w}x{h} but region is {}x{}; re-learn it", t.region[2], t.region[3]));
    }
    Ok(d.to_vec())
}

/// Zero-mean normalized cross-correlation: 1.0 identical, 0 unrelated, -1 inverted.
/// Zero-mean so a bright background alone doesn't score high.
pub fn zncc(a: &[u8], b: &[u8]) -> f32 {
    let n = a.len().min(b.len()) as f32;
    if n == 0.0 {
        return 0.0;
    }
    let mean = |s: &[u8]| s.iter().map(|&x| x as f32).sum::<f32>() / n;
    let (ma, mb) = (mean(a), mean(b));
    let (mut num, mut da, mut db) = (0.0f32, 0.0f32, 0.0f32);
    for (&x, &y) in a.iter().zip(b) {
        let (x, y) = (x as f32 - ma, y as f32 - mb);
        num += x * y;
        da += x * x;
        db += y * y;
    }
    let d = (da * db).sqrt();
    if d < 1e-3 { 0.0 } else { num / d }
}

/// Live screen region as raw gray frames. ddagrab crops on the GPU, so only the small region is copied back.
fn live(cfg: &Config, r: [u32; 4], fps: u32) -> Command {
    let mut c = rec::ff(cfg);
    c.args(["-f", "lavfi", "-i"]).arg(format!(
        "ddagrab=output_idx={}:framerate={fps}:offset_x={}:offset_y={}:video_size={}x{}",
        cfg.monitor, r[0], r[1], r[2], r[3]
    ));
    c.args(["-vf", "hwdownload,format=bgra,format=gray"]);
    c
}

/// The same region out of a saved clip, for learning from and scoring against.
fn from_clip(cfg: &Config, clip: &Path, r: [u32; 4], fps: Option<u32>, at: Option<f64>) -> Command {
    let mut c = rec::ff(cfg);
    if let Some(t) = at {
        c.args(["-ss", &t.to_string()]);
    }
    let rate = fps.map(|f| format!("fps={f},")).unwrap_or_default();
    // the region is in screen pixels; a clip recorded at a lower resolution is scaled back up to match
    let size = crate::sys::screen_size(cfg.monitor).map(|(w, h)| format!("scale={w}:{h},")).unwrap_or_default();
    c.arg("-i").arg(clip).args(["-vf", &format!("{rate}{size}crop={}:{}:{}:{},format=gray", r[2], r[3], r[0], r[1])]);
    c
}

fn each_frame(mut c: Command, size: usize, err: Stdio, mut f: impl FnMut(&[u8]) -> bool) -> Result<(), String> {
    let mut ch = c.args(["-f", "rawvideo", "-"]).stdout(Stdio::piped()).stderr(err).spawn().map_err(|e| format!("can't start ffmpeg: {e}"))?;
    let mut out = ch.stdout.take().unwrap();
    let mut buf = vec![0u8; size];
    while out.read_exact(&mut buf).is_ok() {
        if !f(&buf) {
            break;
        }
    }
    let _ = ch.kill();
    let _ = ch.wait();
    Ok(())
}

pub fn learn(cfg: &Config, name: &str, region: [u32; 4], clip: Option<&str>, at: f64, delay: f64) -> Result<Value, String> {
    name_ok(name)?;
    let [_, _, w, h] = region;
    if w == 0 || h == 0 || w as u64 * h as u64 > 200_000 {
        return Err("region must be x,y,w,h and small: crop just the word, not the whole banner".into());
    }
    fs::create_dir_all(cfg.triggers()).map_err(|e| e.to_string())?;
    // learn into a new file and keep it only if it passes, so a failed re-learn leaves a working trigger alone
    let tmp = cfg.triggers().join(format!("{name}.new.pgm"));
    let r = learn_into(cfg, &tmp, region, clip, at, delay);
    if r.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    r?;
    let (pgm, png) = (cfg.triggers().join(format!("{name}.pgm")), cfg.triggers().join(format!("{name}.png")));
    fs::rename(&tmp, &pgm).map_err(|e| e.to_string())?;
    let _ = rec::run_ok(rec::ff(cfg).arg("-i").arg(&pgm).args(["-update", "1"]).arg(&png)); // preview only
    let t = load(cfg, name).map(|mut t| { t.region = region; t }).unwrap_or(Trigger {
        enabled: true,
        region,
        threshold: 0.85,
        pre: 10,
        post: 3,
        cooldown: 5,
        fps: 6,
    });
    save_trigger(cfg, name, &t)?;
    Ok(json!({ "name": name, "trigger": t, "template": pgm.to_string_lossy(), "preview": png.to_string_lossy(),
               "next": "restart the recorder (kiru-cli restart) to apply; tune with: kiru-cli trigger score" }))
}

fn learn_into(cfg: &Config, pgm: &Path, region: [u32; 4], clip: Option<&str>, at: f64, delay: f64) -> Result<(), String> {
    let [_, _, w, h] = region;
    let one = ["-frames:v", "1", "-update", "1"];
    match clip {
        Some(id) => {
            let f = rec::clip_file(cfg, id)?;
            rec::run_ok(from_clip(cfg, &f, region, None, Some(at)).args(one).arg(pgm))?;
        }
        None => {
            sleep(Duration::from_secs_f64(if delay.is_finite() { delay.clamp(0.0, 60.0) } else { 3.0 })); // NaN or huge would panic or hang
            rec::run_ok(live(cfg, region, 2).args(one).arg(pgm))?;
        }
    }
    let bytes = fs::read(pgm).map_err(|e| e.to_string())?;
    let (pw, ph, data) = parse_pgm(&bytes).ok_or("ffmpeg wrote an unreadable template")?;
    if (pw as u32, ph as u32) != (w, h) {
        return Err(format!("the region doesn't fit on screen (got {pw}x{ph}, wanted {w}x{h})"));
    }
    let mean = data.iter().map(|&x| x as f32).sum::<f32>() / data.len() as f32;
    let sd = (data.iter().map(|&x| (x as f32 - mean).powi(2)).sum::<f32>() / data.len() as f32).sqrt();
    if sd < 8.0 {
        return Err("that region is flat (no text or edges in it). Check the coordinates with: kiru-cli shot".into());
    }
    Ok(())
}

/// Run the template over a saved clip and report where it matches, so the threshold can be tuned on real footage.
pub fn score(cfg: &Config, name: &str, clip: &str) -> Result<Value, String> {
    let t = load(cfg, name)?;
    let tpl = template(cfg, name, &t)?;
    let file = rec::clip_file(cfg, clip)?;
    let fps = 10;
    let (mut i, mut best, mut best_at, mut ranges) = (0u32, -1.0f64, 0.0f64, Vec::<[f64; 2]>::new());
    each_frame(from_clip(cfg, &file, t.region, Some(fps), None), tpl.len(), Stdio::null(), |f| {
        let s = zncc(f, &tpl) as f64;
        let at = i as f64 / fps as f64;
        if s > best {
            (best, best_at) = (s, at);
        }
        if s >= t.threshold {
            // join neighbouring frames into one range so the answer is "banner from 9.7 to 12.1"
            if ranges.last().is_some_and(|r| at - r[1] <= 1.5 / fps as f64) {
                ranges.last_mut().unwrap()[1] = at;
            } else if ranges.len() < 50 {
                ranges.push([at, at]);
            }
        }
        i += 1;
        true
    })?;
    if i == 0 {
        return Err("no frames read from the clip; is the region outside the video?".into());
    }
    let r1 = |x: f64| (x * 10.0).round() / 10.0;
    Ok(json!({ "frames": i, "max_score": (best * 1000.0).round() / 1000.0, "max_at": r1(best_at),
               "threshold": t.threshold,
               "matches": ranges.iter().map(|r| json!({ "from": r1(r[0]), "to": r1(r[1]) })).collect::<Vec<_>>() }))
}

/// Watch one trigger for as long as the daemon lives. Two matching frames in a row count as a hit,
/// which filters out a single frame of coincidence. A hit is sent on every matching frame so the
/// coordinator can stretch the clip while the banner stays up.
pub fn watch(cfg: Config, name: String, t: Trigger, tx: Sender<Hit>) {
    loop {
        match template(&cfg, &name, &t) {
            Err(e) => {
                daemon::log(&cfg, &format!("trigger {name}: {e}"));
                return;
            }
            Ok(tpl) => {
                let err = fs::OpenOptions::new().create(true).append(true).open(cfg.log_file()).map(Stdio::from).unwrap_or(Stdio::null());
                let mut run = 0;
                let _ = each_frame(live(&cfg, t.region, t.fps), tpl.len(), err, |f| {
                    run = if zncc(f, &tpl) as f64 >= t.threshold { run + 1 } else { 0 };
                    if run >= 2 {
                        let _ = tx.send(Hit { name: name.clone(), pre: t.pre, post: t.post, cooldown: t.cooldown });
                    }
                    true
                });
                daemon::log(&cfg, &format!("trigger {name}: watcher stopped, restarting"));
            }
        }
        sleep(Duration::from_secs(3));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn banner() -> Vec<u8> {
        (0..600u32).map(|i| if (i / 7) % 3 == 0 { 230 } else { 20 }).collect()
    }

    #[test]
    fn zncc_scores_the_right_things() {
        let a = banner();
        assert!(zncc(&a, &a) > 0.999);
        let inverted: Vec<u8> = a.iter().map(|&x| 255 - x).collect();
        assert!(zncc(&a, &inverted) < -0.99);
        // same pattern, brighter and lower contrast: still a match
        let dim: Vec<u8> = a.iter().map(|&x| 100 + x / 4).collect();
        assert!(zncc(&a, &dim) > 0.99);
        // unrelated noise does not match
        let mut s = 12345u32;
        let noise: Vec<u8> = (0..600).map(|_| { s = s.wrapping_mul(1664525).wrapping_add(1013904223); (s >> 24) as u8 }).collect();
        assert!(zncc(&a, &noise).abs() < 0.3);
        // a flat bright screen must not match, however bright
        assert_eq!(zncc(&a, &vec![255u8; 600]), 0.0);
    }

    #[test]
    fn pgm_header_parses() {
        let mut b = b"P5\n3 2\n255\n".to_vec();
        b.extend_from_slice(&[1, 2, 3, 4, 5, 6]);
        let (w, h, d) = parse_pgm(&b).unwrap();
        assert_eq!((w, h, d), (3, 2, &[1u8, 2, 3, 4, 5, 6][..]));
        assert!(parse_pgm(b"P6\n1 1\n255\nabc").is_none());
        assert!(parse_pgm(b"P5\n3 2\n255\n12").is_none()); // short data
    }
}
