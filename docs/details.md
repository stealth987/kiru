# Kiru in detail

The [README](../README.md) covers installing and everyday use. This is the rest: every setting, the command line, the audio tracks, auto-clipping, use by AI agents, and what has and hasn't been tested.

Measured on an RTX 4070 SUPER at 2560x1440, 60 fps and 12 Mbps, with system audio: ffmpeg uses about 2% of one CPU core and 123 MB of RAM, Kiru itself about 0.5% and 12 MB.

## The programs

`Kiru.exe` records in the background, puts an icon in the tray, and has no console window. Right-click the icon for View clips, Edit clips, Settings, Open clips folder and Quit. Starting `Kiru.exe` opens the Kiru window, or a built-in one if Python wasn't installed. Closing the window leaves Kiru recording in the tray, and double-clicking the icon brings the window back. `Kiru.exe tray` starts recording without the window. Quit Kiru stops both.

Kiru looks for `ffmpeg.exe` next to itself before PATH. On start it test-encodes one frame and shows a message if the encoder doesn't work (no NVIDIA card, say).

To build from source: `cargo build --release` with a stable Rust, or `setup.cmd -Build`, which also puts the two programs in place. `make_icon.py` draws the logo; build again after changing it.

### Settings

The Kiru window and the built-in Settings window have the same settings:

- Clip: saves the last N seconds (5 to 240, default 30).
- Microphone: Windows default, or any microphone Windows lists. Changing it takes effect within a few seconds, with no restart. If the chosen one is unplugged, Kiru uses the Windows default until it is back. `mic = false` in config.toml still turns the mic off.
- Resolution (Native, 1440p, 1080p, 720p) and Frame rate (30, 60, 120). Native copies the screen straight to the graphics card's encoder. A lower resolution is scaled on the graphics card too (ffmpeg's gfxcapture), and it measured about 8% of one core at 720p and 10% at 1080p on a 1440p screen, with the encoder at 5% and 12%. Native 1440p60 measured 10% of a core and 18% on the encoder. The bitrate in config.toml (24 Mbps) is for 1440p at 60 fps and scales with the pixels and frames, so 1080p60 gets 13.5 Mbps. It used to be 12 Mbps, which left dark, busy scenes like foliage blocky: re-encoding a real THE FINALS clip scored 85 on VMAF at the old rate and 97 at the new one. A change restarts the recorder for a few seconds and empties the buffer; during a full recording it waits until the recording stops.
- Screenshot: a PNG into `shots\`.
- Bookmark (default Ctrl+F9): during a full recording, marks the moment. The marks are saved with the clip as `bookmarks`, in seconds from its start, and show as ribbons on the timeline. With no recording running it does nothing and says so.
- Full record: press once to start, again to stop. Everything in between is saved as one clip, with the same audio tracks. It costs no extra CPU, only disk, and the 4-minute limit does not apply.

Each action takes as many keybinds as you like (defaults F9, F10, F11, Ctrl+F9). Click Add keybind, then press any key or combo such as `ctrl+shift+F9`, or type it in. Save applies it at once, no restart. A key works whatever else is held down: with F8 on Clip, Shift+F8 or Ctrl+F8 clips too, unless that exact combination is another action's keybind (Ctrl+F9 stays Bookmark). So other programs don't get those combinations while Kiru runs. The Windows key is the exception, and Alt+F4, Alt+Tab and Alt+Space are left to Windows. A key another program already owns is marked "taken by another program". Esc cancels a capture. The choices are in `app.toml` in the Kiru folder if you would rather edit text.

### Viewing and editing clips

View clips (tray menu, or `Kiru.exe clips`) opens a plain player: the list of clips on the left, the video, a seek bar with a tick for each bookmark, Play/Pause, a frame step button, and a speed box (0.25x, 0.5x, 1x, 2x). It uses the player built into Windows, so it adds nothing to the download and nothing runs unless the window is open (it measured 89 MB while open). It plays the first audio track, the mix. On a Windows N edition without the Media Feature Pack it will say the clip can't be played.

Edit clips (tray menu, the button in the viewer, or `Kiru.exe edit`) makes a new FilmCraft project in `edit\` holding the newest 300 clips and opens it in FilmCraft. Each click makes a new project, so it never overwrites one you are working in. If FilmCraft is already open it says so and stops, because two windows on one project can overwrite each other's edits. FilmCraft is looked for in `C:\Program Files\FilmCraft`; set `filmcraft_dir` in config.toml if it lives elsewhere.

### Clip Time, the cutting script

`clip_time.py` is behind the three buttons in the Kiru window. Run on its own, it goes through the clips it hasn't done yet, joins the good parts into one video in `Val\`, and opens it. To get that as a Clip Time button in the tray menu, set `clip_time` in `config.toml` to the full path of `Clip Time.cmd`.

In THE FINALS it finds your kills by reading the yellow "ELIMINATION +250" line on the HUD, 10 times a second. Each kill is kept from 3 seconds before to 1.5 seconds after, and kills close together stay in one shot. It also reads the ammo counter, so if you fired, chased and fired again, the shot starts 1 second before the first of those bursts. Bursts belong together when the gap between them is 5 seconds or less, and a chase goes back 15 seconds at most. Using a gadget can count as a burst. A shot stops before the death camera. Assists don't count. If you pressed the clip key twice and two clips overlap, their sound is used to line them up, and each kill is shown once.

Then it hides the cuts where it can. If one shot can end in a fast turn and another can start in a fast turn the same way, they are joined mid-turn with a short sideways smear. If one ends with the screen covered by a blast or a splash and another starts covered in about the same color, one fades into the other. If you throw a Vanishing Bomb near the end of one shot and near the start of another, it goes from splash to splash; it sees the throw because the bomb's icon goes dim. A shot can start or end up to about 2 seconds away from its normal place to reach a turn or a splash (4.5 seconds at the start and 3 at the end for a bomb). Shots are reordered to make these pairs, so the video is not in time order; the ones that match nothing are plain cuts. In a test on two long recordings, 20 of 25 cuts were hidden (13 turns, 7 bombs). Climbs are not matched yet. `TURN`, `COVERED` and `FADE` at the top of the file set how fast, how covered and how long.

If the shots add up to more than 3 minutes (`MONTAGE`), only the best go in: more kills in one shot, a bomb to cut on and a chase count for it, dying right after and length count against it. The log says how many were left out. An hour of recording takes about 4 minutes.

A stretch with no kill in it goes to the local model, which looks at 8 frames and decides. So does everything from other games. If every clip has a kill, the model isn't started at all. If there is no local model, those stretches are left out and the log says so. Their clips count as done, so if you add the AI later, tick them by hand. A recording longer than 2 minutes that has kills only sends its bookmarks.

    python clip_time.py              the clips it hasn't done yet
    python clip_time.py --hours 3    the last 3 hours again, done before or not
    python clip_time.py --selftest   check the cutting logic

The HUD reading was made from 1080p clips in December 2026. One clip scaled to 720p and 1440p gave the same kills. If a game update moves or restyles that line, it will find nothing and every clip will go to the model, until `KILL_LINE` in `clip_time.py` is remade. The ammo digits (`DIGIT_SHAPES`) and the bomb icon (`BOMB`) have the same limit. A bookmark in a full recording is only sent to the model if there is no kill near it. The seconds kept around a kill are `LEAD` and `TAIL` at the top of the file.

## The command line

`kiru-cli.exe` does the same things from a terminal and prints JSON:

    kiru-cli start              start recording in the background (no tray icon)
    kiru-cli record start|stop  full recording, same as the F11 key
    kiru-cli bookmark           mark this moment in the running full recording
    kiru-cli shot               screenshot, same as F10
    kiru-cli save 90            save the last 90 seconds from a terminal
    kiru-cli save 90 --audio game,friends      main track without your mic
    kiru-cli remix <id> --audio game,me        new copy of a clip with a different mix
    kiru-cli list               saved clips, newest first
    kiru-cli trim <id> --start 12 --end 40     lossless cut into a new clip
    kiru-cli combine <id> <id>@3-9.5 <id>      join clips (or stretches of them) into one new clip
    kiru-cli frames <id> --every 2             JPEGs to look at
    kiru-cli status             is it recording, how much is buffered
    kiru-cli stop

Files live in `%USERPROFILE%\Kiru`: `config.toml`, `raw\` (what the recorder saved, an MP4 and a JSON sidecar each, never changed), `Val\` (everything made from those: cuts, trims, remixes, the frames an AI looked at, and Clip Time's log of what it kept and dropped), `buffer\`, `triggers\`, `kiru.log`, and `sound.wav` if you want your own sound for a clip, screenshot or recording instead of the Windows beep (a WAV file; `beep = false` turns sound off). Kiru was called Clipper until December 2026; if you have a `%USERPROFILE%\Clipper` folder from then, the first start renames it. Set `KIRU_HOME` to use another folder.

## Auto-clip on a banner

A trigger watches a small screen region and fires when it looks like a saved image. Matching is a single correlation per look, 6 looks a second, so it costs almost nothing.

    kiru-cli shot                                   full-screen PNG, find the word's pixel box
    kiru-cli trigger learn elim --region 930,620,540,80      learn it from the live screen (3 s delay)
    kiru-cli trigger learn elim --region 930,620,540,80 --clip <id> --at 9.7   or from a saved clip
    kiru-cli trigger score elim --clip <id>         where would it have fired? tune on real footage
    kiru-cli trigger set elim --threshold 0.9 --pre 10 --post 3
    kiru-cli trigger set elim --enabled false       the off switch
    kiru-cli restart                                triggers load when the recorder starts

Crop just the word, not the whole banner. Defaults: threshold 0.85, 10 s before, 3 s after, 5 s cooldown. Hits that land inside the same window merge into one clip, so a double kill is one clip.

## For agents

`kiru-cli mcp` is an MCP server on stdio with the same tools as the CLI (`status`, `bookmark`, `save_clip`, `remix_clip`, `list_clips`, `trim_clip`, `combine_clips`, `extract_frames`, `screenshot`, `record_start`, `record_stop`, `trigger_list`, `trigger_learn`, `trigger_set`, `trigger_score`). `extract_frames` sends up to 12 frames back as images, so a model that can see looks at them directly. To add it to Claude Code:

    claude mcp add kiru -- C:\path\to\kiru\kiru-cli.exe mcp

An agent can't watch video, so `extract_frames` gives it images and `trigger_score` tells it when a banner appears. Trims and combines never touch the originals. A combine is re-encoded on the graphics card, so every part starts on its exact frame and the joins play smoothly (copying without re-encoding froze for a moment at each join). The clips must be recorded with the same resolution and audio settings; `combine_clips` says so if they weren't.

## The Kiru window

`kiru_app.py` is one window with two tabs, Clips and Settings. `Kiru.exe` opens it when `setup.cmd` has made the `.venv` folder beside it. To use another Python, or another program altogether, set `app` in `config.toml`. Kiru adds the page to open: `clips`, `settings`, or `quit` to close.

    app = ['C:\path\to\pythonw.exe', 'C:\path\to\kiru\kiru_app.py']

Clips made with the Clip button are cut without re-encoding, so they can start up to 2 seconds early.

The three buttons run `clip_time.py` (`--do edit`, `clip` or `montage`, with `--clips id,id`) and save to `Val\`. Clips you ticked yourself still count as new for the next Clip Time. Cancel stops the job and deletes the half-made file.

Space plays and pauses, up and down change the clip, left and right jump 5 seconds, B adds a bookmark or takes yours away. With the timeline selected (Tab), Shift+left and right go to the bookmark before and after. Bookmarks added here are kept in `marks.json`, so the clip's own files stay as they were.

The styles are in `style.py`, one entry each in `STYLES`. What you change in Settings is kept in `style.json`. Settings save by themselves, through `kiru-cli settings '<json>'`. The small pictures are kept in `thumbs\` and can be deleted. `python kiru_app.py --selftest` checks the logic.

## Config

`config.toml` is created on first run with every option commented. Keybinds and the clip length are not here, they live in `app.toml` (use the Settings window). The ones you will touch: `bitrate`, `monitor`, `buffer_seconds`, `buffer_dir` (point it at a RAM disk to spare the SSD), `filmcraft_dir`, `audio`, `mic`, `chat_app`, `clip_audio`, `clip_stems`, `mic_denoise` and `sync_ms`.

`mic_denoise` (on by default) runs the mic through RNNoise (ffmpeg's `arnndn`, with `rnnoise.rnnn` beside the exe) before it goes into a clip's main track; the separate "me" track is kept as recorded. On a real clip it took the typing down 17 dB and left the voice within half a dB.

## Audio tracks

Kiru records three sources as separate tracks, with no virtual cable:

- **game**: everything you hear except the chat app (Windows can capture "all but this program")
- **friends**: the chat app only, so your friends' voices
- **me**: your microphone

Every clip has a main track, the first one, mixed from the sources in `clip_audio` (all three by default). That is the track a player, Discord or YouTube plays. With `clip_stems = true` the clip also carries game, friends and me as their own tracks, which an editor shows separately and VLC lets you switch between. They cost about 130 KB per minute each. `kiru-cli remix <id> --audio game,friends` builds a new copy with a different main track from those, so you can decide after the fact whether your friends or your voice go in. A hotkey or trigger clip uses the config defaults.

How it works: Windows loopback captures what a program or device plays (ffmpeg can't), and Kiru pipes it to ffmpeg as six raw channels on one clock. Loopback sends nothing while the PC is silent, so the clock fills silence and keeps sound and picture in step.

## Limits

- **Your microphone is always listening while Kiru records**, into the rolling buffer only. Segments are plain files in `buffer\` until they are overwritten. Set `mic = false` to never open it (the "me" track is then silent).
- **Discord has to be recognised by its process name.** `chat_app = "Discord.exe"` covers the normal app. Vesktop, a browser tab or a phone call would need their own name, or sit in the game track. Discord can start or quit while recording: Kiru notices within 3 seconds.
- **Per-app capture needs Windows 10 build 20348 or newer**. It was tested with a stand-in app (ffplay) in the "friends" role, not with Discord making sound.
- **Sync is within about 40 ms, by calibration.** Measured against a flash-and-beep video that is in sync at the source: three fresh recorder starts gave game sound 28 to 38 ms after the picture. `sync_ms` (160) is the correction. Raise it if sound lands late on your setup, lower it if early. The mic and friends tracks use the same clock but were not measured separately.
- Records borderless and windowed games. Exclusive fullscreen is untested.
- A clip can start up to 2 seconds earlier than you asked, never later. Trims snap to the keyframe before the start.
- A trigger's region and template belong to one resolution and HUD scale. Change either and learn it again.
- A keybind needs a free key combination. If another program holds it, the log says so, Settings marks it, and the rest keep working. Esc can't be chosen as a key.
- If Kiru closes in the middle of a full recording, the recording is saved the next time Kiru starts. If the pieces can't be joined, they go to an `unsaved-...` folder in `buffer\` and the log says so. Keys on a numpad or media keys beyond the list in `keys.rs` can't be chosen.
- Only NVIDIA was tried. AMD and Intel need `encoder` and `encoder_args` changed in config.toml, untested. The exe is unsigned, so Windows SmartScreen warns on first run.
- `setup.cmd` fetches the "essentials" GPL build of ffmpeg 9.0.2 from gyan.dev. The recorder was developed with the "full" build of the same version. Set `ffmpeg = "..."` in config.toml to use another one for recording; the cutting script always uses the one beside `Kiru.exe`.
- Read-only screen capture, the same as OBS display capture. Check a game's anti-cheat policy before relying on it in ranked play.
