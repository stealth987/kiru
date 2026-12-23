"""Checks a fresh copy after setup.cmd, without a graphics card or the AI: python tests\\fresh_install.py
Makes a clip with a kill banner drawn on it in a throwaway folder, then does what the app's three buttons do to it."""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
if os.path.normcase(sys.executable) != os.path.normcase(PY):  # needs the packages setup.cmd installed
    sys.exit(subprocess.run([PY, os.path.abspath(__file__)]).returncode)

with tempfile.TemporaryDirectory() as home:
    os.environ["KIRU_HOME"] = home  # before clip_time, which reads it
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, ROOT)
    import numpy as np
    import clip_time as ct

    def run(*args):
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, f"{args}\n{r.stdout}\n{r.stderr}"
        return r.stdout

    filters = run(ct.FFMPEG, "-hide_banner", "-filters")
    for need in ("ddagrab", "gfxcapture", "arnndn", "xfade", "acrossfade", "amix", "gblur"):
        assert f" {need} " in filters, f"this ffmpeg has no {need}"
    assert "h264_nvenc" in run(ct.FFMPEG, "-hide_banner", "-encoders")

    with open(os.path.join(home, "config.toml"), "w") as f:
        f.write('encoder = "libx264"\nencoder_args = ["-preset", "ultrafast"]\n')
    assert ct.cli("status")["running"] is False
    os.makedirs(os.path.join(home, "raw"))

    def clip(i, kill_at):
        """12 s of moving picture and sound, with THE FINALS' kill line on screen for a second."""
        file = os.path.join(home, "raw", i + ".mp4")
        banner = np.zeros((1080, 1920, 4), np.uint8)
        x, y = ct.BANNER[0] + 200, ct.BANNER[1] + 72
        banner[y:y + 21, x:x + 109][ct.KILL_LINE > 0] = (255, 220, 40, 255)
        banner[y - 45:y - 20, x:x + 109] = (220, 30, 50, 255)  # the victim's name, in red
        subprocess.run([ct.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=60:d=12", "-f", "lavfi", "-i", f"anoisesrc=d=12:a=0.1:seed={kill_at}",
                        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "1920x1080", "-i", "-", "-filter_complex",
                        # a dark box behind it, so the moving test picture doesn't get in the way
                        f"[0]drawbox=0:600:1920:480:black:fill[b];[b][2]overlay=enable='between(t,{kill_at},{kill_at + 1})'[v]", "-map", "[v]", "-map", "1",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2", file],
                       input=banner.tobytes(), check=True)
        with open(file[:-4] + ".json", "w") as f:
            json.dump({"id": i, "file": "X:\\moved\\since.mp4", "created": "2026-12-22T20:00:00", "duration": 12.0, "reason": "hotkey"}, f)

    clip("20261222-200000", 5)
    clip("20261222-200100", 7)
    clip("20261222-200200", 99)  # no kill in this one
    assert [m["file"] for m in ct.cli("list")][0] == os.path.join(home, "raw", "20261222-200200.mp4")  # where it is, not where it was

    def job(do, *ids):
        return run(PY, "-u", os.path.join(ROOT, "clip_time.py"), "--quiet", "--do", do, *(["--clips", ",".join(ids)] if ids else []))

    out = job("edit", "20261222-200000")
    assert "Made " in out, out
    out = job("clip", "20261222-200000", "20261222-200100")
    assert out.count("Made ") == 2, out
    out = job("montage")
    assert "from 2 shots" in out and "No local AI here, so 1 " in out, out
    made = [m for m in ct.cli("list") if m["reason"] in ("combine", "trim")]
    assert len(made) == 4 and all(os.path.getsize(m["file"]) > 10000 and m["duration"] > 3 for m in made), made
    print("cutting works:", [(m["reason"], m["duration"]) for m in made])

    from PySide6.QtWidgets import QApplication
    import kiru_app
    app = QApplication([])
    win = kiru_app.Window()
    assert win.windowTitle() == "Kiru" and len(ct.cli("settings")["settings"]) > 3
    win.clips.refresh()
    assert len(win.clips.rows) == 7, len(win.clips.rows)
    print("the app lists", len(win.clips.rows), "clips")
    print("fresh install ok")
    sys.stdout.flush()
    win.clips.pool.waitForDone(20000)
    del win
