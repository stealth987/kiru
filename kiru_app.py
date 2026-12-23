"""Kiru, the app: your clips, three ways to cut them (Edit down, Clip, Montage) and the settings, in the Island style.

Kiru.exe opens it (the `app` line in config.toml). It owns no logic of its own: clip_time.py does the cutting,
kiru-cli.exe reads and saves the settings, Windows' own player shows the video. Controls come from island_ui.py, looks from style.py.

    pythonw kiru_app.py [clips | settings | quit]
    python  kiru_app.py --selftest
"""
import ctypes, functools, json, math, os, re, subprocess, sys, time, unicodedata
from ctypes import POINTER, byref, c_float, c_int, c_longlong, c_ubyte, c_ushort, c_void_p, c_wchar_p
from datetime import datetime, timedelta

from PySide6.QtCore import QObject, QPointF, QProcess, QProcessEnvironment, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QConicalGradient, QFont, QFontDatabase, QFontInfo, QFontMetricsF, QIcon, QPainterPath, QPalette, QPen, QPixmap, QRadialGradient, QRegion, QTransform
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

import clip_time as ct
import island_ui as ui
import style as st

HERE = ct.HERE

ui.SCALE = 1.1
RAW, THUMBS, MARKS = (os.path.join(ct.HOME, n) for n in ("raw", "thumbs", "marks.json"))
NO_WINDOW = 0x08000000
W = QFont.Weight
ui.ICONS["frame"] = ui._SVG.format('<path d="M6 6.5v11l8-5.5zM18 6.5v11"/>')
ui.ICONS["ribbon"] = ui._SVG.format('<path d="M7 4h10v16l-5-4.5L7 20z"/>')
LEAN = math.tan(math.radians(18.4))  # how far the logo's cut leans, for every cut drawn in here


@functools.lru_cache(maxsize=None)  # forgotten when the look changes
def sign(px, weight=W.DemiBold):
    """The letters for titles, times and key names."""
    f = ui.font(px, weight)
    f.setFamilies([st.now["titles"], "Bahnschrift", *ui.FAMILIES])
    if st.now["titles"] == "Bahnschrift":
        f.setStretch(87)
    return f


@functools.lru_cache(maxsize=None)
def plain(px, weight=W.Normal):
    return ui.font(px, weight)


# ---- shape ----------------------------------------------------------------------------------------------
def smooth_rrect(rect, r, smoothing=0.6):
    """A rounded rectangle whose corners ease into the straight edges (G2, Figma's corner smoothing)."""
    half = min(rect.width(), rect.height()) / 2
    r = min(r, half)
    path = QPainterPath()
    if r <= 0:
        path.addRect(rect)
        return path
    reach = min((1 + smoothing) * r, half)
    k = reach / r - 1  # less smoothing where there is no room; a full pill gets plain round ends
    arc = math.radians(90 * (1 - k))
    chord = math.sin(arc / 2) * r * math.sqrt(2)
    lean = math.radians(45 * k)
    c = r * math.tan(lean / 2) * math.cos(lean)
    d = c * math.tan(lean)
    b = (reach - chord - c - d) / 3
    a, h = 2 * b, 4 / 3 * math.tan(arc / 4) * r
    # one corner as (along the edge, into the shape), from the end of its straight edge to the start of the next
    x1 = a + b + c
    corner = [(0, 0), (a, 0), (a + b, 0), (x1, d),
              (x1 + h * math.cos(lean), d + h * math.sin(lean)),
              (x1 + chord - h * math.sin(lean), d + chord - h * math.cos(lean)), (x1 + chord, d + chord),
              (reach, reach - a - b), (reach, reach - a), (reach, reach)]
    L, T, R, B = rect.left(), rect.top(), rect.right(), rect.bottom()
    turns = [lambda u, v: QPointF(R - reach + u, T + v), lambda u, v: QPointF(R - v, B - reach + u),
             lambda u, v: QPointF(L + reach - u, B - v), lambda u, v: QPointF(L + v, T + reach - u)]
    for i, at in enumerate(turns):
        p = [at(*q) for q in corner]
        path.lineTo(p[0]) if i else path.moveTo(p[0])
        for j in (1, 4, 7):
            path.cubicTo(p[j], p[j + 1], p[j + 2])
    path.closeSubpath()
    return path


def soft(points):
    """A shape from (x, y, radius) corners. Each corner is one curve that leaves and meets its edges with no bend (G2)."""
    path, n = QPainterPath(), len(points)
    for i, (x, y, r) in enumerate(points):
        ends = []
        for x2, y2, _ in (points[i - 1], points[(i + 1) % n]):
            side = math.hypot(x2 - x, y2 - y)
            reach = min(2.34 * r, side / 2) / side  # 2.34: as round as a circle of radius r
            ends.append(QPointF(x + (x2 - x) * reach, y + (y2 - y) * reach))
        path.lineTo(ends[0]) if i else path.moveTo(ends[0])
        path.cubicTo(QPointF(x, y), QPointF(x, y), ends[1])
    path.closeSubpath()
    return path


def piece(x, y, w, h, r, left=False, right=False, tip=2):
    """A bar whose left or right end may be a cut: it leans like the logo's, with nearly sharp tips."""
    d = h * LEAN
    a, b = (d if left else 0), (d if right else 0)
    rl, rr = (tip if left else r), (tip if right else r)
    return soft([(x + a, y, rl), (x + w, y, rr), (x + w - b, y + h, rr), (x, y + h, rl)])


def picture(p, shape, rect, pix):
    """Fill `shape` with a picture laid over `rect`. A brush, because a clip path would leave jagged edges."""
    brush = QBrush(pix)
    brush.setTransform(QTransform().translate(rect.x(), rect.y()).scale(rect.width() / pix.width(), rect.height() / pix.height()))
    p.setRenderHint(p.RenderHint.SmoothPixmapTransform)
    p.fillPath(shape, brush)


def fill(p, rect, r, color):
    p.setPen(ui.NOPEN)
    p.setBrush(color)
    p.drawPath(smooth_rrect(QRectF(rect), r))


def stripes(p, x, y, band, h):
    """The look's stripes, side by side and leaning like the cut. `x` is where the first one stands."""
    for i, color in enumerate(st.now["stripes"]):
        p.fillPath(piece(x + i * band, y, band + h * LEAN, h, 0, True, True, 0.5), QColor(color))


def ring(p, rect, r, color=None, inset=3):
    """The focus ring: 2px, just inside the edge, on the same smooth path."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(color or ui.PAPER, 2))
    p.drawPath(smooth_rrect(QRectF(rect).adjusted(inset, inset, -inset, -inset), max(0, r - inset)))


# ---- words ----------------------------------------------------------------------------------------------
def clock(sec):
    sec = int(max(0, sec) + 0.5)
    return f"{sec // 3600}:{sec // 60 % 60:02}:{sec % 60:02}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02}"


def when(iso, now=None):
    """The day and the time of a clip, as people say them."""
    t, now = datetime.fromisoformat(iso).replace(tzinfo=None), now or datetime.now()
    day = {now.date(): "Today", (now - timedelta(days=1)).date(): "Yesterday"}.get(t.date()) or f"{t:%b} {t.day}"
    return day, f"{t.hour % 12 or 12}:{t:%M %p}"


def game(m):
    """The game a clip is from: its window title, without the invisible letters some games hide in theirs."""
    name = "".join(c for c in unicodedata.normalize("NFKC", m.get("window") or "") if unicodedata.category(c) != "Cf")
    return " ".join(name.split()) if name != name.lower() else ""  # all small letters is a program's file name


def key_name(k):
    return " + ".join(x[:1].upper() + x[1:] for x in k.split("+"))


def megabytes(size, rate, secs, screen):
    """About how big a clip gets, by the recorder's own rule: 24 Mbit/s at 1440p and 60 fps, less for less, plus the sound."""
    tall = screen if size == "native" else int(size[:-1])
    return (max(3, 24 * (tall / 1440) ** 2 * rate / 60) + 0.5) * secs / 8


def kind(m):
    """What a clip is, in a word or two."""
    why = str(m.get("reason") or "")
    if m.get("title"):
        title = m["title"].split("  ")[-1]  # Val's titles come as "8/10  Double kill"
        return "1 kill" if title == "kill" else title[:1].upper() + title[1:]
    if why == "combine":
        return "Montage" if len(set(str(m.get("source")).split(","))) > 1 else "Edited down"
    return {"record": "Full recording", "trim": "Cut", "remix": "New mix"}.get(why, "Auto clip" if why.startswith("trigger:") else "Clip")


def step_of(line, do):
    """One printed line of clip_time.py as a short status, or None to keep the last one."""
    if m := re.match(r"\[(\d+)/(\d+)\]", line):
        n, of = int(m[1]), int(m[2])
        return f"Val is watching part {min(n + 1, of)} of {of}"
    for start, text in (("Clip Time:", "Finding your kills"), ("Starting the local model", "Waking Val up, about a minute"),
                        ("Val looks at", "Val is watching the rest"), ("Looking for turns", "Hiding the cuts"), ("Joining", "Putting it together"),
                        ("Saving", "Saving the moments")):
        if line.startswith(start):
            return text
    return None


def clips():
    """Every clip, newest first, with `file` set to where it really is."""
    out = []
    for folder in (RAW, ct.VAL):
        for name in os.listdir(folder) if os.path.isdir(folder) else ():
            if name.endswith(".json"):
                try:
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        m = json.load(f)
                    m["file"] = os.path.join(folder, m["id"] + ".mp4")
                    if os.path.getsize(m["file"]):  # a clip still being saved is an empty file
                        datetime.fromisoformat(m["created"])
                        out.append(m)
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # Clip Time's own json, a deleted clip, or one half written
    return sorted(out, key=lambda m: (m["created"][:19], m["id"]), reverse=True)


def read_marks():
    """Bookmarks added in this window: {clip id: [seconds]}."""
    try:
        with open(MARKS, encoding="utf-8") as f:
            return {i: [m for m in found if isinstance(m, (int, float))] for i, found in json.load(f).items() if isinstance(found, list)}
    except (OSError, ValueError, AttributeError):
        return {}


# ---- video: Windows' own player (MFPlay), through its COM table --------------------------------------------
class PropVariant(ctypes.Structure):
    _fields_ = [("vt", c_ushort), ("pad", c_ushort * 3), ("i8", c_longlong), ("rest", c_longlong)]


ZERO_GUID = (c_ubyte * 16)()
PLAYING = 2
# places in IMFPMediaPlayer's table (mfplay.h)
PLAY, PAUSE, STEP, SEEK, POSITION, LENGTH, RATE, STATE, OPEN, SHOW, MUTE, REDRAW, SHUTDOWN = 3, 4, 6, 7, 8, 9, 10, 13, 14, 16, 24, 32, 38


def com(obj, slot, *args):
    """Call entry `slot` of a COM object's table. args: (ctype, value) pairs. Gives the HRESULT."""
    table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *[a[0] for a in args])(table[slot])(obj, *[a[1] for a in args])


class Video(QWidget):
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_PaintOnScreen)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAccessibleName("Clip")
        self.player, self.rate, self.still = c_void_p(), 1.0, False

        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEngine(self):
        return None  # Windows draws in here, not Qt

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def call(self, slot, *args):
        return com(self.player, slot, *args) if self.player else -1

    def load(self, file, play):
        """Open a clip. Gives False if Windows can't play it."""
        if not self.player and ctypes.windll.mfplay.MFPCreateMediaPlayer(None, 0, 0, None, c_void_p(int(self.winId())), byref(self.player)):
            return False
        item = c_void_p()
        if self.call(OPEN, (c_wchar_p, file), (c_int, 1), (ctypes.c_size_t, 0), (c_void_p, byref(item))) < 0 or not item:
            return False
        ok = self.call(SHOW, (c_void_p, item)) >= 0
        com(item, 2)  # Release: the player holds its own reference
        self.still = not play  # a clip only shows a picture once it plays, so this one plays muted until settle()
        self.call(MUTE, (c_int, self.still))
        self.call(PLAY)
        self.set_rate(self.rate)
        return ok

    def settle(self):
        """Hold a clip that was opened without playing on its first picture."""
        if self.still and self.seconds(POSITION) > 0:
            self.still = False
            self.call(PAUSE)
            self.seek(0)
            self.call(MUTE, (c_int, 0))

    def seconds(self, slot):
        v = PropVariant()
        return v.i8 / 1e7 if self.call(slot, (c_void_p, byref(ZERO_GUID)), (c_void_p, byref(v))) >= 0 else 0.0

    def seek(self, t):
        v = PropVariant(vt=20, i8=int(max(0, t) * 1e7))
        self.call(SEEK, (c_void_p, byref(ZERO_GUID)), (c_void_p, byref(v)))

    def set_rate(self, r):
        self.rate = r
        self.call(RATE, (c_float, r))

    def state(self):
        s = c_int()
        self.call(STATE, (c_void_p, byref(s)))
        return s.value

    def close_player(self):
        if self.player:
            self.call(SHUTDOWN)
            com(self.player, 2)
            self.player = c_void_p()

    def paintEvent(self, _):
        if self.state() < PLAYING:  # nothing to show yet
            user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
            user32.GetDC.restype = gdi32.GetStockObject.restype = c_void_p
            wnd, area = c_void_p(int(self.winId())), (c_int * 4)()
            dc = c_void_p(user32.GetDC(wnd))
            user32.GetClientRect(wnd, byref(area))
            user32.FillRect(dc, byref(area), c_void_p(gdi32.GetStockObject(4)))  # BLACK_BRUSH
            user32.ReleaseDC(wnd, dc)
        self.call(REDRAW)

    def resizeEvent(self, _):
        self.setMask(QRegion(smooth_rrect(QRectF(self.rect()), ui.s(20)).toFillPolygon().toPolygon()))
        self.call(REDRAW)


class Stage(QWidget):
    """Keeps the video 16:9, so its rounded corners sit on the picture and not on black bars.
    shortcut: 16:9 only, read the clip's own size (GetNativeVideoSize) for an ultrawide screen."""

    def __init__(self, video):
        super().__init__()
        self.video = video
        video.setParent(self)
        self.setMinimumSize(480, 270)

    def resizeEvent(self, _):
        rim = round(ui.s(10)) if st.now["deck"] else 0
        w = min(self.width() - 2 * rim, (self.height() - 2 * rim) * 16 // 9)
        self.video.setGeometry((self.width() - w) // 2, rim, w, w * 9 // 16)

    def refit(self):
        self.resizeEvent(None)

    def paintEvent(self, _):
        if st.now["deck"]:  # the tube's dark frame
            rim = round(ui.s(10))
            fill(ui._painter(self), self.video.geometry().adjusted(-rim, -rim, rim, rim), ui.s(28), st.SCREEN)


# ---- controls -------------------------------------------------------------------------------------------
class Keyed:
    """Keyboard use for the Island's mouse-only controls: Tab reaches them, Enter and Space press them."""

    def keyed(self):
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        return self

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.isEnabled():
            self.clicked.emit()
        else:
            e.ignore()


class Btn(Keyed, ui.IBtn):
    def __init__(self, text="", icon="", kind="chip", tip=""):
        super().__init__(text, icon, kind)
        self.keyed()
        if tip:
            self.setToolTip(tip)

    def refit(self):
        _, _, px, weight, _, _ = ui._KINDS[self._kind]
        self._font = ui.font(px, weight)
        self._fm = QFontMetricsF(self._font)
        self._resize()

    def _colors(self):
        if self._kind in ("primary", "round"):
            return ui._mix(st.now["button"], ui.HOVER["paper"], self._hov.pos), st.now["on_button"]
        return super()._colors()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.hasFocus():
            ring(ui._painter(self), self.rect(), self.height() / 2, self._colors()[1])


class SlideTabs(QWidget):
    """One track, one blue pill that slides to the picked label."""
    picked = Signal(int)

    def __init__(self, labels, index=0, name="Tabs", height=36, pad=18):
        super().__init__()
        self.labels, self.index = labels, index
        self.setAccessibleName(name)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edge, self.tall, self.pad = ui.s(3), height, pad
        self.measure()
        self.x_, self.w_ = (ui.Spring(self, v, 20, 0.72) for v in self.boxes[index])
        for sp in (self.x_, self.w_):
            sp.changed.connect(self.update)
        self.describe()

    def measure(self):
        self.bold, self.plain = ui.font(13, W.DemiBold), ui.font(13, W.Medium)
        x, self.boxes = self.edge, []
        for t in self.labels:
            w = QFontMetricsF(self.bold).horizontalAdvance(t) + 2 * ui.s(self.pad)
            self.boxes.append((x, w))
            x += w
        self.setFixedSize(math.ceil(x + self.edge), round(ui.s(self.tall)))

    def refit(self):
        self.measure()
        self.x_.to(self.boxes[self.index][0])
        self.w_.to(self.boxes[self.index][1])

    def describe(self):
        self.setAccessibleDescription(f"{self.labels[self.index]}, {self.index + 1} of {len(self.labels)}")

    def set(self, i, tell=False):
        i = max(0, min(len(self.labels) - 1, i))
        if i != self.index:
            self.index = i
            self.x_.to(self.boxes[i][0])
            self.w_.to(self.boxes[i][1])
            self.describe()
            self.update()
            if tell:
                self.picked.emit(i)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.set(next((i for i, (x, w) in enumerate(self.boxes) if e.position().x() < x + w), len(self.boxes) - 1), True)

    def keyPressEvent(self, e):
        to = {Qt.Key.Key_Left: self.index - 1, Qt.Key.Key_Right: self.index + 1, Qt.Key.Key_Home: 0, Qt.Key.Key_End: 99}.get(e.key())
        e.ignore() if to is None else self.set(to, True)

    def paintEvent(self, _):
        p = ui._painter(self)
        r = QRectF(self.rect())
        track = smooth_rrect(r, r.height() / 2)
        fill(p, r, r.height() / 2, ui.SURFACE)
        p.setClipPath(track)
        pill = QRectF(self.x_.pos, self.edge, self.w_.pos, r.height() - 2 * self.edge)
        fill(p, pill, pill.height() / 2, ui.ACCENT)
        for i, (x, w) in enumerate(self.boxes):
            on = max(0.0, min(pill.right(), x + w) - max(pill.left(), x)) / w
            p.setFont(self.bold if i == self.index else self.plain)
            p.setPen(ui._mix(ui.PAPER, st.now["on_accent"], on * 2 - 0.5))
            p.drawText(QRectF(x, 0, w, r.height()), ui.CENTER, self.labels[i])
        if self.hasFocus():
            p.setClipping(False)
            ring(p, r, r.height() / 2, inset=1)


class Label(QLabel):
    """Words in one of the look's colors: "text", "muted" or "accent"."""

    def __init__(self, text="", px=13, weight=W.Normal, color="text", wrap=False):
        super().__init__(text)
        self.spec, self.color = (px, weight), color
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(wrap)
        self.refit()

    def refit(self):
        self.setFont(self.letters())
        self.setStyleSheet(f"color: {self.ink().name()}; background: transparent;")

    def letters(self):
        return ui.font(*self.spec, tabular=True)

    def ink(self):
        return st.now[self.color]


class Title(Label):
    def __init__(self, text="", px=22, weight=W.DemiBold, color="text"):
        super().__init__(text, px, weight, color)

    def letters(self):
        return sign(*self.spec)


class Counter(Title):
    """The time. On a tape deck it is lit digits in a dark window."""

    def refit(self):
        super().refit()
        self.setContentsMargins(*(round(ui.s(v)) for v in ((12, 6, 12, 6) if st.now["deck"] else (0, 0, 0, 0))))

    def letters(self):
        if not st.now["deck"]:
            return super().letters()
        f = ui.font(16, W.DemiBold)
        f.setFamilies(["Cascadia Mono", "Consolas"])
        return f

    def ink(self):
        return st.readable(st.now["accent"], st.SCREEN, 4.5) if st.now["deck"] else super().ink()

    def paintEvent(self, e):
        if st.now["deck"]:
            fill(ui._painter(self), self.rect(), ui.s(8), st.SCREEN)
        super().paintEvent(e)


class Tick(Keyed, ui._Ctl):
    """The circle on a clip that picks it for the three cuts."""

    def __init__(self, parent):
        super().__init__(parent)
        self.on = False
        self.setFixedSize(round(ui.s(36)), round(ui.s(44)))
        self.setToolTip("Pick this clip")
        self.setAccessibleName("Pick this clip")
        self.keyed()

    def paintEvent(self, _):
        p = ui._painter(self)
        self._apply_press(p)
        d = ui.s(20)
        r = QRectF((self.width() - d) / 2, (self.height() - d) / 2, d, d)
        if self.on:
            p.setPen(ui.NOPEN)
            p.setBrush(ui.PAPER)
            p.drawEllipse(r)
            px = round(ui.s(14))
            p.drawPixmap(QPointF(round(r.center().x() - px / 2), round(r.center().y() - px / 2)), ui.icon_pixmap("check", ui.INK, px, self.devicePixelRatioF()))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ui._mix(ui.RAIL_DIM, ui.PAPER, self._hov.pos), 1.5))
            p.drawEllipse(r.adjusted(1, 1, -1, -1))
        if self.hasFocus():
            ring(p, self.rect(), ui.s(12), inset=2)


class ClipRow(Keyed, ui._Ctl):
    """One clip: its picture, the game or what it was made into, the time and the length. The first of a day carries the day."""

    def __init__(self, m):
        super().__init__()
        self.m, self.current, self.pix, self.day, self.top = m, False, None, "", 0
        self.title = kind(m) if kind(m) != "Clip" else game(m) or "Clip"
        self.sub, self.long = when(m["created"])[1], clock(m.get("duration") or 0)
        self.cut = m.get("reason") in ("combine", "trim")
        self.setAccessibleName(f"{self.title}, {', '.join(when(m['created']))}, {self.long}")
        self.keyed()
        self.tick = Tick(self)
        self.start_day("")

    def start_day(self, day):
        self.day, self.top = day, round(ui.s(36)) if day else 0
        self.setFixedHeight(round(ui.s(64)) + self.top)
        self.place()
        self.update()

    def place(self):
        self.tick.move(self.width() - self.tick.width() - round(ui.s(4)), self.top + (self.height() - self.top - self.tick.height()) // 2)

    def resizeEvent(self, _):
        self.place()

    def keyPressEvent(self, e):
        e.ignore() if e.key() == Qt.Key.Key_Space else super().keyPressEvent(e)  # Space is play and pause

    def paintEvent(self, _):
        p, fonts = ui._painter(self), (plain(13, W.Medium), plain(12), sign(14))
        if self.day:
            p.setFont(sign(16))
            p.setPen(ui.PAPER)
            p.drawText(QRectF(ui.s(8), 0, self.width(), self.top - ui.s(4)), ui.VCENTER_L, self.day)
        r = QRectF(self.rect()).adjusted(0, self.top, 0, 0)
        fill(p, r, ui.s(14), ui.SURFACE2 if self.current else ui._alpha(ui.SURFACE, ui.SURFACE.alpha() * self._hov.pos))
        pad = ui.s(8)
        x, y, h = pad, r.top() + pad, r.height() - 2 * pad
        w = h * 16 / 9
        if self.cut:  # sliced like the logo, one half slipped down
            slip, at, gap = ui.s(1.5), w * 0.56, ui.s(3)
            shapes = [piece(x, y - slip, at, h, ui.s(6), right=True), piece(x + at + gap - h * LEAN, y + slip, w - at - gap + h * LEAN, h, ui.s(6), left=True)]
        else:
            shapes = [smooth_rrect(QRectF(x, y, w, h), ui.s(8))]
        for shape in shapes:
            if self.pix:
                picture(p, shape, QRectF(x, y - 2, w, h + 4), self.pix)
            else:
                p.fillPath(shape, ui.SURFACE)
        x += w + ui.s(12)
        room = self.tick.x() - x
        long = QFontMetricsF(fonts[2]).horizontalAdvance(self.long)
        for text, f, color, dy, wide in ((self.title, fonts[0], ui.PAPER, 13, room), (self.sub, fonts[1], ui.MUTED, 32, room - long)):
            p.setFont(f)
            p.setPen(color)
            p.drawText(QRectF(x, r.top() + ui.s(dy), wide, ui.s(18)), ui.VCENTER_L, QFontMetricsF(f).elidedText(text, Qt.TextElideMode.ElideRight, wide))
        p.setFont(fonts[2])
        p.drawText(QRectF(x + room - long, r.top() + ui.s(32), long + 1, ui.s(18)), ui.VCENTER_L, self.long)
        if self.hasFocus():
            ring(p, r, ui.s(14), inset=1)


# What each cut does, drawn as clips above and the result below: (start, end, kept) in hundredths, and a new list for each video
SKETCH = {"edit": ([[(0, 18, 0), (18, 38, 1), (38, 62, 0), (62, 88, 1), (88, 100, 0)]], [[(16, 38, 1), (38, 66, 1)]]),
          "clip": ([[(0, 18, 0), (18, 38, 1), (38, 62, 0), (62, 88, 1), (88, 100, 0)]], [[(12, 34, 1)], [(58, 86, 1)]]),
          "montage": ([[(0, 12, 0), (12, 30, 1)], [(37, 52, 1), (52, 63, 0)], [(70, 79, 0), (79, 100, 1)]], [[(12, 34, 1), (34, 53, 1), (53, 78, 1)]])}


class CutButton(Keyed, ui._Ctl):
    """One piece of the white bar: its name, what it will do right now, and a sketch of that."""

    def __init__(self, do, name, left, right):
        super().__init__()
        self.do, self.name, self.what, self.left, self.right = do, name, "", left, right
        self.keyed()

    def say(self, what):
        self.what = what
        self.setAccessibleName(f"{self.name}: {what}")
        self.update()

    def resizeEvent(self, _):  # clicks belong to the leaning shape, up to the middle of the gap
        g, w, h = ui.s(3), self.width(), self.height()
        self.setMask(QRegion(piece(-g if self.left else 0, 0, w + g * (self.left + self.right), h, 0.1, self.left, self.right, 0.1).toFillPolygon().toPolygon()))

    def paintEvent(self, _):
        p = ui._painter(self)
        p.setOpacity(1 if self.isEnabled() else 0.4)
        self._apply_press(p)
        w, h = self.width(), self.height()
        p.fillPath(piece(0, 0, w, h, ui.s(18), self.left, self.right, ui.s(4)), ui._mix(st.now["button"], ui.HOVER["paper"], self._hov.pos))
        x = ui.s(20) + (h * LEAN * 0.7 if self.left else 0)
        end = w - ui.s(18) - (h * LEAN * 0.7 if self.right else 0)
        for text, f, color, y in ((self.name, sign(19), st.now["on_button"], 10), (self.what, plain(12), ui._mix(st.now["on_button"], st.now["button"], 0.29), 33)):
            p.setFont(f)
            p.setPen(color)
            p.drawText(QRectF(x, ui.s(y), end - x, ui.s(22)), ui.VCENTER_L, QFontMetricsF(f).elidedText(text, Qt.TextElideMode.ElideRight, end - x))
        wide = ui.s(66)
        if self.parent().width() > ui.s(740):  # a narrow window only has room for the words
            for bars, y in zip(SKETCH[self.do], (19, 36)):
                self.bars(p, bars, end - wide, ui.s(y), wide, ui.s(9))
        if self.hasFocus():
            p.setPen(QPen(st.now["on_button"], 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(piece(4, 4, w - 8, h - 8, ui.s(15), self.left, self.right, ui.s(3)))

    def bars(self, p, bars, x, y, wide, h):
        for bar in bars:
            for i, (a, b, kept) in enumerate(bar):
                first, last = i == 0, i == len(bar) - 1
                lap = 0 if last else h * LEAN - 1.5  # neighbours share the leaning edge, a hair apart
                p.fillPath(piece(x + a * wide / 100, y, (b - a) * wide / 100 + lap, h, 2, not first, not last, 0.5), st.now["on_button"] if kept else ui._mix(st.now["on_button"], st.now["button"], 0.77))


class CutBar(QWidget):
    """The three cuts as one bar, sliced twice at the logo's angle. Their widths follow what they have to say."""
    SHARE = (0.32, 0.34, 0.34)

    def __init__(self, buttons):
        super().__init__()
        self.buttons = buttons
        for b in buttons:
            b.setParent(self)

    def gap(self):
        return round(ui.s(34 if st.now["stripes"] else 6))  # room for the stripes between the pieces

    def refit(self):
        self.resizeEvent(None)

    def paintEvent(self, _):
        p, h, edge = ui._painter(self), self.height(), ui.s(6)
        for b in self.buttons[:-1] if st.now["stripes"] else ():
            stripes(p, b.geometry().right() + 1 - h * LEAN + edge, 0, (self.gap() - 2 * edge) / len(st.now["stripes"]), h)

    def resizeEvent(self, _):
        w, h, gap = self.width(), self.height(), self.gap()
        lean, x = round(h * LEAN), 0
        room = w + 2 * lean - 2 * gap
        for i, b in enumerate(self.buttons):
            wide = round(room * self.SHARE[i]) if i < 2 else w - x
            b.setGeometry(x, 0, wide, h)
            x += wide - lean + gap


class Cap(Keyed, ui._Ctl):
    """A key, drawn as one."""

    def __init__(self, text, px=15, tip=""):
        super().__init__()
        self.px = px
        self.keyed()
        self.setText(text)
        if tip:
            self.setToolTip(tip)

    def refit(self):
        self.setText(self._text)

    def setText(self, text):
        self._text = text
        self.setAccessibleName(text)
        h = ui.s(self.px * 2.5)
        self.setFixedSize(round(max(h * 1.08, QFontMetricsF(sign(self.px)).horizontalAdvance(text) + ui.s(self.px * 1.7))), round(h))
        self.update()

    def paintEvent(self, _):
        p = ui._painter(self)
        r, low = QRectF(self.rect()), self.height() * 0.1
        down = low * (1 - max(0.0, self._press.pos)) * 8  # pressing it moves the key, like a real one
        fill(p, r, self.height() * 0.24, ui._mix(st.now["button"], st.BLACK, 0.71))
        face = r.adjusted(0, min(low, down), 0, -low + min(low, down))
        fill(p, face, self.height() * 0.24, ui._mix(st.now["button"], ui.HOVER["paper"], self._hov.pos))
        p.setFont(sign(self.px))
        p.setPen(st.now["on_button"])
        p.drawText(face, ui.CENTER, self._text)
        if self.hasFocus():
            ring(p, face, self.height() * 0.24, st.now["on_button"])


class Card(QWidget):
    def __init__(self, radius=22):
        super().__init__()
        self.radius = radius

    def paintEvent(self, _):
        fill(ui._painter(self), self.rect(), ui.s(self.radius), ui.SURFACE)


class Working(Card):
    """Takes the bar's place while a cut runs: what it is doing, a moving bar and Cancel."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(round(ui.s(68)))
        self.text, self.took, self.stop = Title("", 19), Title("", 15, color="muted"), Btn("Stop")
        lay = QHBoxLayout(self)
        self.refit()
        lay.addWidget(self.text)
        lay.addSpacing(round(ui.s(12)))
        lay.addWidget(self.took)
        lay.addStretch(1)
        lay.addWidget(self.stop)
        self.began, self.timer = 0.0, QTimer(self, interval=33)
        self.timer.timeout.connect(self.tick)

    def refit(self):
        self.layout().setContentsMargins(*(round(ui.s(v)) for v in ((112, 4, 18, 4) if st.now["deck"] else (22, 6, 18, 18))))

    def tape(self, p):
        """A cassette whose reels turn while the job runs."""
        w, h = ui.s(78), ui.s(50)
        r = QRectF(ui.s(18), (self.height() - h) / 2, w, h)
        fill(p, r, ui.s(7), st.now["button"])
        band = ui.s(3)
        for i, color in enumerate(st.now["stripes"]):
            p.fillRect(QRectF(r.left() + ui.s(6), r.top() + ui.s(6) + i * band, w - ui.s(12), band + 0.5), QColor(color))
        glass = QRectF(r.left() + ui.s(12), r.top() + ui.s(21), w - ui.s(24), ui.s(21))
        fill(p, glass, glass.height() / 2, st.SCREEN)
        turn = 0 if ui.REDUCED_MOTION else (time.monotonic() - self.began) * 150 % 360
        for x in (glass.left() + glass.height() / 2, glass.right() - glass.height() / 2):
            p.save()
            p.translate(x, glass.center().y())
            p.rotate(-turn)
            p.setPen(QPen(st.now["back"], ui.s(2.5)))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(0, 0), ui.s(6.5), ui.s(6.5))
            for _ in range(3):
                p.rotate(120)
                p.drawLine(QPointF(0, ui.s(3.2)), QPointF(0, ui.s(6)))
            p.restore()

    def start(self):
        self.began = time.monotonic()
        self.timer.start()

    def tick(self):
        self.took.setText(clock(time.monotonic() - self.began))
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = ui._painter(self)
        if st.now["deck"]:
            return self.tape(p)
        x, w, h = ui.s(22), self.width() - 2 * ui.s(22), ui.s(4)
        bar = QRectF(x, self.height() - ui.s(16), w, h)
        fill(p, bar, h, ui.RAIL_TRACK)
        p.setClipPath(smooth_rrect(bar, h))
        seg = w * 0.3
        at = 0.35 * w if ui.REDUCED_MOTION else (time.monotonic() * 0.45 % 1) * (w + seg) - seg
        p.fillPath(piece(x + at, bar.top(), seg, h, 0, True, True, 0.5), ui.ACCENT)


class Strip(ui.Seekbar):
    """The clip as a strip of its own frames, to click or drag through. What hasn't played yet is darker, and a ribbon
    hangs over each bookmark: click one to go there. The arrow keys jump 5 seconds, or with Shift to the next bookmark."""
    FRAMES = 10

    def __init__(self):
        super().__init__()
        self.marks, self.length, self.pix, self.over = [], 0.0, None, None
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)

    def resizeEvent(self, _):
        self.setFixedHeight(round(self.width() * 9 / 16 / self.FRAMES))

    def at(self, mark):
        return 2 + mark / self.length * (self.width() - 4)

    def ribbon(self, pos):
        """The bookmark whose ribbon is under the mouse."""
        near = [m for m in self.marks if abs(self.at(m) - pos.x()) <= ui.s(9)] if self.length and pos.y() <= ui.s(24) else []
        return min(near, key=lambda m: abs(self.at(m) - pos.x()), default=None)

    def jump(self, t):
        self.setValue(t / self.length)
        self.changed.emit(self._v)

    def mousePressEvent(self, e):
        m = self.ribbon(e.position())
        if m is None:
            super().mousePressEvent(e)
        elif e.button() == Qt.MouseButton.LeftButton:
            self.jump(m)

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        m = self.ribbon(e.position())
        if m != self.over:
            self.over = m
            self.setToolTip("" if m is None else f"Bookmark {self.marks.index(m) + 1} of {len(self.marks)}, at {clock(m)}")
            self.update()

    def leaveEvent(self, _):
        self.over = None
        self.update()

    def keyPressEvent(self, e):
        by = {Qt.Key.Key_Left: -5, Qt.Key.Key_Right: 5}.get(e.key())
        if by and self.length and e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            here = self._v * self.length
            ahead = [m for m in self.marks if m > here + 0.3] if by > 0 else [m for m in reversed(self.marks) if m < here - 0.3]
            return self.jump(ahead[0]) if ahead else None
        if by and self.length:
            self.setValue(self._v + by / self.length)
            self.changed.emit(self._v)
        else:
            e.ignore()

    def paintEvent(self, _):
        p = ui._painter(self)
        r = QRectF(self.rect())
        shape, at = smooth_rrect(r, ui.s(10)), 2 + self._v * (r.width() - 4)
        p.fillPath(shape, ui._mix(ui.INK, ui.PAPER, 0.11))
        if self.pix:
            picture(p, shape, r, self.pix)
        rest = QPainterPath()
        rest.addRect(r.adjusted(at, 0, 0, 0))
        p.fillPath(shape.intersected(rest), QColor(0, 0, 0, 150))
        p.fillRect(QRectF(at - 1.5, 0, 3, r.height()), max(ui.PAPER, ui.INK, key=st.light))
        for m in self.marks if self.length else ():
            grow = ui.s(2) if m == self.over else 0
            x, w, h = self.at(m), ui.s(6.5) + grow / 2, ui.s(20) + grow
            flag = soft([(x - w, -4, 1), (x + w, -4, 1), (x + w, h, 1.5), (x, h - ui.s(5), 1), (x - w, h, 1.5)])
            p.setPen(QPen(st.now["on_accent"], 1.5))
            p.setBrush(ui.ACCENT)
            p.drawPath(flag)
        if self.hasFocus():
            ring(p, r, ui.s(10), inset=1)


class Frames(QRunnable):
    """Takes pictures out of a clip, side by side in one file kept in thumbs\\, and says when they are there."""

    def __init__(self, m, count, done):
        super().__init__()
        self.m, self.count, self.done = m, count, done

    def run(self):
        out = os.path.join(THUMBS, self.m["id"] + (".png" if self.count == 1 else "-strip.png"))
        if not os.path.exists(out):
            os.makedirs(THUMBS, exist_ok=True)
            long, look = self.m.get("duration") or 0, []
            for i in range(self.count):  # one jump each, to a whole frame near it, so a half-hour recording is as quick as a clip
                look += ["-threads", "1", "-an", "-skip_frame", "nokey", "-noaccurate_seek", "-ss", f"{(i + 0.5) / self.count * long:.2f}", "-i", self.m["file"]]
            small = "".join(f"[{i}:v]scale=192:108[f{i}];" for i in range(self.count))
            join = "".join(f"[f{i}]" for i in range(self.count)) + (f"hstack={self.count}" if self.count > 1 else "copy")
            # montages from before Dec 2026 have no whole frames to jump to: those get read from start to end
            through = ["-an", "-i", self.m["file"], "-vf", f"fps={self.count / max(long, 0.1):.5f},scale=192:108,tile={self.count}x1"]
            for how in ([*look, "-filter_complex", small + join], through):
                if not os.path.exists(out):
                    subprocess.run([ct.FFMPEG, "-v", "error", "-y", *how, "-frames:v", "1", out], creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, capture_output=True)
        try:
            self.done.emit(self.m["id"], out)
        except (RuntimeError, TypeError):
            pass  # the window closed meanwhile


class NoClips(QWidget):
    """What the Clips page shows before there is a clip: the key to press, and a way to start if Kiru is off."""

    def __init__(self):
        super().__init__()
        self.key, self.head, self.more = Cap("F9", 40), Title("", 30), Label("", 15, color="muted", wrap=True)
        self.key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.key.setCursor(Qt.CursorShape.ArrowCursor)
        self.more.setFixedWidth(round(ui.s(460)))
        self.begin = Btn("Start recording", kind="primary")
        self.begin.clicked.connect(lambda: subprocess.Popen([ct.VIEWER, "tray"], cwd=HERE))
        words = box(QVBoxLayout, self.head, self.more, self.begin, gap=12)
        self.setLayout(box(QVBoxLayout, None, box(QHBoxLayout, self.key, words, None, gap=32), None, None, margins=(72, 0, 0, 0)))
        words.setAlignment(self.begin, Qt.AlignmentFlag.AlignLeft)
        self.layout().itemAt(1).layout().setAlignment(self.key, Qt.AlignmentFlag.AlignTop)

    def tell(self, a):
        keys, on = (a.get("keys") or {}).get("clip") or [], bool(a.get("recording"))
        self.key.setText(key_name(keys[0]) if keys else "?")
        self.begin.setVisible(not on)
        if not keys:
            self.head.setText("Choose a key for clips")
            self.more.setText("Settings, under Keys. After that, press it in a game when something good happens.")
        elif on:
            self.head.setText(f"Press {key_name(keys[0])} in a game")
            self.more.setText(f"It saves the {a.get('clip_seconds', 30)} seconds that just happened, and the clip shows up here.")
        else:
            self.head.setText("Kiru is off")
            self.more.setText(f"Start it and leave it running while you play. Then {key_name(keys[0])} saves the {a.get('clip_seconds', 30)} seconds that just happened.")


class Scroll(QScrollArea):
    def refit(self):
        t = ui.PAPER
        bar = ui.SCROLLBAR.replace("rgba(255,255,255,", f"rgba({t.red()},{t.green()},{t.blue()},")
        self.setStyleSheet("QScrollArea { background: transparent; }" + bar)


def scroll(inner):
    area = Scroll()
    area.setWidget(inner)
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    area.refit()
    inner.setAutoFillBackground(False)
    area.viewport().setAutoFillBackground(False)
    return area


def box(kind_, *items, gap=8, margins=(0, 0, 0, 0)):
    lay = kind_()
    lay.setSpacing(round(ui.s(gap)))
    lay.setContentsMargins(*(round(ui.s(m)) for m in margins))
    for it in items:
        lay.addStretch(1) if it is None else lay.addLayout(it) if isinstance(it, QLayout) else lay.addWidget(it)
    return lay


def run(owner, args, done):
    """Run kiru-cli without blocking the window; done(answer) gets its JSON, or {"error": ...}."""
    p = QProcess(owner)

    def finish(*_):
        try:
            answer = json.loads(bytes(p.readAllStandardOutput()).decode("utf-8", "replace"))
        except ValueError:
            answer = {"error": f"{os.path.basename(ct.CLI)} gave no answer"}
        p.deleteLater()
        done(answer)
    p.finished.connect(finish)
    p.errorOccurred.connect(lambda e: finish() if e == QProcess.ProcessError.FailedToStart else None)
    p.start(ct.CLI, args)


# ---- clips page -----------------------------------------------------------------------------------------
SIDE = round(ui.s(300))


class ClipsPage(QWidget):
    thumbed, stripped, opened = Signal(str, str), Signal(str, str), Signal(str, str)

    def __init__(self):
        super().__init__()
        self.rows, self.now, self.seen, self.length = {}, None, None, 0.0
        self.want, self.hold = None, 0.0  # a place on the bar to jump to, and until when the bar is left alone after it
        self.job, self.lines, self.made, self.doing, self.job_began = None, [], [], "", 0.0
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.thumbed.connect(self.show_thumb)
        self.stripped.connect(self.show_strip)

        self.list = QWidget()
        self.col = box(QVBoxLayout, gap=4, margins=(0, 0, 6, 0))
        self.col.addStretch(1)
        self.list.setLayout(self.col)
        self.picked, self.clear = Label("", 12, color="muted"), Btn("Pick none")
        self.clear.clicked.connect(self.untick)
        side = QWidget()
        side.setFixedWidth(SIDE)
        self.area = scroll(self.list)
        head = box(QHBoxLayout, self.picked, None, self.clear, margins=(8, 0, 8, 0))
        side.setLayout(box(QVBoxLayout, head, self.area))
        hold = self.clear.sizePolicy()
        hold.setRetainSizeWhenHidden(True)  # so the list doesn't jump when it appears
        self.clear.setSizePolicy(hold)

        self.video, self.bar = Video(), Strip()
        self.play = Btn(icon="play", kind="round", tip="Play")
        step = Btn(icon="frame", kind="ghost", tip="One frame forward")
        self.time = Counter("0:00 / 0:00", 18, W.Medium)
        self.speeds = [0.25, 0.5, 1.0, 2.0]
        speed = SlideTabs(["\u00bcx", "\u00bdx", "1x", "2x"], 2, "Speed", 30, 9)
        film, folder = Btn("FilmCraft"), Btn("Show file")
        film.setToolTip("Edit your newest clips in FilmCraft")
        film.setVisible(os.path.exists(os.path.join(ct.config().get("filmcraft_dir") or r"C:\Program Files\FilmCraft", "filmcraft.exe")))
        ribbon = Btn(icon="ribbon", kind="ghost", tip="Bookmark this moment (B)")
        ribbon.clicked.connect(self.mark)
        self.play.clicked.connect(self.toggle)
        self.video.clicked.connect(lambda: self.now and self.toggle())
        step.clicked.connect(lambda: self.video.call(STEP))
        speed.picked.connect(lambda i: self.video.set_rate(self.speeds[i]))
        film.clicked.connect(lambda: subprocess.Popen([ct.VIEWER, "edit"], cwd=HERE))
        folder.clicked.connect(lambda: self.now and subprocess.Popen(f'explorer /select,"{self.now["file"]}"'))
        self.bar.changed.connect(self.drag)

        self.cuts = {"edit": CutButton("edit", "Edit down", False, True), "clip": CutButton("clip", "Clip", True, True),
                     "montage": CutButton("montage", "Montage", True, False)}
        for do, b in self.cuts.items():
            b.clicked.connect(lambda do=do: self.start(do))
        self.working = Working()
        self.working.stop.clicked.connect(self.cancel)
        self.tray = QStackedWidget()
        self.tray.addWidget(CutBar(list(self.cuts.values())))
        self.tray.addWidget(self.working)
        self.tray.setFixedHeight(round(ui.s(68)))
        self.note = Label("", 13, color="muted")
        controls = box(QHBoxLayout, self.play, step, ribbon, self.time, None, speed, film, folder, gap=8)
        right = box(QVBoxLayout, self.bar, controls, self.tray, self.note, gap=12)
        right.insertWidget(0, Stage(self.video), 1)
        full, self.none, self.stage = QWidget(), NoClips(), QStackedWidget()
        full.setLayout(box(QHBoxLayout, side, gap=16))
        full.layout().addLayout(right, 1)
        self.stage.addWidget(full)
        self.stage.addWidget(self.none)
        self.setLayout(box(QVBoxLayout, self.stage))

        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self.tick)
        self.watch = QTimer(self, interval=1500)
        self.watch.timeout.connect(self.refresh)

    # -- list
    def refresh(self):
        """Relist when a clip came or went."""
        stamp = [os.stat(d).st_mtime_ns if os.path.isdir(d) else 0 for d in (RAW, ct.VAL)]
        if stamp == self.seen:
            return
        self.seen = stamp
        found = clips()
        keep = {m["id"] for m in found}
        for gone in set(self.rows) - keep:
            self.rows.pop(gone).deleteLater()
        for i, m in enumerate(found):
            row = self.rows.get(m["id"])
            if not row:
                row = self.rows[m["id"]] = ClipRow(m)
                row.clicked.connect(lambda _=False, i=m["id"]: self.open(i))
                row.tick.clicked.connect(lambda _=False, r=row: self.tick_row(r))
                self.pool.start(Frames(m, 1, self.thumbed))
            if self.col.indexOf(row) != i:
                self.col.insertWidget(i, row)
            day = when(m["created"])[0]
            row.start_day("" if i and when(found[i - 1]["created"])[0] == day else day)
        self.order = [m["id"] for m in found]
        self.stage.setCurrentIndex(0 if found else 1)
        if not self.now or self.now["id"] not in keep:
            self.now = None
            if found:
                self.open(self.order[0], play=False)
            else:
                self.opened.emit("", "")
        self.words()

    def show_thumb(self, i, file):
        if i in self.rows:
            pix = QPixmap(file)
            self.rows[i].pix = None if pix.isNull() else pix
            self.rows[i].update()

    def show_strip(self, i, file):
        if self.now and self.now["id"] == i:
            pix = QPixmap(file)
            self.bar.pix = None if pix.isNull() else pix
            self.bar.update()

    def ticked(self):
        return [i for i in reversed(self.order) if self.rows[i].tick.on] if self.rows else []

    def tick_row(self, row):
        row.tick.on = not row.tick.on
        row.tick.setAccessibleDescription("picked" if row.tick.on else "")
        row.tick.update()
        self.words()

    def untick(self):
        for r in self.rows.values():
            r.tick.on = False
            r.tick.update()
        self.words()

    def words(self):
        """Say what each cut will work on."""
        n = len(self.ticked())
        self.picked.setText(f"{n} picked" if n else "Tick clips to cut several at once")
        self.clear.setVisible(n > 0)
        them = f"{n} clip" + "s" * (n > 1)
        self.cuts["edit"].say(f"Good parts of {them}" if n else "Keep the good parts")
        self.cuts["clip"].say(f"Each part of {them}" if n else "Save each good part")
        self.cuts["montage"].say(f"Best of {them}" if n else "Best of your new clips")

    # -- player
    def open(self, i, play=True):
        old = self.now and self.rows.get(self.now["id"])
        self.now = self.rows[i].m
        for r in (old, self.rows[i]):
            if r:
                r.current = r is self.rows[i]
                r.update()
        self.length, self.want = 0.0, None
        self.bar.marks, self.bar.length, self.bar.pix = self.marks(), 0.0, None
        self.bar.setValue(0)
        self.pool.start(Frames(self.now, Strip.FRAMES, self.stripped), 1)  # before any thumbnails still waiting
        self.opened.emit(self.rows[i].title, ", ".join(when(self.now["created"])))
        self.area.ensureWidgetVisible(self.rows[i], 0, 40)
        if not self.video.load(self.now["file"], play):
            self.say("Windows can't play this clip.")

    def toggle(self):
        self.video.still = False
        self.video.call(MUTE, (c_int, 0))
        if self.video.state() == PLAYING:
            self.video.call(PAUSE)
        else:
            if self.length and self.video.seconds(POSITION) >= self.length - 0.2:
                self.video.seek(0)
            self.video.call(PLAY)

    def marks(self):
        """The open clip's bookmarks: the ones from its recording, and the ones added here (kept in marks.json)."""
        return sorted({*(self.now.get("bookmarks") or []), *read_marks().get(self.now["id"], [])})

    def mark(self):
        """Bookmark the moment on screen, or take away the one you added there."""
        if not (self.now and self.length):
            return
        at, every = round(self.bar.value() * self.length, 1), read_marks()
        mine = every.get(self.now["id"], [])
        near = [m for m in mine if abs(m - at) < 1]
        every[self.now["id"]] = [m for m in mine if m not in near] if near else sorted([*mine, at])
        st.write(MARKS, every)
        self.bar.marks = self.marks()
        self.bar.update()
        self.say(f"Bookmark at {clock(near[0] if near else at)} " + ("removed." if near else "added."))

    def drag(self, v):
        self.want, self.hold = v * self.length, time.monotonic() + 0.3

    def tick(self):
        self.video.settle()
        if self.want is not None:
            self.video.seek(self.want)
            self.want = None
        self.length = self.bar.length = self.video.seconds(LENGTH)
        state = self.video.state()
        at = 0 if self.video.still else self.length if state == 1 else min(self.video.seconds(POSITION), self.length)  # 1: stopped at the end
        if self.length and time.monotonic() > self.hold:
            self.bar.setValue(at / self.length)
        text = f"{clock(at)} / {clock(self.length)}"
        if len(text) != len(self.time.text()):
            QTimer.singleShot(0, self.window().fit)  # an hour long recording has a wider time
        self.time.setText(text)
        icon = "pause" if state == PLAYING and not self.video.still else "play"
        if self.play._icon != icon:
            self.play._icon = icon
            self.play.setToolTip(icon.capitalize())
            self.play.update()

    def front(self, on):
        """Only work while this page is on screen."""
        if on:
            self.refresh()
            self.timer.start()
            self.watch.start()
        else:
            self.timer.stop()
            self.watch.stop()
            self.video.call(PAUSE)

    def say(self, text):
        self.note.setText(text)
        self.note.setAccessibleName(text)

    # -- cuts
    def start(self, do):
        ids = self.ticked() or ([] if do == "montage" else [self.now["id"]])
        args = ["-u", os.path.join(HERE, "clip_time.py"), "--do", do, "--quiet"] + (["--clips", ",".join(ids)] if ids else [])
        self.job, self.lines, self.made, self.doing, self.job_began = QProcess(self), [], [], do, time.time()
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        self.job.setProcessEnvironment(env)
        self.job.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.job.readyReadStandardOutput.connect(self.read)
        self.job.finished.connect(self.finished)
        self.job.errorOccurred.connect(lambda e: self.finished(1) if e == QProcess.ProcessError.FailedToStart else None)
        self.working.text.setText("Finding your kills")
        self.working.start()
        self.tray.setCurrentWidget(self.working)
        self.say("")
        self.job.start(os.path.join(os.path.dirname(sys.executable), "python.exe"), args)

    def read(self):
        while self.job and self.job.canReadLine():
            line = bytes(self.job.readLine()).decode("utf-8", "replace").strip()
            if not line:
                continue
            self.lines.append(line)
            if text := step_of(line, self.doing):
                self.working.text.setText(text)
            if m := re.match(r"Made (\S+)", line):
                self.made.append(m[1])

    def finished(self, code, *_):
        if not self.job:
            return
        self.read()
        job, self.job = self.job, None
        job.deleteLater()
        self.working.timer.stop()
        self.tray.setCurrentIndex(0)
        self.seen = None
        self.refresh()
        self.made = [i for i in self.made if i in self.rows]
        if self.made:
            self.untick()
            self.open(self.made[0], play=self.isVisible())
        n, length = len(self.made), sum(self.rows[i].m.get("duration") or 0 for i in self.made)
        self.say(result(self.doing, code, n, length, self.lines))

    def cancel(self):
        """Stop the job and everything it started, and clear away the video it was halfway through."""
        if not self.job:
            return
        job, self.job = self.job, None
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(job.processId())], creationflags=NO_WINDOW, capture_output=True)
        job.waitForFinished(3000)
        job.deleteLater()
        for _ in range(30):  # the encoder can hold its file for a moment after it is killed
            for f in half_made(ct.VAL, self.job_began):
                try:
                    os.remove(f)
                except OSError:
                    pass
            if not half_made(ct.VAL, self.job_began):
                break
            time.sleep(0.1)
        self.working.timer.stop()
        self.tray.setCurrentIndex(0)
        old = set(self.rows)
        self.refresh()
        self.say("Stopped. What was already finished is in the list." if set(self.rows) - old else "Stopped. Nothing was changed.")


def half_made(folder, since):
    """Cuts and trims begun after `since` that never got their json: what a stopped job leaves behind."""
    if not os.path.isdir(folder):
        return []
    files = [os.path.join(folder, n) for n in os.listdir(folder) if re.search(r"-(cut|trim(-\d+)?)\.mp4$", n)]
    return [f for f in files if os.path.getctime(f) >= since and not os.path.exists(f[:-4] + ".json")]


def result(do, code, n, length, lines):
    """The one line to show when a job ends."""
    if code:
        why = next((x for x in reversed(lines) if x), "")
        return "That didn't work: " + (re.sub(r"^\w*(Error|Exit): ", "", why)[:160] or "it never started.")
    if any(x.startswith("No new clips") for x in lines):
        return "No new clips since the last montage. Tick a few and press Montage again."
    if not n:
        skipped = next((x for x in lines if "skipped, will try again" in x), None)
        if any(x.startswith("No local AI") for x in lines):
            return "Found no kills. Finding other good moments needs the local AI, which isn't set up."
        return "Couldn't read that clip." if skipped else "Found no kills, and nothing else worth keeping."
    return {"edit": f"Edited down to {clock(length)}.", "montage": f"Your montage is ready, {clock(length)} long."}.get(
        do, "Saved 1 moment." if n == 1 else f"Saved {n} moments.") + " The original clips are unchanged."


# ---- settings page --------------------------------------------------------------------------------------
class Pick(Keyed, ui._Ctl):
    """A row you can choose, with a check on the chosen one."""

    def __init__(self, text):
        super().__init__()
        self.text, self.on = text, False
        self.setFixedHeight(round(ui.s(40)))
        self.setAccessibleName(text)
        self.keyed()

    def paintEvent(self, _):
        p = ui._painter(self)
        r = QRectF(self.rect())
        fill(p, r, ui.s(12), ui.SURFACE2 if self.on else ui._alpha(ui.SURFACE, ui.SURFACE.alpha() * self._hov.pos))
        p.setFont(plain(13))
        p.setPen(ui.PAPER)
        p.drawText(r.adjusted(ui.s(14), 0, -ui.s(40), 0), ui.VCENTER_L, self.text)
        if self.on:
            px = round(ui.s(16))
            p.drawPixmap(QPointF(round(r.right() - ui.s(14) - px), round((r.height() - px) / 2)), ui.icon_pixmap("check", ui.PAPER, px, self.devicePixelRatioF()))
        if self.hasFocus():
            ring(p, r, ui.s(12), inset=1)


class StyleTile(Keyed, ui._Ctl):
    """A look, shown as a small Kiru window wearing it."""

    def __init__(self, name):
        super().__init__()
        self.name, self.look, self.on = name, st.resolve(name), False
        self.setFixedSize(round(ui.s(216)), round(ui.s(152)))
        self.setAccessibleName(self.look["name"])
        self.keyed()

    def show_look(self, own, on):
        self.look, self.on = st.resolve(self.name, own), on
        self.setAccessibleDescription("in use" if on else "")
        self.update()

    def paintEvent(self, _):
        p, c = ui._painter(self), self.look
        w, h = self.width(), ui.s(122)
        if self.on or self._hov.pos > 0.01:
            fill(p, QRectF(0, 0, w, h), ui.s(18), ui.ACCENT if self.on else ui._alpha(ui.SURFACE2, ui.SURFACE2.alpha() * self._hov.pos))
        r = QRectF(0, 0, w, h).adjusted(4, 4, -4, -4)
        fill(p, r, ui.s(15), c["back"])
        x, y, e = r.left() + ui.s(14), r.top() + ui.s(11), r.right() - ui.s(14)
        f = QFont(sign(18))
        f.setFamilies([c["titles"], "Bahnschrift", "Segoe UI"])
        f.setStretch(87 if c["titles"] == "Bahnschrift" else 100)
        p.setFont(f)
        p.setPen(c["text"])
        p.drawText(QRectF(x, y - ui.s(2), e - x, ui.s(24)), ui.VCENTER_L, "Kiru")
        fill(p, QRectF(e - ui.s(42), y + ui.s(3), ui.s(42), ui.s(15)), ui.s(8), c["accent"])
        screen = QRectF(x, y + ui.s(28), e - x, ui.s(36))
        fill(p, screen, ui.s(7), st.SCREEN if c["deck"] else ui._mix(c["back"], c["text"], 0.14))
        lean = screen.height() * LEAN
        for i, color in enumerate(c["stripes"]):
            p.fillPath(piece(screen.center().x() - ui.s(24) + i * ui.s(9), screen.top(), ui.s(9) + lean, screen.height(), 0, True, True, 0.5), QColor(color))
        bh, gap = ui.s(17), ui.s(3)
        d, third = bh * LEAN, (e - x - 2 * gap) / 3
        for i in range(3):
            p.fillPath(piece(x + i * (third + gap), screen.bottom() + ui.s(9), third + (d if i < 2 else 0), bh, ui.s(5), i > 0, i < 2, 1), c["button"])
        p.setFont(plain(13, W.DemiBold if self.on else W.Medium))
        p.setPen(ui.PAPER)
        p.drawText(QRectF(ui.s(6), h + ui.s(6), w, ui.s(20)), ui.VCENTER_L, c["name"])
        if self.hasFocus():
            ring(p, QRectF(0, 0, w, h), ui.s(18))


class Wheel(QWidget):
    """Every hue around the edge, paler toward the middle. The slider next to it sets how bright."""
    picked = Signal(QColor)

    def __init__(self):
        super().__init__()
        self.c = QColor("#FFFFFF")
        self.setFixedSize(round(ui.s(176)), round(ui.s(176)))
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAccessibleName("Color wheel")

    def set(self, c):
        """Show a color. A grey has no hue of its own, so the last one is kept."""
        self.c = QColor.fromHsvF(c.hsvHueF() if c.hsvHueF() >= 0 else max(0, self.c.hsvHueF()), c.hsvSaturationF(), c.valueF())
        self.update()

    def pick(self, hue, sat):
        # on black every hue is still black, so brighten it enough to see what was picked
        self.c = QColor.fromHsvF(hue % 1, min(1, max(0, sat)), max(0.2, self.c.valueF()))
        self.update()
        self.picked.emit(self.c)

    def mousePressEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            d = e.position() - QPointF(self.width() / 2, self.height() / 2)
            self.pick(math.atan2(-d.y(), d.x()) / math.tau, math.hypot(d.x(), d.y()) / (self.width() / 2 - 4))

    mouseMoveEvent = mousePressEvent

    def keyPressEvent(self, e):
        turn = {Qt.Key.Key_Left: (0.01, 0), Qt.Key.Key_Right: (-0.01, 0), Qt.Key.Key_Up: (0, 0.04), Qt.Key.Key_Down: (0, -0.04)}.get(e.key())
        e.ignore() if turn is None else self.pick(max(0, self.c.hsvHueF()) + turn[0], self.c.hsvSaturationF() + turn[1])

    def paintEvent(self, _):
        p, mid, r = ui._painter(self), QPointF(self.width() / 2, self.height() / 2), self.width() / 2 - 4
        hues, pale = QConicalGradient(mid, 0), QRadialGradient(mid, r)
        for i in range(13):
            hues.setColorAt(i / 12, QColor.fromHsvF(i / 12 % 1, 1, 1))
        pale.setColorAt(0, QColor(255, 255, 255))
        pale.setColorAt(1, QColor(255, 255, 255, 0))
        p.setPen(ui.NOPEN)
        for g in (hues, pale):
            p.setBrush(g)
            p.drawEllipse(mid, r, r)
        a, d = max(0, self.c.hsvHueF()) * math.tau, self.c.hsvSaturationF() * r
        at = QPointF(mid.x() + math.cos(a) * d, mid.y() - math.sin(a) * d)
        p.setBrush(self.c)
        p.setPen(QPen(st.BLACK, 4))
        p.drawEllipse(at, ui.s(8), ui.s(8))
        p.setPen(QPen(st.WHITE, 2))
        p.drawEllipse(at, ui.s(8), ui.s(8))
        if self.hasFocus():
            p.setPen(QPen(ui.PAPER, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(mid, r + 2.5, r + 2.5)


class Fonts(QListWidget):
    """Every font on this PC, each written in itself."""

    def __init__(self, owner, current, chosen):
        super().__init__(owner)
        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        t, back = ui.PAPER, ui._mix(ui.INK, ui.PAPER, 0.12).name()
        self.setStyleSheet(f"QListWidget {{ background: {back}; color: {t.name()}; border: none; outline: none; padding: 6px; }}"
                           f"QListWidget::item {{ padding: 5px 10px; border-radius: 9px; }} QListWidget::item:selected {{ background: {ui.ACCENT.name()}; color: {st.now['on_accent'].name()}; }}"
                           + ui.SCROLLBAR.replace("rgba(255,255,255,", f"rgba({t.red()},{t.green()},{t.blue()},"))
        latin = QFontDatabase.WritingSystem.Latin
        for name in QFontDatabase.families(latin):
            if name[0] != "@" and QFontDatabase.isSmoothlyScalable(name) and QFontDatabase.WritingSystem.Symbol not in QFontDatabase.writingSystems(name):
                item = QListWidgetItem(name, self)
                f = QFont(name)
                f.setPixelSize(round(ui.s(15)))
                item.setFont(f)
                if name == current:
                    self.setCurrentItem(item)
        pick = lambda item: (chosen(item.text()), self.close())  # noqa: E731
        self.itemClicked.connect(pick)
        self.itemActivated.connect(pick)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.setMask(QRegion(smooth_rrect(QRectF(self.rect()), ui.s(12)).toFillPolygon().toPolygon()))


class StylePicker(QWidget):
    """The looks, and under them the wheel and the fonts that change the one in use."""
    changed = Signal()
    PARTS = (("text", "Text"), ("accent", "Highlight"), ("button", "Buttons"), ("back", "Background"))

    def __init__(self):
        super().__init__()
        self.name, self.own = st.load()
        self.saver = QTimer(self, singleShot=True, interval=400)
        self.saver.timeout.connect(self.save)
        self.tiles = {n: StyleTile(n) for n in st.STYLES}
        for n, tile in self.tiles.items():
            tile.clicked.connect(lambda n=n: self.wear(n))
        self.more = Btn("Change its colors and fonts")
        self.more.clicked.connect(lambda: self.unfold(self.panel.isHidden()))

        self.part = SlideTabs([label for _, label in self.PARTS], 0, "What to color", 34, 16)
        self.part.picked.connect(lambda _: self.show_color())
        self.wheel, self.bright, self.hex = Wheel(), ui.Seekbar(stops=[st.BLACK, st.WHITE]), QLineEdit()
        self.bright.setAccessibleName("Brightness")
        self.hex.setAccessibleName("Color code")
        self.hex.setMaxLength(7)
        self.hex.setFixedSize(round(ui.s(92)), round(ui.s(32)))
        self.wheel.picked.connect(self.color)
        self.bright.changed.connect(lambda v: self.color(QColor.fromHsvF(max(0, self.wheel.c.hsvHueF()), self.wheel.c.hsvSaturationF(), v)))
        self.hex.editingFinished.connect(self.typed)
        self.fonts = {k: Btn("") for k in st.FONTS}
        for k, b in self.fonts.items():
            b.clicked.connect(lambda k=k: self.choose_font(k))
        self.back = Btn("Put this style back to how it was")
        self.back.clicked.connect(self.reset)
        self.note = Label("", 13, color="muted")
        slide = box(QHBoxLayout, Label("Darker", 12, color="muted"), self.bright, Label("Brighter", 12, color="muted"), self.hex, gap=12)
        letters = QGridLayout()
        letters.setHorizontalSpacing(round(ui.s(12)))
        letters.setVerticalSpacing(round(ui.s(8)))
        letters.setColumnStretch(2, 1)
        for row, (k, words) in enumerate((("titles", "Titles and times in"), ("body", "Everything else in"))):
            letters.addWidget(Label(words), row, 0)
            letters.addWidget(self.fonts[k], row, 1)
        side = box(QVBoxLayout, self.part, slide, letters, self.note, gap=16)
        side.setAlignment(self.part, Qt.AlignmentFlag.AlignLeft)
        self.panel = QWidget()
        self.panel.setLayout(box(QVBoxLayout, box(QHBoxLayout, self.wheel, side, gap=24), self.back, gap=16, margins=(0, 8, 0, 0)))
        self.panel.layout().setAlignment(self.back, Qt.AlignmentFlag.AlignLeft)
        self.panel.hide()
        self.setLayout(box(QVBoxLayout, box(QHBoxLayout, *self.tiles.values(), None, gap=16), self.more, self.panel, gap=12))
        self.layout().setAlignment(self.more, Qt.AlignmentFlag.AlignLeft)
        self.refit()
        self.tell()

    def refit(self):
        t = ui.PAPER
        self.hex.setFont(ui.font(13, tabular=True))
        self.hex.setStyleSheet(f"QLineEdit {{ color: {t.name()}; background: rgba({t.red()},{t.green()},{t.blue()},26); border: none; border-radius: {round(ui.s(10))}px; padding: 0 10px; }}"
                               f"QLineEdit:focus {{ background: rgba({t.red()},{t.green()},{t.blue()},56); }}")

    def unfold(self, on):
        self.panel.setVisible(on)
        self.more.setText("Done" if on else "Change its colors and fonts")

    def mine(self):
        return self.own.get(self.name, {})

    def tell(self):
        """Show what is in use, here and in the whole window."""
        st.use(self.name, self.mine())
        sign.cache_clear()
        plain.cache_clear()
        for n, tile in self.tiles.items():
            tile.show_look(self.own.get(n), n == self.name)
        for k, b in self.fonts.items():
            b.setText(QFontInfo(sign(13) if k == "titles" else ui.font(13)).family())  # the one really on screen, if the look's own isn't installed
        self.back.setVisible(bool(self.mine()))
        self.show_color()
        self.changed.emit()

    def show_color(self):
        key = self.PARTS[self.part.index][0]
        c = QColor(self.mine().get(key) or st.STYLES[self.name][key])
        self.wheel.set(c)
        self.bright._stops = [st.BLACK, QColor.fromHsvF(self.wheel.c.hsvHueF(), self.wheel.c.hsvSaturationF(), 1)]
        self.bright.setValue(c.valueF())
        self.hex.setText(c.name().upper())
        wanted = QColor(self.mine().get("text") or st.STYLES[self.name]["text"])
        self.note.setText("That text got lost in the background, so Kiru moved it until you can read it." if st.now["text"].name() != wanted.name() else "")

    # -- changes
    def wear(self, name):
        self.name = name
        self.tell()
        self.saver.start()

    def set(self, key, value):
        self.own.setdefault(self.name, {})[key] = value
        self.tell()
        self.saver.start()

    def color(self, c):
        self.set(self.PARTS[self.part.index][0], c.name())

    def typed(self):
        text = "#" + self.hex.text().strip().lstrip("#")
        if re.fullmatch("#[0-9A-Fa-f]{6}", text):
            if text.lower() != self.wheel.c.name():
                self.color(QColor(text))
        else:
            self.show_color()

    def choose_font(self, key):
        b = self.fonts[key]
        self.list = Fonts(self, b._text, lambda name: self.set(key, name))
        size, at, screen = QSize(round(ui.s(300)), round(ui.s(340))), b.mapToGlobal(b.rect().bottomLeft()), b.screen().availableGeometry()
        self.list.setGeometry(at.x(), min(at.y() + 6, screen.bottom() - size.height()), size.width(), size.height())
        self.list.show()
        self.list.setFocus()
        if self.list.currentItem():
            self.list.scrollToItem(self.list.currentItem(), QListWidget.ScrollHint.PositionAtCenter)

    def reset(self):
        self.own.pop(self.name, None)
        self.tell()
        self.saver.start()

    def save(self):
        self.saver.stop()
        try:
            st.save(self.name, self.own)
        except OSError as e:
            self.note.setText(f"Not saved: {e.strerror}")


KEYS = (("clip", "clips", ""), ("record", "full recordings", "starts a full recording. Press it again to stop."),
        ("bookmark", "bookmarks", "bookmarks this moment of a full recording."), ("screenshot", "screenshots", "takes a screenshot."))
SIZES, RATES = ["native", "1440p", "1080p", "720p"], [30, 60, 120]


class SettingsPage(QWidget):
    def __init__(self):
        super().__init__()
        self.s, self.accepted, self.armed, self.catching = None, {}, None, False
        self.saver = QTimer(self, singleShot=True, interval=500)  # one save after a drag, not one per pixel
        self.saver.timeout.connect(self.save)
        self.disarm = QTimer(self, singleShot=True, interval=3000)
        self.disarm.timeout.connect(self.show_keys)

        # one line per key, read as a sentence: [F9] saves the last 30 seconds
        keys, self.caps, self.says, self.adds = QGridLayout(), {}, {}, []
        keys.setHorizontalSpacing(round(ui.s(16)))
        keys.setVerticalSpacing(round(ui.s(12)))
        keys.setColumnStretch(1, 1)
        self.secs = ui.Seekbar()
        self.secs.setAccessibleName("Clip length")
        self.secs.changed.connect(self.set_secs)
        for i, (action, _, what) in enumerate(KEYS):
            self.caps[action] = box(QHBoxLayout)
            self.says[action] = Label(what, 15, wrap=True)
            add = Btn("Add a key")
            self.adds.append(add)
            add.clicked.connect(lambda a=action, c=add: self.add(a, c))
            keys.addLayout(box(QHBoxLayout, self.caps[action], None), 2 * i, 0)
            keys.addWidget(self.says[action], 2 * i, 1)
            keys.addWidget(add, 2 * i, 2)
        keys.addLayout(box(QHBoxLayout, Title("5 s", 14, color="muted"), self.secs, Title("4 min", 14, color="muted"), gap=12, margins=(0, 0, 0, 16)), 1, 1)

        self.size_ = SlideTabs(["Screen size", "1440p", "1080p", "720p"], 0, "Resolution", 34, 16)
        self.rate = SlideTabs(["30", "60", "120"], 1, "Frames per second", 34, 16)
        self.size_.picked.connect(lambda i: self.change("resolution", SIZES[i]))
        self.rate.picked.connect(lambda i: self.change("fps", RATES[i]))
        self.weigh = Label("", 13, color="muted")
        picture_ = box(QVBoxLayout, box(QHBoxLayout, self.size_, Label("at", 15), self.rate, Label("frames a second", 15), None, gap=12), self.weigh, gap=12)

        self.mics, self.style_ = box(QVBoxLayout, gap=4), StylePicker()
        inner, page = QWidget(), QWidget()
        inner.setMaximumWidth(round(ui.s(940)))
        parts = QGridLayout()
        parts.setHorizontalSpacing(0)
        parts.setVerticalSpacing(round(ui.s(48)))
        parts.setColumnMinimumWidth(0, SIDE - round(ui.s(100)))
        parts.setColumnStretch(1, 1)
        for i, (title, what) in enumerate((("Style", box(QVBoxLayout, self.style_)), ("Keys", keys), ("Picture", picture_), ("Microphone", self.mics))):
            parts.addWidget(Title(title), i, 0, Qt.AlignmentFlag.AlignTop)
            parts.addLayout(what, i, 1)
        inner.setLayout(box(QVBoxLayout, parts, None, margins=(8, 24, 24, 24)))
        page.setLayout(box(QHBoxLayout, inner))
        page.layout().setAlignment(inner, Qt.AlignmentFlag.AlignLeft)
        page.layout().addStretch(0)
        self.note = Label("", 13, color="muted")
        self.setLayout(box(QVBoxLayout, scroll(page), box(QHBoxLayout, self.note, margins=(8, 0, 0, 0))))

    def front(self, on):
        if on:
            self.note.setText("There's no Save button. Changes count right away.")
            self.load()
            return
        if self.saver.isActive():
            self.saver.stop()
            self.save()
        if self.style_.saver.isActive():
            self.style_.save()

    def load(self):
        run(self, ["settings"], self.loaded)

    def loaded(self, a):
        if "error" in a:
            return self.note.setText(f"Can't read the settings: {a['error']}")
        if self.saver.isActive():
            return  # a change made meanwhile is newer than this answer
        self.s, self.accepted = a["settings"], a["accepted"]
        self.size_.set(SIZES.index(self.s["resolution"]))
        self.rate.set(RATES.index(self.s["fps"]))
        self.show_secs()
        self.show_keys()
        while self.mics.count():
            self.mics.takeAt(0).widget().deleteLater()
        found = [("", "Whatever Windows is using")] + [(m["id"], m["name"]) for m in a["mics"]]
        if self.s["mic_device"] not in [i for i, _ in found]:
            found.append((self.s["mic_device"], "The one you chose before (not plugged in)"))
        for i, name in found:
            row = Pick(name)
            row.on = i == self.s["mic_device"]
            row.clicked.connect(lambda _=False, i=i, row=row: self.set_mic(i, row))
            self.mics.addWidget(row)

    def show_secs(self):
        n = self.s["clip_seconds"]
        self.secs.setValue((n - 5) / 235)
        long = f"{n} seconds" if n < 60 or n % 60 else f"{n // 60} minute" + "s" * (n > 60)
        self.says["clip"].setText(f"saves the last {long}.")
        self.show_weight()

    def show_weight(self):
        screen = self.screen().size().height() * self.screen().devicePixelRatio()
        n, mb = self.s["clip_seconds"], megabytes(self.s["resolution"], self.s["fps"], self.s["clip_seconds"], screen)
        self.weigh.setText(f"A {n} second clip will be about {mb / 1000:.1f} GB." if mb >= 1000 else f"A {n} second clip will be about {mb:.0f} MB.")

    def show_keys(self):
        self.armed = None
        for action, lay in self.caps.items():
            while lay.count():
                lay.takeAt(0).widget().deleteLater()
            keys = self.s["keys"].get(action, [])
            for k in keys:
                cap = Cap(key_name(k), tip="Click to remove this key")
                cap.clicked.connect(lambda a=action, k=k, c=cap: self.remove(a, k, c))
                lay.addWidget(cap)
            taken = [key_name(k) for k in keys if self.accepted.get(k) is False]
            what = next(w for a, _, w in KEYS if a == action)
            if taken:
                self.says[action].setText(f"does nothing: another program is using {' and '.join(taken)}. Pick a different key.")
            elif not keys:
                self.says[action].setText(f"No key for {next(n for a, n, _ in KEYS if a == action)} yet.")
            elif what:
                self.says[action].setText(what)
            else:
                self.show_secs()
        for b in self.adds:
            b.setText("Add a key")

    # -- changes
    def change(self, key, value):
        if self.s and self.s[key] != value:
            self.s[key] = value
            self.saver.start()
            self.show_weight()

    def set_secs(self, v):
        if self.s:
            self.change("clip_seconds", 5 + round(v * 47) * 5)
            self.show_secs()

    def set_mic(self, i, row):
        for r in self.findChildren(Pick):
            r.on = r is row
            r.update()
        self.change("mic_device", i)

    def remove(self, action, key, chip):
        if self.armed != (action, key):  # a second click removes it
            self.show_others(chip)
            self.armed = action, key
            chip.setText("Remove?")
            return self.disarm.start()
        self.disarm.stop()
        self.s["keys"][action].remove(key)
        self.show_keys()
        self.saver.start()

    def show_others(self, chip):
        if self.armed:  # only one chip is armed at a time
            for c in self.findChildren(Cap):
                if c is not chip and c._text == "Remove?":
                    c.setText(key_name(self.armed[1]))

    def add(self, action, chip):
        if self.catching or not self.s:
            return
        self.disarm.stop()
        self.catching = True
        chip.setText("Press a key now (Esc to stop)")
        run(self, ["key"], lambda a: self.caught(action, a.get("key")))

    def caught(self, action, key):
        self.catching = False
        taken = next((a for a, keys in self.s["keys"].items() if key in keys), None)
        if key and taken:
            self.note.setText(f"{key_name(key)} is already your key for {next(n for a, n, _ in KEYS if a == taken)}.")
        elif key:
            self.s["keys"].setdefault(action, []).append(key)
            self.saver.start()
        self.show_keys()

    def save(self):
        run(self, ["settings", json.dumps(self.s)], self.saved)

    def saved(self, a):
        if "error" in a:
            self.note.setText(f"Not saved: {a['error']}")
            return self.load()
        self.note.setText({"no": "Saved.", "now": "Saved. Recording restarts now, so give it a few seconds.",
                           "later": "Saved. The picture changes when the full recording stops."}[a["restarts"]])
        QTimer.singleShot(1500, self.load)  # by then the recorder has written down which keys Windows accepted


# ---- window ---------------------------------------------------------------------------------------------
class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Kiru")
        st.use(*(lambda name, own: (name, own.get(name)))(*st.load()))
        self.wearing = None  # the fonts and shapes on screen now
        self.setAutoFillBackground(True)
        self.tabs = SlideTabs(["Clips", "Settings"], name="Page", height=38, pad=22)
        self.dot, self.live = Label("\u25cf", 11, color="accent"), Label("", 13, color="muted")
        self.title, self.when = Title(), Label("", 13, color="muted")
        self.begin = Btn("Start recording")
        self.begin.clicked.connect(lambda: subprocess.Popen([ct.VIEWER, "tray"], cwd=HERE))
        self.begin.hide()
        left = QWidget()  # as wide as the list, so the clip's name starts where its picture does
        left.setFixedWidth(SIDE)
        left.setLayout(box(QHBoxLayout, self.tabs, None))
        self.pages = QStackedWidget()
        self.clips, self.settings = ClipsPage(), SettingsPage()
        for p in (self.clips, self.settings):
            self.pages.addWidget(p)
        self.tabs.picked.connect(self.go)
        self.clips.opened.connect(lambda name, day: (self.title.setText(name), self.when.setText(day)))
        self.setLayout(box(QVBoxLayout, box(QHBoxLayout, left, box(QHBoxLayout, self.title, self.when, gap=12), None, self.dot, self.live, self.begin, gap=16), self.pages, gap=16, margins=(20, 16, 20, 16)))
        room = self.screen().availableSize() - QSize(16, 48)  # the frame and title bar
        self.resize(QSize(1240, 820).boundedTo(room))
        self.room = room
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.status = QTimer(self, interval=5000)
        self.status.timeout.connect(self.ask)
        self.warned = 0.0
        self.settings.style_.changed.connect(self.restyle)
        self.restyle()

    def restyle(self):
        """Put the look in use on everything. New colors only need new words and a repaint, new fonts new sizes too."""
        wear = st.now["titles"], st.now["body"], st.now["deck"], st.now["stripes"]
        for w in self.findChildren(QWidget):
            if hasattr(w, "refit") and (wear != self.wearing or isinstance(w, (Label, Scroll, StylePicker))):
                w.refit()
        self.wearing = wear
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, ui.INK)
        self.setPalette(pal)
        flat = lambda c: c.blue() << 16 | c.green() << 8 | c.red()  # noqa: E731
        for attr, value in ((20, int(st.light(ui.INK) < 0.4)), (35, flat(ui.INK)), (36, flat(ui.PAPER))):  # the title bar goes along
            ctypes.windll.dwmapi.DwmSetWindowAttribute(c_void_p(int(self.winId())), attr, byref(c_int(value)), 4)
        self.update()
        for w in self.findChildren(QWidget):
            w.update()
        QTimer.singleShot(0, self.fit)

    def fit(self):
        """Never narrower than what's in it, which depends on the fonts."""
        self.layout().activate()
        self.setMinimumSize(QSize(max(1060, self.minimumSizeHint().width()), 700).boundedTo(self.room))

    def paintEvent(self, _):
        if st.now["stripes"]:  # down through the top of the window, between the clip's name and the status
            band, h = ui.s(11), self.pages.y() - ui.s(4)
            right = min(w.x() for w in (self.dot, self.live, self.begin) if w.isVisible()) if self.isVisible() else self.width()
            x = right - ui.s(40) - len(st.now["stripes"]) * band - h * LEAN
            if x > self.when.geometry().right() + ui.s(12) or self.when.isHidden():  # not over a long name
                stripes(ui._painter(self), x, -4, band, h)

    def go(self, i):
        self.tabs.set(i)
        for n, p in enumerate((self.clips, self.settings)):
            if n != i:
                p.front(False)
        self.pages.setCurrentIndex(i)
        self.title.setVisible(i == 0)
        self.when.setVisible(i == 0)
        (self.clips, self.settings)[i].front(True)

    def ask(self):
        run(self, ["status"], self.answer)

    def answer(self, a):
        on, keys = a.get("recording"), (a.get("keys") or {}).get("clip")
        if not on and a.get("running"):  # it takes a few seconds before there is something to save
            self.begin.hide()
            self.live.setText("Starting to record")
            self.clips.none.tell({**a, "recording": True})
            return self.status.setInterval(1000)
        self.status.setInterval(5000)
        self.dot.setVisible(bool(on))
        self.begin.setVisible(not on and bool(self.clips.rows))  # with no clips the page itself has this button
        self.live.setText("Making a full recording" if a.get("full_recording") else ("Kiru is off" if self.clips.rows else "") if not on else
                          f"{key_name(keys[0])} saves the last {a.get('clip_seconds', 30)} seconds" if keys else "Recording, but no key is set for clips")
        self.clips.none.tell(a)

    def open(self, page):
        """Come to the front on `page`; "clips" also shows anything new. "quit" is Quit Kiru in the tray menu."""
        if page == "quit":
            self.close()
            if not self.isVisible():
                return
            page = "clips"  # a cut is still running: show it, with the warning
        self.go(1 if page == "settings" else 0)
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()  # not the first button: a focus ring should only show once Tab is used

    def showEvent(self, _):
        self.ask()
        self.status.start()

    def hideEvent(self, _):
        self.status.stop()

    def keyPressEvent(self, e):
        on_clips = self.pages.currentIndex() == 0
        if on_clips and e.key() == Qt.Key.Key_Space:
            self.clips.toggle()
        elif on_clips and e.key() == Qt.Key.Key_B:
            self.clips.mark()
        elif on_clips and self.clips.now and e.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            at = self.clips.order.index(self.clips.now["id"]) + (1 if e.key() == Qt.Key.Key_Down else -1)
            if 0 <= at < len(self.clips.order):
                self.clips.open(self.clips.order[at])
        elif on_clips and e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.clips.bar.keyPressEvent(e)

    def eventFilter(self, _, e):
        # while a key is being chosen, that key must not also press something in here
        return self.settings.catching and e.type() in (e.Type.KeyPress, e.Type.KeyRelease, e.Type.ShortcutOverride)

    def closeEvent(self, e):
        if self.clips.job and time.monotonic() - self.warned > 5:
            self.warned = time.monotonic()
            self.go(0)
            self.clips.say("Still working on it. Close again to stop it.")
            return e.ignore()
        self.clips.cancel()
        self.settings.front(False)
        for p in self.settings.findChildren(QProcess):
            p.waitForFinished(3000)  # a last save
        self.clips.pool.clear()
        self.clips.pool.waitForDone(3000)
        self.clips.timer.stop()
        self.clips.video.close_player()
        e.accept()


def main():
    page = sys.argv[1] if len(sys.argv) > 1 else "clips"
    user32 = ctypes.windll.user32
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ct.VIEWER)  # Windows' own id for Kiru.exe, so this window sits under its pinned icon
    animate = c_int(1)
    user32.SystemParametersInfoW(0x1042, 0, byref(animate), 0)  # Windows' "animation effects" switch
    ui.REDUCED_MOTION = not animate.value
    app = QApplication(sys.argv[:1])
    app.setWindowIcon(QIcon(os.path.join(HERE, "assets", "kiru.ico")))
    app.setStyleSheet("QToolTip { background: #1C1C1C; color: #FFFFFF; border: none; padding: 4px 8px; }")
    name = "KiruApp-" + re.sub(r"\W", "_", ct.HOME)
    other = QLocalSocket()
    other.connectToServer(name)
    if other.waitForConnected(300):  # already open: hand it the page and leave
        user32.AllowSetForegroundWindow(-1)
        other.write(page.encode())
        other.waitForBytesWritten(1000)
        return
    if page == "quit":
        return
    QLocalServer.removeServer(name)
    server, win = QLocalServer(), Window()
    server.listen(name)

    def called():
        s = server.nextPendingConnection()
        s.waitForReadyRead(500)
        win.open(bytes(s.readAll()).decode())
    server.newConnection.connect(called)
    app.installEventFilter(win)
    win.open(page)
    sys.exit(app.exec())


def selftest():
    import tempfile
    st.selftest()
    for w, h, r in ((200, 100, 20), (200, 100, 60), (40, 40, 20)):
        path = smooth_rrect(QRectF(0, 0, w, h), r)
        b = path.boundingRect()
        assert abs(b.width() - w) < 0.01 and abs(b.height() - h) < 0.01  # reaches every edge, pokes out of none
        assert path.contains(QPointF(w / 2, h / 2)) and not path.contains(QPointF(0.5, 0.5))
        assert abs(path.toFillPolygon().boundingRect().width() - w) < 0.01
    now = datetime(2026, 12, 22, 21, 0)
    assert when("2026-12-22T16:15:25", now) == ("Today", "4:15 PM") and when("2026-12-21T00:05:00", now) == ("Yesterday", "12:05 AM")
    assert when("2026-12-20T20:41:16", now) == ("Dec 20", "8:41 PM")
    assert game({"window": "T\u200b\u200bHE\ufeff\u2005F\u200bINALS"}) == "THE FINALS" and game({"window": "pythonw"}) == game({"window": None}) == ""
    assert key_name("ctrl+F9") == "Ctrl + F9" and round(megabytes("1080p", 60, 30, 1440)) == 52 and megabytes("720p", 30, 8, 1440) == 3.5
    b = piece(10, 0, 100, 40, 12, True, True).boundingRect()
    assert abs(b.left() - 10) < 2 and abs(b.right() - 110) < 2 and abs(b.height() - 40) < 0.5
    assert (clock(219.6), clock(2162.6), clock(3725)) == ("3:40", "36:03", "1:02:05")
    assert kind({"reason": "combine", "source": "a,b,a"}) == "Montage" and kind({"reason": "combine", "source": "a,a"}) == "Edited down"
    assert kind({"reason": "trim", "title": "8/10  double kill"}) == "Double kill" and kind({"reason": "trim", "title": "kill"}) == "1 kill" and kind({"reason": "hotkey"}) == "Clip"
    assert step_of("[1/5] 2026 0-30s  drop", "edit") == "Val is watching part 2 of 5" and step_of("  2026 kill", "edit") is None
    assert "No new clips" in result("montage", 0, 0, 0, ["No new clips since the last Clip Time."])
    assert result("clip", 1, 0, 0, ["Traceback", "RuntimeError: disk full"]) == "That didn't work: disk full"
    assert "isn't set up" in result("edit", 0, 0, 0, ["No local AI here, so 1 stretches with no kill in them were left out."])
    assert result("clip", 0, 2, 20, []).startswith("Saved 2 moments.")
    with tempfile.TemporaryDirectory() as d:
        for n in ("20261222-1-cut.mp4", "20261222-2-cut.mp4", "20261222-2-cut.json", "20261222-3.mp4", "20261222-4-trim-2.mp4"):
            open(os.path.join(d, n), "w").close()
        assert [os.path.basename(f) for f in half_made(d, 0)] == ["20261222-1-cut.mp4", "20261222-4-trim-2.mp4"]  # never a plain clip
        assert half_made(d, time.time() + 60) == []
    print("selftest ok")


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else main()
