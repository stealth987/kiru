"""Clip Time: finds the good parts of each clip from this session, joins them into one video and opens it in the viewer.

THE FINALS kills are read off the HUD (the yellow "ELIMINATION +250" line), so those cuts are exact. The ammo counter
shows when you fired, so a shot starts where the chase did. A stretch with
no kill in it, or another game, goes to the local model (Qwen 4) if there is one, which keeps the fun part.
Clips that overlap (the key pressed twice) are lined up by their sound, so nothing is shown twice.
Shots are put in the order that hides the most cuts: a fast turn into a turn the same way, or a screen covered by a
blast or a splash into one covered in the same color, or one Vanishing Bomb into another.

Every look is a fresh request with no chat history, so one clip never colours the next and a long session
can't fill the model's context. Clips are never changed; the session video is a new clip ("-cut").

    python clip_time.py              every clip Clip Time hasn't done yet (the Clip Time button runs this)
    python clip_time.py --hours 3    only clips from the last 3 hours, done before or not
    python clip_time.py --clips a,b  only these clips, done before or not (what the Kiru app's buttons use, with:)
             --do montage            the best moments of all of them in one video (what it does without --do)
             --do edit               each clip cut down to its good parts, in the order they happened
             --do clip               each good moment saved as a clip of its own
             --quiet                 don't open the viewer at the end
    python clip_time.py --selftest   checks the cut-point logic without the model
"""
import base64, json, os, subprocess, sys, time, tomllib, urllib.request, zlib
from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
CLI = os.path.join(HERE, "kiru-cli.exe")
FFMPEG = os.path.join(HERE, "ffmpeg.exe")
VIEWER = os.path.join(HERE, "Kiru.exe")


def pick_home(user):
    """Kiru was called Clipper until December 2026. That folder is used until Kiru.exe has renamed it (config.rs does the same)."""
    new, old = os.path.join(user, "Kiru"), os.path.join(user, "Clipper")
    return old if not os.path.exists(new) and os.path.exists(os.path.join(old, "config.toml")) else new


def config():
    """config.toml, or nothing if there is none yet. Some Windows editors put a mark at the start that TOML rejects."""
    try:
        with open(os.path.join(HOME, "config.toml"), encoding="utf-8-sig") as f:
            return tomllib.loads(f.read())
    except FileNotFoundError:
        return {}


HOME = os.environ.get("KIRU_HOME") or pick_home(os.environ["USERPROFILE"])
VAL = os.path.join(HOME, "Val")  # where Kiru puts everything made from the raw clips
DONE = os.path.join(VAL, "clip-time-done.json")  # ids of clips already through Clip Time
OLD_DONE = os.path.join(HOME, "clip-time-done.json")  # where it was before Val\ existed
LOG = os.path.join(VAL, "Clip Time log.txt")  # every keep and drop, so a dropped moment can be found again
SERVER = "http://127.0.0.1:8080"
FRAMES = 8          # per look; each costs the model about 2.5 s
LONG = 120          # a clip longer than this (a full recording) is looked at a minute at a time
PAD = 1.0           # seconds added either side of what the model picks, so a moment doesn't start mid-action

LEAD, TAIL = 3.0, 1.5  # seconds kept before and after a kill
CHASE = 5.0            # your shots belong to a kill if no gap between them, or before the kill, is longer than this
RUNUP = 1.0            # seconds kept before the first of those shots
LOOKBACK = 15          # seconds a chase can go back at most. Longer ones drag, and are often about somebody else
MONTAGE = 180          # seconds. With more than this to show, only the best shots go in
BOMB_REACH = 4.5, 3.0  # seconds a shot may grow at its start and end to cut on a Vanishing Bomb
JOIN = 1.5             # kill shots closer together than this become one shot
LOOKS = 10             # HUD looks per second
TURN = 1.5             # screen widths a second: a turn this fast can hide a cut
COVERED = 6.0          # a picture with less detail than this is covered by a blast or splash (normal play is 12 to 20)
FADE = 0.15            # seconds one splash takes to fade into the next

# Where the kill banner sits on a 1080p screen: x, y, width, height. Its score line is in rows 66 to 98 of that.
# shortcut: made for THE FINALS' HUD of December 2026 at its default size, remake KILL_LINE if the HUD changes
BANNER = (610, 690, 700, 120)
# The word ELIMINATION in that line, 21x109 pixels, 1 = yellow
KILL_LINE = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(
    "eNqNzbFpxDAUAFAfAqURqJWbeAWBq8AHrWI30Qp245wau8kAusZeRaBWoBHu3MitQM0ZhJ3cAIG8BV5R/AklYxGJxmaegVczZkyOuFqndb2aWM"
    "ckeBaQPMFvaplu+7Tu29w1HAhk7wSivE4X9Wi3MLRP1qtFU4/oWSdijCPZDB372hf9iXEjwysT7vScJyRiOePykEevJl3eX5lLkE4CxuXfbJa3"
    "bXm2AcuHgO8IHoylkOhlP6QKfcCs33RHbSKIU84NitYMlW7K64cai2p8L/7tBynNbIo="
)), np.uint8))[:21 * 109].reshape(21, 109).astype(np.float32)

# Below the banner in what read_hud looks at: a strip of the bottom edge (red while you are dead), then the corner with
# the ammo counter and the gadgets
DEATH = (0, 1050, 700, 20)
CORNER = (1220, 825, 700, 150)
# The counter's digits, 32x24 pixels each. 8 is left out: on screen it is too close to 0, and a wrong read only hides one shot
DIGITS = (0, 1, 2, 3, 4, 5, 6, 7, 9)
DIGIT_SHAPES = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(
    "eNp100FuhSAQBuDfunBXbiAXIXgtFuTBDXolb1KPYHcsjHRmgCe+9iVfXJgwjP+McIDDeGLKTBENLWZhyQxrYSw8McLDieTYnsSOnx2ZbCysmI"
    "FxZWrFIoJQ8Q7QHTplO0b4hvpNHRxszCSy5U3pBTgxHJgSUxv0yu+eV/hOTkK+hY4Mrf6U40eI0H+KS8eTFFc7FD2Pe8VCOg6pRSQNYK8GMW5i"
    "xVT0V82YiYE1MMTzFMJZZUJ9plqn2losgvovNYsrJGlYk5NTwuNNLq3/0KbM/edIhq7+y0A5G4flECfsg9UtMrctSomV2IPszydoIWMH18zsa2"
    "N9gP+k1+1Vd6juz5Db/n9H9RWVItDF80ewWCx/QqF9l4+rezns13AJ3fULCQPueg=="
)), np.uint8)).reshape(9, 32, 24).astype(bool)
# The Vanishing Bomb icon at half size
BOMB = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(
    "eNoBSAC3/wAAAgQADBwAEAHgIB/4QGAYgQAJjB4JMH4I+OwZ8agRgeEjAQdsB4TYPsGw+sIh6oRDqQjGpjCP/ECAAQCABADAMAD/wAAYACu2GS"
    "Y="
)), np.uint8))[:25 * 23].reshape(25, 23).astype(np.float32)

PROMPT = """You are cutting a gamer's highlight reel. These are {n} frames from one clip, {start:.1f}s to {end:.1f}s,
each labelled with its time in seconds. Decide if this stretch has a fun moment worth watching again:
kills, eliminations, clutch plays, big explosions, close calls, wins, something funny or surprising.
Walking around, menus, loading screens, waiting and spectating are not worth keeping.
Answer with JSON only, no other text:
{{"keep": true or false, "start": seconds, "end": seconds, "title": "a few words", "score": 1 to 10}}
start and end mark the fun part, between {start:.1f} and {end:.1f}."""


def cli(*args):
    out = subprocess.run([CLI, *map(str, args)], capture_output=True, text=True, encoding="utf-8").stdout
    r = json.loads(out)
    if isinstance(r, dict) and "error" in r:
        raise RuntimeError(r["error"])
    return r


def kill_line_score(yellow):
    """How well the score line reads ELIMINATION, 0 to 1. It slides sideways as it appears, so every x is tried."""
    h, w = KILL_LINE.shape
    want = KILL_LINE - KILL_LINE.mean()
    best = 0.0
    for y in range(66, 98 - h + 1):
        seen = np.lib.stride_tricks.sliding_window_view(yellow[y:y + h, 120:460], w, axis=1).transpose(1, 0, 2).reshape(-1, h * w)
        seen = seen - seen.mean(1, keepdims=True)
        size = np.sqrt((seen ** 2).sum(1) * (want ** 2).sum()) + 1e-3
        best = max(best, float((seen @ want.ravel() / size).max()))
    return best


def ammo(corner):
    """The number of rounds left on the HUD, or None if it can't be read in this look."""
    r, g, b = np.moveaxis(corner[:90, 510:680].astype(np.int16), 2, 0)
    ink = np.pad((np.minimum(np.minimum(r, g), b) > 185) | ((r > 170) & (g < 130) & (r - g > 70)), 1)  # white, red when low
    if ink.sum() > 5000:  # a bright background shines through
        return None
    wide, left, digits = ink.shape[1], ink.ravel(), []
    for p in np.flatnonzero(left):
        if not left[p]:
            continue
        left[p], todo, blob = False, [p], []
        while todo:  # everything touching this pixel is one shape
            q = todo.pop()
            blob.append(q)
            for d in (-wide - 1, -wide, -wide + 1, -1, 1, wide - 1, wide, wide + 1):
                if left[q + d]:
                    left[q + d] = False
                    todo.append(q + d)
        y, x = np.divmod(np.array(blob), wide)
        h, w = np.ptp(y) + 1, np.ptp(x) + 1
        if not (27 <= h <= 37 and 7 <= w <= 27):  # the size after the slash is smaller print
            continue
        shape = np.zeros((h, max(w, 24)), bool)
        shape[y - y.min(), x - x.min()] = True
        shape = shape[np.arange(32) * h // 32, :24]
        like = (DIGIT_SHAPES & shape).sum((1, 2)) / (DIGIT_SHAPES | shape).sum((1, 2))
        if like.max() > 0.6:
            digits.append((x.min(), y.min(), DIGITS[like.argmax()]))
    digits.sort()
    if not digits or any(b[0] - a[0] > 30 or abs(b[1] - a[1]) > 4 for a, b in zip(digits, digits[1:])):
        return None
    return int("".join(str(d) for _, _, d in digits))


def chase(looks, kill):
    """Where the fight behind a kill began, from the looks before it, as (time, corner, dead): (first shot, earliest start).
    The first shot is None if none was seen. A start can't go back past a death."""
    first, later = None, []  # later: the two reads after this one
    for t, corner, dead in reversed(looks):
        if dead:
            return first, t + 0.1
        if (first or kill) - t > CHASE + 0.2:
            break
        n = ammo(corner)
        if n is None:
            continue
        if later:
            (t1, n1), *more = later
            # fewer rounds a moment later is a shot, unless it is too many (another gun) or it goes straight back (a misread)
            if 0 < n - n1 <= 3 + 20 * (t1 - t - 0.1) and t1 - t <= 1 and (first or kill) - t1 <= CHASE \
                    and not (more and more[0][1] > n1 and more[0][0] - t1 < 0.3):
                first = t1
        later = [(t, n)] + later[:1]
    return first, 0.0


def bomb_state(corner):
    """How the Vanishing Bomb icon looks: "ready", "used" (dimmed) or None if it isn't there or is loading."""
    grey = corner[50:150, 330:640, 1].astype(np.float32).reshape(50, 2, 155, 2).mean((1, 3))[8:44]  # the icons' rows
    h, w = BOMB.shape
    seen = np.lib.stride_tricks.sliding_window_view(grey, (h, w)).reshape(-1, h * w)
    want = (BOMB - BOMB.mean()).ravel()
    seen = seen - seen.mean(1, keepdims=True)
    along = seen @ want
    like = along / (np.sqrt((seen ** 2).sum(1) * (want ** 2).sum()) + 1e-3)
    at = np.abs(like).argmax()
    if abs(like[at]) < 0.55:
        return None
    y, x = divmod(int(at), grey.shape[1] - w + 1)
    r, g, b = np.moveaxis(corner[66 + 2 * y:116 + 2 * y, 330 + 2 * x:376 + 2 * x].astype(np.int16), 2, 0)
    if ((r > 170) & (g > 120) & (b < 110)).mean() > 0.1:  # yellow rises behind the icon while it loads
        return None
    contrast = along[at] / (want ** 2).sum()  # brightness of the lines over what is behind them. Below 0 when it is in hand
    return "used" if 0 < contrast < 50 else "ready"


def read_hud(file, start=0.0, end=1e9):
    """What the HUD says happened between two times of a clip, in seconds: {"kills": [(kill, start of its shot, first shot fired)],
    "deaths": [...], "dead until": [...], "bombs": [...]}. Only your own kills: assists read ASSIST, so they don't count."""
    parts = [BANNER, DEATH, CORNER]
    crops = "".join(f"[s{i}]crop={w}:{h}:{x}:{y}[c{i}];" for i, (x, y, w, h) in enumerate(parts))
    w, h = 700, sum(p[3] for p in parts)
    began = max(0.0, start - LOOKBACK)  # a chase can begin before the stretch it ends in
    p = subprocess.Popen([FFMPEG, "-v", "error", "-ss", str(began), "-t", str(end + 1 - began), "-i", file, "-filter_complex",
                          f"[0:v]fps={LOOKS},scale=-2:1080,split=3[s0][s1][s2];{crops}[c0][c1][c2]vstack=3[v]",
                          "-map", "[v]", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], stdout=subprocess.PIPE)
    found, last, last_name, n = [], -9.0, None, 0  # found: [first seen, last seen, looks before it]
    looks, deaths, alive, bombs, ready = deque(maxlen=LOOKBACK * LOOKS), [], [], [], -9.0
    while len(raw := p.stdout.read(w * h * 3)) == w * h * 3:  # one at a time, an hour of these would fill the RAM
        t, n = round(began + n / LOOKS, 2), n + 1
        look_ = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
        edge, corner = look_[120:140].astype(np.int16), look_[140:]
        dead = ((edge[..., 0] > 170) & (edge[..., 1] < 70) & (edge[..., 2] < 110)).mean() > 0.7
        if dead and not (looks and looks[-1][2]):
            deaths.append(t)
        if looks and looks[-1][2] and not dead:
            alive.append(t)
        bomb = None if dead else bomb_state(corner)
        if bomb == "used" and t - ready <= 0.5:
            bombs.append(t)
            ready = -9.0
        elif bomb == "ready":
            ready = t
            if bombs and t - bombs[-1] < 1:  # loading takes far longer than this, so it was a misread
                bombs.pop()
        looks.append((t, corner, dead))
        r, g, b = np.moveaxis(look_[:120].astype(np.int16), 2, 0)
        yellow = ((np.minimum(r, g) - b > 90) & (g > 150)).astype(np.float32)
        if yellow[66:98].sum() < 120:
            continue
        name = ((r > 140) & (g < 70) & (b < 100))[20:62]  # the victim's name, in red: a new name is a new kill
        # over a red floor or wall the name can't be told from what is behind it, so a banner that stays up is one kill
        same = t - last <= 0.5 and (max(name.sum(), last_name.sum()) > 2500
                                    or (name & last_name).sum() > 0.45 * min(name.sum(), last_name.sum()))
        # a banner already up may read a little worse, or one kill at 720p counts as two
        if kill_line_score(yellow) < (0.5 if same else 0.62):
            continue
        if same:
            found[-1][1] = t
        else:
            found.append([t, t, *chase(looks, t)])
        last, last_name = t, name
    if p.wait() or not n:
        raise RuntimeError("ffmpeg couldn't read the clip")
    # a banner already up in the first look belongs to a kill from before the clip
    kills = [(t, max(floor, min(t - LEAD, t if first is None else first - RUNUP)), t - 1 if first is None else first)
             for t, gone, first, floor in found if gone - t >= 0.3 and t >= 0.2]
    return {"kills": [k for k in kills if start <= k[0] < end], "deaths": [t for t in deaths if start <= t < end],
            "dead until": [t for t in alive if start <= t < end], "bombs": [t for t in bombs if start <= t < end]}


def stretches(length):
    """A long recording is read in pieces of about 2 minutes, several at once."""
    n = max(1, round(length / LONG))
    return [(length * k / n, length * (k + 1) / n if k + 1 < n else 1e9) for k in range(n)]


def try_hud(job):
    try:
        return read_hud(*job)
    except Exception as e:  # one bad clip shouldn't end the session
        return e


def sound(file):
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", file, "-map", "0:a:0", "-ac", "1", "-ar", "2000", "-f", "s16le", "-"], capture_output=True).stdout
    return np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32)


def lag(a, b, guess):
    """Seconds into sound a at which sound b starts, looked for within 4 s of the guess. The guess if they don't match."""
    if not len(a) or not len(b):
        return guess
    size = len(a) + len(b)
    match = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)
    tries = np.arange(max(0, int((guess - 4) * 2000)), min(len(a) - 2000, int((guess + 4) * 2000)))
    if not len(tries):
        return guess
    at = int(tries[match[tries].argmax()])
    x, y = a[at:at + len(b)], b[:len(a) - at]
    return at / 2000 if (x @ y) > 0.5 * np.sqrt((x @ x) * (y @ y)) and x.any() else guess


def place(clips):
    """When each clip starts, as id -> (start, length) in seconds on one shared clock."""
    at, before = {}, None
    for m in sorted(clips, key=lambda m: m["id"]):
        # an id is the moment the key was pressed, good to a second or two. The sound makes it exact.
        start = datetime.strptime(m["id"][:15], "%Y%m%d-%H%M%S").timestamp() - m["duration"]
        if before:
            s, d = at[before["id"]]
            if s - 2 < start < s + d - 1:
                start = s + lag(sound(before["file"]), sound(m["file"]), start - s)
        at[m["id"]] = (start, m["duration"])
        before = m
    return at


def shots(kills, at, deaths):
    """Turn (clip id, kill, start, first shot) kills into (clip id, start, end, label) shots. A kill that is in two clips
    is used once, from the clip that shows more of it. A shot ends before the death camera."""
    best = []  # [time on the shared clock, clip id, start, end]
    for i, t, start, _ in kills:
        end = min([at[i][1], t + TAIL] + [d for d in deaths[i] if d > t])
        k = [at[i][0] + t, i, start, end]
        twin = min((b for b in best if b[1] != i and abs(b[0] - k[0]) < 1), key=lambda b: abs(b[0] - k[0]), default=None)
        if not twin:
            best.append(k)
        elif end - start > twin[3] - twin[2] + 0.1:
            twin[:] = k
    out = []
    for _, i, s, e in sorted(best):
        if out and out[-1][0] == i and s - out[-1][2] < JOIN:
            out[-1][1] = min(s, out[-1][1])
            out[-1][2] = e
            out[-1][3] += 1
        else:
            out.append([i, s, e, 1])
    return [(i, s, e, "kill" if n == 1 else f"{n} kills") for i, s, e, n in out]


def no_repeats(parts, at):
    """The parts in the order they happened, minus any stretch an earlier part already showed."""
    out, shown = [], 0.0
    for i, s, e, label in sorted(parts, key=lambda p: at[p[0]][0] + p[1]):
        s = max(s, shown - at[i][0])
        if e - s >= 1:
            out.append((i, s, e, label))
            shown = at[i][0] + e
    return out


NOTHING = (np.zeros(0), np.zeros(0), np.zeros(0), np.zeros((0, 3)), [])


def view(file, start, end, bombs=()):
    """What the picture does 60 times a second: (time, turn speed in screen widths a second, detail, average color), and
    when a Vanishing Bomb goes off in it."""
    w, h = 160, 90
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", file, "-vf", f"fps=60,scale={w}:{h}:flags=area",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True).stdout
    rgb = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)[:, 8:62].astype(np.float32)  # above the gun and most of the HUD
    if len(rgb) < 8:
        return NOTHING
    grey = rgb.mean(3)
    # how far each frame slid sideways from the one before (phase correlation)
    f = np.fft.rfft2((grey - grey.mean((1, 2), keepdims=True)) * np.outer(np.hanning(grey.shape[1]), np.hanning(w)))
    step = f[1:] * np.conj(f[:-1])
    slide = np.fft.irfft2(step / (np.abs(step) + 1e-3), s=grey.shape[1:]).reshape(len(step), -1).argmax(1) % w
    slide = np.r_[0, np.where(slide > w // 2, slide - w, slide)] * 60 / w
    slide = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(slide, 2, mode="edge"), 5), axis=1)
    detail = np.abs(np.diff(grey, axis=1)).mean((1, 2)) + np.abs(np.diff(grey, axis=2)).mean((1, 2))
    time_ = start + np.arange(len(grey)) / 60
    # the HUD is only read 10 times a second. The bomb goes off at the biggest jump in the picture just after its icon dims
    jump = np.r_[0, np.abs(np.diff(grey, axis=0)).mean((1, 2))]
    pops = [time_[near[jump[near].argmax()]] for b in bombs if len(near := np.flatnonzero((time_ > b - 0.1) & (time_ < b + 0.45))) > 20]
    return time_, np.convolve(slide, np.ones(5) / 5, "same"), detail, rgb.mean((1, 2)), pops


def match(a, b):
    """The best place to go from view a to view b: (score, kind, time in a, time in b). Score 0 = nothing to hide a cut."""
    (ta, va, da, ca, pa), (tb, vb, db, cb, pb) = a, b
    if not len(ta) or not len(tb):
        return 0.0, "", 0.0, 0.0
    if pa and pb:  # both throw a Vanishing Bomb: go over at the same moment of the splash
        return 3.0, "bomb", float(pa[0]), float(pb[0])
    speed = np.minimum(np.abs(va)[:, None], np.abs(vb)[None]) * (np.sign(va)[:, None] == np.sign(vb)[None])
    turn = np.where(speed >= TURN, np.minimum(speed, 4) / 4, 0)
    cover, color = np.maximum(da[:, None], db[None]), np.abs(ca[:, None] - cb[None]).mean(2)
    splash = np.where((cover < COVERED) & (color < 45), 2 - cover / COVERED - color / 45, 0)  # up to 2: a splash hides more than a turn
    score = np.maximum(turn, splash)
    x, y = np.unravel_index(score.argmax(), score.shape)
    return float(score[x, y]), "" if not score[x, y] else "splash" if splash[x, y] >= turn[x, y] else "turn", float(ta[x]), float(tb[y])


def chain(scores, n):
    """An order for parts 0 to n-1: the best matching pairs are joined first, and what is left stays in time order."""
    after, before = {}, {}
    for a, b in sorted((k for k in scores if scores[k] > 0), key=lambda k: -scores[k]):
        end = b
        while end in after:
            end = after[end]
        if a not in after and b not in before and end != a:  # end == a would close a circle
            after[a], before[b] = b, a
    order = []
    for j in range(n):
        if j not in before:
            order.append(j)
            while order[-1] in after:
                order.append(after[order[-1]])
    return order


def best(parts, kills, hud):
    """The shots worth showing when there is more than a montage's worth: more kills are better, then a Vanishing Bomb to
    cut on, a chase, and not dying straight after. Every 4 seconds of length costs as much as a chase adds."""
    def points(p):
        i, s, e, _ = p
        own = [k for k in kills if k[0] == i and s <= k[1] <= e]
        if not own:
            return -(e - s) / 4  # picked by the model
        return (2 * len(own) + any(s - BOMB_REACH[0] < b < e + BOMB_REACH[1] for b in hud[i]["bombs"])
                + (own[0][1] - s > LEAD + 1) - any(e - 0.1 < d < e + 1 for d in hud[i]["deaths"]) - (e - s) / 4)
    kept, total = [], 0.0
    for p in sorted(parts, key=points, reverse=True):
        if total + p[2] - p[1] <= MONTAGE:
            kept.append(p)
            total += p[2] - p[1]
    return [p for p in parts if p in kept]


def arrange(parts, kills, at, files, hud, keep_order=False):
    """Order the parts to hide the most cuts, or keep the order given and only move the cut points. Gives [clip id, start, end, label, how it goes into the next part]."""
    n = len(parts)
    clock = [(at[i][0] + s, at[i][0] + e) for i, s, e, _ in parts]
    glued = [j + 1 < n and clock[j + 1][0] - clock[j][1] < 0.1 for j in range(n)]  # one moment that runs on in the next clip

    def ends(j):
        """How the part can start and how it can end. A cut may move into the footage around it (never into a
        neighbor's half of the gap, or past a death), but the first shot fired and the last kill stay in."""
        i, s, e, _ = parts[j]
        own = [(t, first) for k, t, _, first in kills if k == i and s <= t <= e]
        bombs = hud[i]["bombs"]
        before = clock[j][0] - clock[j - 1][1] if j else 99
        after = clock[j + 1][0] - clock[j][1] if j + 1 < n else 99
        back = max([2.5] + [s - b + 0.2 for b in bombs if s - BOMB_REACH[0] < b < s])
        on = max([2.0] + [b - e + 0.7 for b in bombs if e < b < e + BOMB_REACH[1]])
        lo, hi = max(0.0, s - min(back, before / 2)), min(at[i][1], e + min(on, after / 2))
        lo = max([lo] + [d + 0.1 for d in hud[i]["dead until"] if d <= s])
        hi = min([hi] + [d for d in hud[i]["deaths"] if d > e - 0.1])
        start_by = min([s + 1.8, (s + e) / 2] + [min(t - 1.2, first - 0.2) for t, first in own[:1]])
        end_from = max([e - 0.8, (s + e) / 2] + [t + 0.7 for t, _ in own[-1:]])
        return (NOTHING if j and glued[j - 1] or start_by <= lo else view(files[i], lo, start_by, bombs),
                NOTHING if glued[j] or hi - FADE <= end_from else view(files[i], end_from, hi - FADE, bombs))

    with ThreadPoolExecutor(4) as pool:
        sides = list(pool.map(ends, range(n)))
    links = {(a, b): match(sides[a][1], sides[b][0]) for a in range(n) for b in range(n) if a != b}
    for j in range(n - 1):
        if glued[j]:
            links[j, j + 1] = (99.0, "", 0.0, 0.0)
    order = list(range(n)) if keep_order else chain({k: v[0] for k, v in links.items()}, n)
    out = [[*parts[j], ""] for j in order]
    for x, (a, b) in enumerate(zip(order, order[1:])):
        _, kind, end, start = links[a, b]
        if kind:
            out[x][2], out[x][4], out[x + 1][1] = end, kind, start
    return out


def render(cut, files):
    """Join the arranged parts into the Val folder, as <now>-cut.mp4 with a sidecar like Kiru's own, so the viewer lists it."""
    cfg = config()
    first = files[cut[0][0]]
    streams = subprocess.run([os.path.join(HERE, "ffprobe.exe"), "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "csv=p=0", first],
                             capture_output=True, text=True).stdout.split()
    length = max(float(x.split(",")[1]) for x in streams)
    tracks = sum(x.startswith("audio") for x in streams)
    inputs, graph, joined = [], [], []

    def piece(i, s, e, smear=""):
        """One stretch of a clip as filter labels: its picture, then its audio tracks."""
        n = len(inputs) // 6
        inputs.extend(["-ss", f"{s:.3f}", "-t", f"{e - s:.3f}", "-i", files[i]])
        graph.append(f"[{n}:v]fps=60,settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p{smear}[v{n}]")
        graph.extend(f"[{n}:a:{a}]asetpts=PTS-STARTPTS[a{n}_{a}]" for a in range(tracks))
        return [f"[v{n}]"] + [f"[a{n}_{a}]" for a in range(tracks)]

    came = ""
    for n, (i, s, e, _, goes) in enumerate(cut):
        s += FADE if came in ("splash", "bomb") else 0  # the fade already showed that much
        d, smear = e - s, ""
        # a turn is smeared sideways for its last and first tenth of a second, harder next to the cut
        if goes == "turn":
            smear += f",gblur=12:sigmaV=0:enable='between(t,{d - 0.1:.3f},{d - 0.05:.3f})',gblur=30:sigmaV=0:enable='gt(t,{d - 0.05:.3f})'"
        if came == "turn":
            smear += ",gblur=30:sigmaV=0:enable='lt(t,0.05)',gblur=12:sigmaV=0:enable='between(t,0.05,0.1)'"
        joined += piece(i, s, e, smear)
        if goes in ("splash", "bomb"):
            old, new = piece(i, e, e + FADE), piece(cut[n + 1][0], cut[n + 1][1], cut[n + 1][1] + FADE)
            graph.append(f"{old[0]}{new[0]}xfade=duration={FADE - 0.02:.3f}:offset=0[x{n}]")
            graph.extend(f"{x}{y}acrossfade=d={FADE - 0.02:.3f}[y{n}_{a}]" for a, (x, y) in enumerate(zip(old[1:], new[1:])))
            joined += [f"[x{n}]"] + [f"[y{n}_{a}]" for a in range(tracks)]
        came = goes
    outs = ["[v]"] + [f"[a{a}]" for a in range(tracks)]
    graph.append(f"{''.join(joined)}concat=n={len(joined) // (tracks + 1)}:v=1:a={tracks}{''.join(outs)}")
    name = f"{datetime.now():%Y%m%d-%H%M%S}-cut"
    out = os.path.join(VAL, name + ".mp4")
    titles = [x for a, t in enumerate(["mix", "game", "friends", "me"][:tracks]) for x in (f"-metadata:s:a:{a}", f"title={t}")]
    r = subprocess.run([FFMPEG, "-v", "error", "-n", *inputs, "-filter_complex", ";".join(graph), *[x for o in outs for x in ("-map", o)], *titles,
                        "-c:v", cfg.get("encoder", "h264_nvenc"), *cfg.get("encoder_args", ["-preset", "p4"]),
                        "-b:v", str(int(os.path.getsize(first) * 8 / length)),  # as good as the clips themselves
                        "-g", "120",  # a whole frame every 2 seconds, so players can jump around in it
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        if os.path.exists(out):
            os.remove(out)
        raise RuntimeError("couldn't join the shots (clips recorded with different picture or audio settings can't be mixed):\n" + r.stderr[-800:])
    meta = {"id": name, "file": out, "created": datetime.now().isoformat(timespec="seconds"), "duration": round(sum(e - s for _, s, e, _, _ in cut), 1),
            "reason": "combine", "window": None, "source": ",".join(p[0] for p in cut), "audio_mix": None, "audio_tracks": None}
    with open(os.path.join(VAL, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return meta


def windows(meta):
    """The stretches of a clip to look at, as (start, end) seconds: around each bookmark, else the whole clip,
    else (a long recording without bookmarks) one minute at a time."""
    dur = meta.get("duration") or 0
    if meta.get("bookmarks"):
        return [(max(0.0, b - 15), min(dur, b + 10)) for b in meta["bookmarks"]]
    if dur <= LONG:
        return [(0.0, dur)] if dur > 0 else []
    return [(float(s), float(min(s + 60, dur))) for s in range(0, int(dur), 60) if dur - s > 3]


def verdict(text, start, end):
    """The model's JSON answer as (start, end, title, score), or None to drop it. Cut points are kept inside the window."""
    try:
        v = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return None
    if v.get("keep") is not True:
        return None
    try:
        s, e = float(v.get("start", start)), float(v.get("end", end))
    except (TypeError, ValueError):
        s, e = start, end
    s, e = max(start, min(s, e) - PAD), min(end, max(s, e) + PAD)
    if e - s < 1:
        s, e = start, end
    return s, e, str(v.get("title", ""))[:60], v.get("score", 0)


def look(meta, start, end):
    times = [round(start + (i + 0.5) * (end - start) / FRAMES, 2) for i in range(FRAMES)]
    files = cli("frames", meta["id"], "--at", ",".join(map(str, times)))["frames"]
    content = [{"type": "text", "text": PROMPT.format(n=len(files), start=start, end=end)}]
    for t, f in zip(times, files):
        with open(f, "rb") as img:
            content += [{"type": "text", "text": f"t={t}s"},
                        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(img.read()).decode()}}]
    # a fresh request each time: nothing from earlier clips is sent, which is the context wipe
    body = {"messages": [{"role": "user", "content": content}], "max_tokens": 300, "temperature": 0.3, "reasoning_effort": "off"}
    req = urllib.request.Request(SERVER + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        answer = json.load(r)["choices"][0]["message"]["content"] or ""
    return verdict(answer, start, end)


def server_up():
    try:
        return urllib.request.urlopen(SERVER + "/health", timeout=2).status == 200
    except OSError:
        return False


def say(line):
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main(hours=None, ids=None, do="montage", quiet=False):
    """Returns the ids of what it made."""
    os.makedirs(VAL, exist_ok=True)
    known = DONE if os.path.exists(DONE) else OLD_DONE
    done = set(json.load(open(known))) if os.path.exists(known) else set()
    clips = cli("list", 10000)
    if ids:
        clips = [m for m in clips if m["id"] in ids]  # picked by hand, so an earlier cut is fine too
    else:
        clips = [m for m in clips if m.get("reason") in ("hotkey", "record", "manual") or str(m.get("reason", "")).startswith("trigger:")]
    if ids:
        pass
    elif hours:
        since = datetime.now() - timedelta(hours=hours)
        clips = [m for m in clips if datetime.fromisoformat(m["created"]) >= since]
    else:
        clips = [m for m in clips if m["id"] not in done]
    clips.sort(key=lambda m: m["id"])
    clips = [m for m in clips if os.path.exists(m["file"])]  # deleted ones are still listed
    if not clips:
        print("No new clips since the last Clip Time.")
        return []
    print(f"Clip Time: {len(clips)} clips.\n")
    say(f"--- Clip Time {datetime.now():%Y-%m-%d %H:%M} ---")
    kills, looks, readable, hud, failed = [], [], [], {}, set()

    jobs = [(m["file"], *part) for m in clips for part in stretches(m.get("duration") or 0)]
    with ProcessPoolExecutor(min(4, len(jobs))) as pool:  # reading is mostly Python, which threads can't share out
        answers = pool.map(try_hud, jobs)
        for m in clips:
            read = [next(answers) for _ in stretches(m.get("duration") or 0)]
            wrong = next((x for x in read if isinstance(x, Exception)), None)
            if wrong or not m.get("duration"):
                failed.add(m["id"])
                say(f"{m['id']}  skipped, will try again next time: {wrong or 'its length is unknown'}")
                continue
            found = {key: [t for x in read for t in x[key]] for key in read[0]}
            readable.append(m)
            hud[m["id"]] = found
            mine = found["kills"]
            kills += [(m["id"], *k) for k in mine]
            if mine:
                say(f"{m['id']}  kills at {', '.join(f'{t:.1f}s (from {s:.1f}s)' for t, s, _ in mine)}")
            # a long recording with kills has enough to use without a look at every other minute of it
            if not mine or m.get("bookmarks") or m["duration"] <= LONG:
                looks += [(m, s, e) for s, e in windows(m) if not any(s <= k[0] <= e for k in mine)]
    at = place(readable)
    parts = shots(kills, at, {i: h["deaths"] for i, h in hud.items()})
    ai = config().get("ai") or os.path.join(HERE, "ai", "start-ai.cmd")
    installed = os.path.exists(ai) and (ai != os.path.join(HERE, "ai", "start-ai.cmd") or os.path.isdir(os.path.join(HERE, "ai", "models")))
    if looks and not server_up() and not installed:
        say(f"No local AI here, so {len(looks)} stretches with no kill in them were left out.")
        looks = []
    if looks and not server_up():
        print("Starting the local model (Val), about a minute...")
        subprocess.Popen(["cmd", "/c", "start", "", "/min", ai, "nopage"])  # "" is start's window title, which it needs before a path
        for _ in range(180):
            time.sleep(1)
            if server_up():
                break
        else:
            raise SystemExit(f"Val didn't start. Open {ai} to see why, then try again.")
    if looks:
        print(f"\nVal looks at {len(looks)} stretches with no kill in them, about 15 s each.")
    for n, (m, start, end) in enumerate(looks, 1):
        label = f"[{n}/{len(looks)}] {m['id']} {start:.0f}-{end:.0f}s"
        try:
            v = look(m, start, end)
        except Exception as e:
            failed.add(m["id"])
            say(f"{label}  skipped, will try again next time: {e}")
            continue
        if v:
            parts.append((m["id"], v[0], v[1], f"{v[3]}/10  {v[2]}"))
            say(f"{label}  keep {v[0]:.1f}-{v[1]:.1f}s  {v[3]}/10  {v[2]}")
        else:
            say(f"{label}  drop")
    every = no_repeats(parts, at)
    kept = best(every, kills, hud)
    if len(kept) < len(every):
        say(f"\nEverything would take {sum(e - s for _, s, e, _ in every) / 60:.1f} min, so the best {len(kept)} of {len(every)} shots go in.")
    made = []
    if kept and do == "clip":
        print(f"\nSaving {len(kept)} moments...")
        for i, s, e, label in kept:
            m = cli("trim", i, "--start", f"{s:.2f}", "--end", f"{e:.2f}")
            m["title"] = label  # Kiru passes on whatever is in a clip's json, so the app can show it
            with open(os.path.splitext(m["file"])[0] + ".json", "w", encoding="utf-8") as f:
                json.dump(m, f, indent=2)
            made.append(m["id"])
            say(f"Made {m['id']}  {label}")
    elif kept:
        files = {m["id"]: m["file"] for m in readable}
        print("\nLooking for turns and splashes to hide the cuts in...")
        cut = arrange(kept, kills, at, files, hud, keep_order=do == "edit")
        total = sum(e - s for _, s, e, _, _ in cut)
        say("\nThe cut:")
        for i, s, e, label, goes in cut:
            say(f"  {i} {s:.1f}-{e:.1f}s  {label}" + (f"  -> {goes}" if goes else ""))
        print(f"\nJoining {len(cut)} shots ({total / 60:.1f} min)...")
        new = render(cut, files)
        made.append(new["id"])
        hidden = sum(1 for p in cut if p[4])
        say(f"Made {new['id']} from {len(cut)} shots ({total / 60:.1f} min), {hidden} of {len(cut) - 1} cuts hidden")
        print(f"Done: {new['file']}")
    else:
        say("Nothing worth keeping this time.")
    if not ids:  # clips picked by hand still count as new for the next Clip Time
        # only now, so a run that failed or was closed early does these clips again next time
        with open(DONE, "w") as f:
            json.dump(sorted(done | {m["id"] for m in clips} - failed), f)
    if made and not quiet:
        subprocess.Popen([VIEWER, "clips"])  # the viewer opens on the newest clip, which is this one
    return made


def selftest():
    assert windows({"duration": 30}) == [(0.0, 30)]
    assert windows({"duration": 600, "bookmarks": [5, 300]}) == [(0.0, 15), (285, 310)]
    assert windows({"duration": 150}) == [(0.0, 60.0), (60.0, 120.0), (120.0, 150.0)]
    assert stretches(30) == [(0, 1e9)] and stretches(240) == [(0, 120), (120, 1e9)]
    assert verdict('{"keep": false}', 0, 30) is None and verdict("no json here", 0, 30) is None
    assert verdict('Sure! {"keep": true, "start": 12, "end": 18, "title": "double kill", "score": 8}', 0, 30) == (11.0, 19.0, "double kill", 8)
    assert verdict('{"keep": true, "start": -5, "end": 99}', 10, 40)[:2] == (10, 40)  # held inside the window
    # b starts 10 s into a, so a's kill at 28 is b's at 18, and b shows more of it
    at = {"a": (100.0, 30.0), "b": (110.0, 30.0)}
    k = lambda i, t, start=None: (i, t, max(0.0, t - 3) if start is None else start, t - 1)
    none = {"a": [], "b": []}
    assert shots([k("a", 15.0), k("a", 29.5), k("b", 5.0), k("b", 19.5)], at, none) == [("a", 12.0, 16.5, "kill"), ("b", 16.5, 21.0, "kill")]
    assert shots([k("a", 1.0), k("a", 6.0), k("a", 20.0)], at, none) == [("a", 0.0, 7.5, "2 kills"), ("a", 17.0, 21.5, "kill")]
    assert shots([k("a", 15.0, 4.0)], at, {"a": [3.0, 15.8]}) == [("a", 4.0, 15.8, "kill")]  # starts at the chase, ends at the death
    assert no_repeats([("b", 5.0, 12.0, "y"), ("a", 10.0, 18.0, "x"), ("b", 6.0, 11.0, "z")], at) == [("a", 10.0, 18.0, "x"), ("b", 8.0, 12.0, "y")]
    noise = np.random.default_rng(1).normal(0, 1000, 80000).astype(np.float32)
    assert lag(noise[:60000], noise[20000:], 11.0) == 10.0
    assert lag(noise[:40000], noise[40000:], 11.0) == 11.0  # nothing in common: keep the guess
    screen = np.zeros((120, 700), np.float32)
    screen[72:93, 200:309] = KILL_LINE
    assert kill_line_score(screen) > 0.99 and kill_line_score(np.ones((120, 700), np.float32)) < 0.1
    def seen(turn, detail, color):
        k = len(turn)
        return np.arange(k) / 60, np.array(turn, float), np.array(detail, float), np.tile(np.array([color], float), (k, 1)), []
    right, left_ = seen([0, 3, 0], [15] * 3, (90, 90, 90)), seen([0, 0, -3], [15] * 3, (90, 90, 90))
    white, red = seen([0] * 3, [15, 15, 1], (250, 250, 250)), seen([0] * 3, [1, 15, 15], (220, 30, 60))
    assert match(right, right)[1:] == ("turn", 1 / 60, 1 / 60) and match(right, left_)[0] == 0  # only a turn the same way
    assert match(white, white)[1:] == ("splash", 2 / 60, 2 / 60) and match(white, red)[0] == 0  # only a splash of the same color
    dull = {"a": {"bombs": [], "deaths": []}}
    long_ = [("a", 100.0 * j, 100.0 * j + 50, "kill") for j in range(5)]
    own = [k("a", 100.0 * j + 40, 100.0 * j + 37) for j in range(5)] + [k("a", 345.0, 342.0)]
    assert best(long_[:3], own, dull) == long_[:3]  # it all fits
    assert best(long_, own, {"a": {"bombs": [451.0], "deaths": [50.5]}}) == [long_[1], long_[3], long_[4]]  # 2 kills, a bomb, no death
    assert match(right[:4] + ([1 / 60],), left_[:4] + ([2 / 60],)) == (3.0, "bomb", 1 / 60, 2 / 60)

    def counter(n):
        """A corner of the HUD showing n rounds."""
        c = np.zeros((150, 700, 3), np.uint8)
        for j, d in enumerate(str(n)):
            c[30:62, 545 + 26 * j:569 + 26 * j][DIGIT_SHAPES[DIGITS.index(int(d))]] = 255
        return c
    assert [ammo(counter(n)) for n in (30, 27, 5, 14, 96)] == [30, 27, 5, 14, 96] and ammo(np.full((150, 700, 3), 255, np.uint8)) is None
    rounds = lambda left, dead=(): [(x / 10, counter(left(x / 10)), x / 10 in dead) for x in range(201)]
    # fired at 3, 10 and 14 s, kill at 17: 3 is too long before 10 to belong to it
    assert chase(rounds(lambda t: 9 - (t >= 3) * 2 - (t >= 10) - (t >= 14))[:171], 17.0) == (10.0, 0.0)
    assert chase(rounds(lambda t: 9 - (t >= 14) * 2, (12.0,))[:171], 17.0) == (14.0, 12.1)  # not back past a death
    assert chase(rounds(lambda t: 30 if t < 15 else 5)[:171], 17.0) == (None, 0.0)  # another gun, not 25 shots
    assert chain({(0, 2): 1, (2, 0): .9, (3, 1): .5, (1, 3): 0}, 5) == [0, 2, 3, 1, 4]
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        given = dict(zip(sys.argv, sys.argv[1:]))
        picked, job, still = given.get("--clips", ""), given.get("--do", "montage"), "--quiet" in sys.argv
        if job not in ("montage", "edit", "clip"):
            sys.exit("--do is montage, edit or clip")
        for ids in [[i] for i in picked.split(",") if i] if job == "edit" else [[i for i in picked.split(",") if i]]:
            main(float(given["--hours"]) if "--hours" in given else None, ids, job, still)
