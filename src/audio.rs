//! Audio for the recording, as three separate lanes on one clock:
//!   game    everything you hear except the chat app
//!   friends the chat app only (Discord), captured per process, no virtual cable needed
//!   me      your microphone
//! Each lane has its own thread that fills a queue. One writer takes a fixed slice of time from all
//! three queues on a wall clock, interleaves them as 6 channels of raw 48 kHz float and pipes them
//! to ffmpeg, which splits them back into three tracks. Because the writer owns the clock, silence
//! (WASAPI sends nothing while quiet) and a lane that is missing simply come out as zeros.
use crate::{config::Config, daemon, keys, sys};
use std::{
    collections::VecDeque,
    error::Error,
    io::Write,
    process::ChildStdin,
    sync::{
        atomic::{AtomicBool, Ordering::Relaxed},
        Arc, Mutex,
    },
    thread::{self, sleep},
    time::{Duration, Instant},
};
use wasapi::{initialize_mta, AudioClient, DeviceEnumerator, DeviceState, Direction, SampleType, StreamMode, WaveFormat};

pub const RATE: usize = 48_000;
const LAG: f64 = 0.04; // the writer trails the clock by this much so slow packets still make it in

type Res<T> = Result<T, Box<dyn Error>>;
type Lane = Arc<Mutex<VecDeque<f32>>>; // interleaved stereo samples

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Game,
    Chat,
    Mic,
}

/// What a lane is listening to right now. A change means: close and reopen.
#[derive(PartialEq)]
enum Source {
    Nothing,
    Process(u32, bool), // pid, include its child processes (false = everything except it)
    Output(String),     // default speakers/headphones, by id
    Input(String),      // default microphone, by id
}

fn source(kind: Kind, cfg: &Config) -> Source {
    let chat_pid = (!cfg.chat_app.is_empty()).then(|| sys::find_root_pid(&cfg.chat_app)).flatten();
    let default_id = |d: Direction| {
        DeviceEnumerator::new().and_then(|e| e.get_default_device(d)).and_then(|d| d.get_id()).unwrap_or_default()
    };
    match kind {
        Kind::Game => match chat_pid {
            Some(pid) => Source::Process(pid, false),
            None => Source::Output(default_id(Direction::Render)),
        },
        Kind::Chat => chat_pid.map_or(Source::Nothing, |pid| Source::Process(pid, true)),
        Kind::Mic => {
            // the Settings window picks one; if it is unplugged or gone, use the Windows default instead
            let want = keys::load().mic_device;
            let usable = !want.is_empty()
                && DeviceEnumerator::new().and_then(|e| e.get_device(&want)).and_then(|d| d.get_state()).is_ok_and(|s| matches!(s, DeviceState::Active));
            Source::Input(if usable { want } else { default_id(Direction::Capture) })
        }
    }
}

/// The active microphones as (id, name), for the Settings window. COM sets its mode once per thread, so this runs on its own.
pub fn mics() -> Vec<(String, String)> {
    thread::spawn(|| {
        let _ = initialize_mta();
        let Ok(devs) = DeviceEnumerator::new().and_then(|e| e.get_device_collection(Direction::Capture)) else { return vec![] };
        (0..devs.get_nbr_devices().unwrap_or(0))
            .filter_map(|i| devs.get_device_at_index(i).ok())
            .filter_map(|d| Some((d.get_id().ok()?, d.get_friendlyname().ok()?)))
            .collect()
    })
    .join()
    .unwrap_or_default()
}

fn capture(src: &Source, q: &Lane, stop: &AtomicBool, recheck: impl Fn() -> Source) -> Res<()> {
    let fmt = WaveFormat::new(32, 32, SampleType::Float, RATE, 2, None);
    let (mut client, period) = match src {
        Source::Process(pid, tree) => (AudioClient::new_application_loopback_client(*pid, *tree)?, 0),
        Source::Output(id) | Source::Input(id) => {
            let dir = if matches!(src, Source::Output(_)) { Direction::Render } else { Direction::Capture };
            let e = DeviceEnumerator::new()?;
            let dev = if id.is_empty() { e.get_default_device(dir)? } else { e.get_device(id)? };
            // 100 ms of room: the device period (a few ms) overflows, and clicks, whenever this thread is late
            (dev.get_iaudioclient()?, 1_000_000)
        }
        Source::Nothing => return Ok(()),
    };
    // an output device opened for Capture is a loopback of what it plays
    client.initialize_client(&fmt, Direction::Capture, StreamMode::EventsShared { autoconvert: true, buffer_duration_hns: period }, None)?;
    let event = client.set_get_eventhandle()?;
    let cap = client.get_audiocaptureclient()?;
    client.start_stream()?;

    let (mut bytes, mut checked) = (VecDeque::<u8>::new(), Instant::now());
    while !stop.load(Relaxed) {
        let _ = event.wait_for_event(20); // times out while silent, which is fine
        while cap.get_next_packet_size()?.unwrap_or(0) > 0 {
            cap.read_from_device_to_deque(&mut bytes)?;
        }
        if !bytes.is_empty() {
            let mut q = q.lock().unwrap();
            q.extend(bytes.make_contiguous().as_chunks::<4>().0.iter().map(|b| f32::from_le_bytes(*b)));
            bytes.clear();
            if q.len() > RATE * 2 {
                let extra = q.len() - RATE * 2;
                q.drain(..extra); // the writer is stuck on ffmpeg: keep the newest second, not all of it
            }
        }
        if checked.elapsed() > Duration::from_secs(3) {
            checked = Instant::now();
            if recheck() != *src {
                return Ok(()); // Discord started or quit, or the output device changed
            }
        }
    }
    Ok(())
}

fn lane_thread(kind: Kind, cfg: Config, q: Lane, stop: Arc<AtomicBool>) {
    let _ = initialize_mta();
    let mut last_err = String::new();
    while !stop.load(Relaxed) {
        let src = source(kind, &cfg);
        let c = cfg.clone();
        let result = if src == Source::Nothing { Ok(()) } else { capture(&src, &q, &stop, move || source(kind, &c)) };
        match result {
            Ok(()) => {
                last_err.clear();
                if src != Source::Nothing {
                    continue; // the source changed (Discord opened, new headphones): switch at once, or the track gets a hole
                }
            }
            Err(e) if e.to_string() != last_err => {
                last_err = e.to_string();
                let name = ["game", "friends", "me"][kind as usize];
                daemon::log(&cfg, &format!("audio lane '{name}': {e}; retrying (the track stays silent meanwhile)"));
            }
            _ => {}
        }
        // nothing to listen to, or it failed: look again in a couple of seconds
        for _ in 0..40 {
            if stop.load(Relaxed) {
                return;
            }
            sleep(Duration::from_millis(50));
        }
    }
}

/// Take `frames` of time from every lane and interleave them: game L R, friends L R, me L R.
/// A lane that has less than that is padded with silence. One that has run far ahead
/// (its device clock is fast, or the writer stalled) is trimmed so it can't pile up.
fn mix_frames(lanes: &[Lane; 3], frames: usize) -> Vec<u8> {
    let cols: Vec<Vec<f32>> = lanes
        .iter()
        .map(|l| {
            let mut q = l.lock().unwrap();
            let take = (frames * 2).min(q.len());
            let mut v: Vec<f32> = q.drain(..take).collect();
            v.resize(frames * 2, 0.0);
            if q.len() > RATE * 2 * 3 / 10 {
                let extra = q.len() - RATE * 2 / 10;
                q.drain(..extra);
            }
            v
        })
        .collect();
    let mut out = Vec::with_capacity(frames * 24);
    for f in 0..frames {
        for c in &cols {
            out.extend_from_slice(&c[f * 2].to_le_bytes());
            out.extend_from_slice(&c[f * 2 + 1].to_le_bytes());
        }
    }
    out
}

/// Runs until ffmpeg goes away (its pipe closes), then stops the lanes.
pub fn feed(mut out: ChildStdin, cfg: Config) {
    let stop = Arc::new(AtomicBool::new(false));
    let lanes: [Lane; 3] = std::array::from_fn(|_| Arc::new(Mutex::new(VecDeque::new())));
    for (i, kind) in [Kind::Game, Kind::Chat, Kind::Mic].into_iter().enumerate() {
        let wanted = match kind {
            Kind::Game => true,
            Kind::Chat => !cfg.chat_app.is_empty(),
            Kind::Mic => cfg.mic,
        };
        if wanted {
            let (c, q, s) = (cfg.clone(), lanes[i].clone(), stop.clone());
            thread::spawn(move || lane_thread(kind, c, q, s));
        }
    }
    let (start, mut written) = (Instant::now(), 0usize);
    loop {
        sleep(Duration::from_millis(10));
        let due = ((start.elapsed().as_secs_f64() - LAG) * RATE as f64) as i64 - written as i64;
        if due < (RATE / 100) as i64 {
            continue;
        }
        let frames = (due as usize).min(RATE); // after a long stall, catch up a second at a time
        if out.write_all(&mix_frames(&lanes, frames)).is_err() {
            stop.store(true, Relaxed);
            return;
        }
        written += frames;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lanes_with(g: &[f32], c: &[f32], m: &[f32]) -> [Lane; 3] {
        [g, c, m].map(|s| Arc::new(Mutex::new(s.iter().copied().collect::<VecDeque<f32>>())))
    }

    #[test]
    fn lanes_are_interleaved_in_order_and_short_ones_padded() {
        // 2 frames wanted; game has both, friends has one, me has none
        let lanes = lanes_with(&[1.0, 2.0, 3.0, 4.0], &[5.0, 6.0], &[]);
        let bytes = mix_frames(&lanes, 2);
        let f: Vec<f32> = bytes.as_chunks::<4>().0.iter().map(|b| f32::from_le_bytes(*b)).collect();
        assert_eq!(f, [1.0, 2.0, 5.0, 6.0, 0.0, 0.0, 3.0, 4.0, 0.0, 0.0, 0.0, 0.0]);
        assert!(lanes[0].lock().unwrap().is_empty());
    }

    #[test]
    fn a_lane_that_runs_far_ahead_is_trimmed() {
        let big = vec![0.5f32; RATE * 2]; // a full second queued
        let lanes = lanes_with(&big, &[], &[]);
        mix_frames(&lanes, 480);
        assert_eq!(lanes[0].lock().unwrap().len(), RATE * 2 / 10);
    }
}
