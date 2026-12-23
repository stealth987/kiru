<img src="assets/kiru.png" width="96" alt="Kiru's logo: a white ring sliced in two around a blue dot">

# Kiru

Kiru (say "KEE-roo") is a screen clipper for Windows games. It keeps the last 4 minutes of your screen and sound in the background, and when something good happens you press F9 to save it as a video. It can also cut your clips down to the good parts and join them into a montage.

The name is Japanese: 切る (*kiru*) means "to cut", and キル (*kiru*) is what players there call a kill.

There is no account and nothing is uploaded. Every clip is a normal MP4 in a folder on your PC.

## What you need

- Windows 10 or 11, 64-bit. Recording Discord on its own track needs Windows 11 (or build 20348 and up).
- An NVIDIA graphics card. AMD and Intel cards need two settings changed, and nobody has tried it yet (see [below](#amd-and-intel-cards)).
- About 1 GB of disk space, plus your clips.

**You don't need any AI to use Kiru.** Clipping, screenshots, full recordings, the player and the settings all work without it, and so does finding your kills in THE FINALS. The local AI is an extra with much bigger requirements. It has [its own section](#optional-the-local-ai-qwen-4).

## Install

1. Get the files. Either run

       git clone https://github.com/stealth987/kiru

   or press the green **Code** button on GitHub, choose **Download ZIP** and extract it. Put the folder somewhere it can stay.
2. Double-click `setup.cmd` in that folder. It downloads `Kiru.exe` and [ffmpeg](https://ffmpeg.org), and installs two Python packages into the folder. It also adds Kiru to the Start menu. If you don't have Python it offers to install it.
3. Double-click `Kiru.exe`. Its window opens and it is recording. Closing the window doesn't stop it: Kiru stays by the clock as a small icon. To stop it, right-click the icon and choose Quit Kiru.

Windows may warn you about `setup.cmd` or `Kiru.exe`, because they aren't signed. Choose More info, then Run anyway. If you would rather not run a downloaded exe, install [Rust](https://rustup.rs) and run `setup.cmd -Build`, which builds it from the source here.

To update, quit Kiru, run `git pull` (or download the ZIP again over the old files) and run `setup.cmd` again. To uninstall, quit Kiru, delete the folder and remove Kiru from the Start menu. Your clips are in `C:\Users\<you>\Kiru`, so they stay until you delete that one too.

## Use

| Key | What it does |
| --- | --- |
| F9 | Save the last 30 seconds |
| F10 | Take a screenshot |
| F11 | Start a full recording, and press again to stop it |
| Ctrl+F9 | Bookmark this moment in a full recording |

Double-click the icon by the clock, or `Kiru.exe`, to get the window back. It has two tabs, Clips and Settings. In Settings you can change the keys, the clip length (up to 4 minutes), the microphone, the resolution and the frame rate.

There are two styles to pick from in Settings, Black and blue and Cassette (after 1970s and 80s tape decks). You can change the colors and fonts of either one, and put them back.

Click a clip to play it, and click the video to pause. Bookmarks hang over the timeline as ribbons: click one to go there, or press B to add one while you watch. The three buttons under the video work on that clip, or on every clip whose circle you tick:

- **Edit down** cuts it to its good parts.
- **Clip** saves each good moment as a short clip of its own.
- **Montage** joins the best moments into one video, 3 minutes at most.

They never change the original clips. What counts as a good part depends on the game:

| | Without the AI | With the AI |
| --- | --- | --- |
| THE FINALS | Your kills, read off the screen | Your kills, plus other fun moments |
| Other games | Nothing is found | Fun moments the AI picks |

The status line calls the AI "Val". That's just its name.

**Your microphone is recorded whenever Kiru runs**, into the 4-minute buffer that keeps overwriting itself. To turn it off, open `config.toml` in `C:\Users\<you>\Kiru`, set `mic = false` and restart Kiru.

## Optional: the local AI (Qwen 4)

This part is only for finding moments that aren't THE FINALS kills. It runs [Qwen 4](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF) (35B-A3B, the UD-IQ4_XS version) on your own PC with [llama.cpp](https://github.com/ggml-org/llama.cpp). Your clips aren't sent anywhere.

It is a big model, and your PC should be close to the one it was set up on:

| | Tested on |
| --- | --- |
| Graphics card | NVIDIA RTX 4070 SUPER, 12 GB |
| Memory | 32 GB |
| Processor | Ryzen 7 7700X, 8 cores |
| Free disk space | 50 GB (the download is about 44 GB) |
| NVIDIA driver | 610.88 |

With less than 12 GB on the card or 32 GB of memory it will probably be very slow or not start.

Run `setup-ai.cmd` to install it. It shows what your PC has and asks before it downloads anything. If the download gets cut off, run it again and it carries on. After that Kiru starts the AI by itself when a clip needs it, which takes about a minute. It then takes about 15 seconds for each stretch it looks at.

The AI stays open in a minimized window afterwards, and it uses nearly all of the card's memory. Close that window before you play. If it runs out of graphics memory while starting, lower `--moe-cache-mib` in `ai\start-ai.cmd`.

If you already run a model of your own, set `ai` in `config.toml` to the script that starts it. It has to be a llama.cpp server on port 8080 that can see images.

## How it works

`Kiru.exe` is a small Rust program (under 1 MB). It does four things:

1. **Records.** It starts ffmpeg, which copies the screen on the graphics card and encodes it there, so it costs the game very little. The video goes into `buffer\` as 2-second pieces, and pieces older than 4 minutes are deleted.
2. **Listens to the sound.** Windows can capture one program at a time, so your game, Discord and your microphone each get their own track. Kiru hands them to ffmpeg on one clock, which keeps them in step with the picture.
3. **Saves clips.** When you press F9 it joins the last pieces into an MP4. Nothing is encoded again, so it is quick and there is no quality loss. That is also why a clip can start up to 2 seconds early.
4. **Watches the keys**, and shows the tray icon.

The window is `kiru_app.py`, written in Python with Qt. Without Python, Kiru opens simpler built-in windows instead.

`clip_time.py` does the cutting. In THE FINALS it reads the yellow "ELIMINATION" line 10 times a second to find your kills, and the ammo counter to find where each fight began. It then puts the shots in an order that hides the cuts, so one fast turn runs into another, or one explosion into the next. A part with no kill in it goes to the AI as 8 pictures, if you have the AI. If not, that part is left out.

There is also a command line, `kiru-cli.exe`, which prints JSON and can run as an MCP server, so an AI agent can use Kiru too. [docs/details.md](docs/details.md) covers that, the settings file, the audio tracks, auto-clipping when a banner appears, and the known limits.

## AMD and Intel cards

Start `Kiru.exe` once. It will say it can't start, but it makes the settings file. Open `C:\Users\<you>\Kiru\config.toml` and change these two lines:

    encoder = "h264_amf"      # AMD. For Intel use "h264_qsv"
    encoder_args = []

This is untested. If you try it, please open an issue and say how it went.

## Known limits

- THE FINALS changes its screen now and then. The kill reading was made in December 2026 with the default HUD size, and an update could stop it from finding kills.
- It records borderless and windowed games. Exclusive fullscreen hasn't been tested.
- It captures the screen the way OBS does and never touches the game itself. Check your game's anti-cheat rules before you rely on it in ranked matches.

## Other people's work in here

[ffmpeg](https://ffmpeg.org) does the video work (GPL, the [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) build, downloaded by setup). `rnnoise.rnnn` is the noise model from RNNoise, with its [license](assets/rnnoise-LICENSE.txt). Qwen 4 is Apache 2.0, and the version used here was made by Unsloth.
