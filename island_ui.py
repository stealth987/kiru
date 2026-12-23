"""Island UI kit: tokens, icons, silhouettes, bar/face painters and widgets (PySide6, QPainter only).

Inspired by a dynamic-island desktop companion. Visuals only: no behaviour, no I/O.
All sizes are final screen pixels (spec design px x 0.8 already applied) times SCALE via s().
"""
import math
import sys
from functools import lru_cache
from typing import NamedTuple

from PySide6.QtCore import QByteArray, QElapsedTimer, QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QFontMetricsF, QPainter, QPainterPath, QPalette, QPen, QPixmap,
                           QTransform)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QSizePolicy, QTextEdit, QVBoxLayout, QWidget)

SCALE = 1.0            # user scale multiplier (0.75 .. 1.25)
REDUCED_MOTION = False  # True: no animation, values are set immediately

# ---- tokens ---------------------------------------------------------------------------------------------
INK, PAPER = QColor("#000000"), QColor("#FFFFFF")
# liquid glass: surfaces are translucent white over the live desktop instead of opaque greys
SURFACE, SURFACE2, LINE = QColor(255, 255, 255, 26), QColor(255, 255, 255, 41), QColor(255, 255, 255, 46)
MUTED = QColor("#A6A6A6")
ACCENT = QColor("#00E7FF")      # live / done / armed (on black or surface only)
ATTENTION = QColor("#FF9F1C")   # only "needs your input"
RAIL_DIM, RAIL_TRACK = QColor(255, 255, 255, 115), QColor(255, 255, 255, 77)  # .45 / .30 white
SWITCH_OFF = QColor(255, 255, 255, 64)
HOVER = {"surface": QColor(255, 255, 255, 38), "surface2": QColor(255, 255, 255, 56), "paper": QColor("#E8E8E8")}
FAMILIES = ["Poppins", "Segoe UI Variable Text", "Segoe UI"]
NOPEN, CENTER = Qt.PenStyle.NoPen, Qt.AlignmentFlag.AlignCenter
VCENTER_L = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


def s(x):
    return x * SCALE


# ---- look: the user-tunable part of the glass (tray > Appearance). apply_look() rebinds the tokens; widgets read them
# at paint time, so a repaint is all it takes. The glass body is TINT at GLASS opacity over the live desktop.
TINT, GLASS = QColor(0, 0, 0), 0.58
_ACCENT0 = QColor(ACCENT)
LOOK = {"hue": 200.0, "amount": 0.0, "glass": 0.58, "accent": 186.0, "controls": 1.0, "reduced": False}
LIMITS = {"amount": (0.0, 0.30), "glass": (0.20, 0.95), "controls": (0.4, 2.0)}  # amount caps the tint so white text holds


def apply_look(look=None):
    """Set the tokens from a look dict (missing or bad values fall back to the defaults) and return the cleaned dict."""
    global TINT, GLASS, ACCENT, SURFACE, SURFACE2, LINE, SWITCH_OFF, REDUCED_MOTION
    l = dict(LOOK)
    for k, v in (look or {}).items():
        if k in l and isinstance(v, (int, float)) and not isinstance(v, bool) and k != "reduced":
            l[k] = float(v)
        elif k == "reduced":
            l[k] = bool(v)
    for k, (lo, hi) in LIMITS.items():
        l[k] = _clamp(l[k], lo, hi)
    TINT = QColor.fromHsvF((l["hue"] % 360) / 360, 1.0, l["amount"])
    GLASS = l["glass"]
    ACCENT = QColor(_ACCENT0) if round(l["accent"]) % 360 == 186 else QColor.fromHslF((l["accent"] % 360) / 360, 1.0, 0.5)
    k = l["controls"]
    wh = lambda a: QColor(255, 255, 255, min(255, round(a * k)))  # noqa: E731
    SURFACE, SURFACE2, LINE, SWITCH_OFF = wh(26), wh(41), wh(46), wh(64)
    HOVER["surface"], HOVER["surface2"] = wh(38), wh(56)
    REDUCED_MOTION = l["reduced"]
    return l


def _clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def _mix(a, b, t):
    t = _clamp(t)
    return QColor(*(round(x + (y - x) * t) for x, y in zip(a.getRgb(), b.getRgb())))


def _alpha(c, a):
    return QColor(c.red(), c.green(), c.blue(), int(_clamp(a, 0, 255)))


def _painter(dev):
    p = QPainter(dev)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    return p


def font(px, weight=QFont.Weight.Normal, tabular=False):
    f = QFont()
    f.setFamilies(FAMILIES)
    f.setPixelSize(max(1, round(s(px))))
    f.setWeight(weight)
    if tabular:
        try:
            f.setFeature(QFont.Tag("tnum"), 1)  # Qt >= 6.7; silently skipped if the font/Qt lacks it
        except (AttributeError, TypeError):
            pass
    return f


# ---- motion ---------------------------------------------------------------------------------------------
def spring2(state, target, dt, freq=18.0, damp=0.5):
    """Damped spring, sub-stepped so a slow frame cannot blow up. state = (pos, vel); returns (pos, vel)."""
    pos, vel = state
    n = max(1, math.ceil(dt / 0.004))
    h = dt / n
    for _ in range(n):
        vel += (freq * freq * (target - pos) - 2.0 * damp * freq * vel) * h
        pos += vel * h
    return pos, vel


class Spring(QObject):
    """One animated float. to(v) springs toward v; `changed` fires every frame."""
    changed = Signal()

    def __init__(self, parent, value=0.0, freq=18.0, damp=0.55):
        super().__init__(parent)
        self.pos = self.target = value
        self.vel, self.freq, self.damp = 0.0, freq, damp
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def snap(self, v):
        self._timer.stop()
        self.pos = self.target = v
        self.vel = 0.0
        self.changed.emit()

    def to(self, v):
        if v == self.target and not self._timer.isActive():
            return  # already resting there: no timer, no repaint
        self.target = v
        if REDUCED_MOTION:
            self.snap(v)
        elif not self._timer.isActive():
            self._clock.start()
            self._timer.start()

    def _tick(self):
        dt = min(self._clock.restart() / 1000.0, 0.05)
        self.pos, self.vel = spring2((self.pos, self.vel), self.target, dt, self.freq, self.damp)
        if abs(self.target - self.pos) < 1e-3 and abs(self.vel) < 0.02:
            self._timer.stop()
            self.pos, self.vel = self.target, 0.0
        self.changed.emit()


# ---- icons ----------------------------------------------------------------------------------------------
_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{}</svg>')
ICONS = {k: _SVG.format(v) for k, v in {
    "music": '<path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
    "play": '<path d="M8 5.5v13l11-6.5z"/>',
    "pause": '<path d="M9 6v12M15 6v12"/>',
    "next": '<path d="M6 6l9 6-9 6zM18 6v12"/>',
    "prev": '<path d="M18 6l-9 6 9 6zM6 6v12"/>',
    "claude": '<path d="M12 3c.8 5.2 3.8 8.2 9 9-5.2.8-8.2 3.8-9 9-.8-5.2-3.8-8.2-9-9 5.2-.8 8.2-3.8 9-9z"/>',
    "cube": '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/>',
    "sync": '<path d="M4 9h15M15 5l4 4-4 4M20 15H5M9 11l-4 4 4 4"/>',
    "gear": ('<circle cx="12" cy="12" r="2.5"/><circle cx="12" cy="12" r="6.5"/>'
             '<path d="M12 5.5v-3M12 18.5v3M5.5 12h-3M18.5 12h3M16.6 7.4l2.1-2.1M7.4 16.6l-2.1 2.1'
             'M16.6 16.6l2.1 2.1M7.4 7.4L5.3 5.3"/>'),
    "close": '<path d="M6 6l12 12M18 6L6 18"/>',
    "record": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="3.2"/>',
    "shot": ('<path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2"/>'
             '<circle cx="12" cy="12" r="2.5"/>'),
    "refresh": '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 5v6h-6"/>',
    "attach": '<path d="M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L9.5 17a1.7 1.7 0 0 1-2.4-2.4L15 6.7"/>',
    "paste": ('<rect x="5" y="4.5" width="14" height="17" rx="2.5"/>'
              '<path d="M9 4.5V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v.5M9 12h6M9 16h4"/>'),
    "popout": '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "question": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7M12 17h.01"/>',
    "back": '<path d="M15 5l-7 7 7 7"/>',
}.items()}


@lru_cache(maxsize=256)
def _pix(name, hexcolor, px, dpr):
    pm = QPixmap(round(px * dpr), round(px * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    QSvgRenderer(QByteArray(ICONS[name].replace("currentColor", hexcolor).encode())).render(p, QRectF(0, 0, px, px))
    p.end()
    return pm


def icon_pixmap(name, color, px, dpr=1.0):
    """Render ICONS[name] in `color` at px logical pixels (device-pixel-ratio aware, cached). Alpha is ignored."""
    return _pix(name, QColor(color).name(), int(px), float(dpr))


# ---- silhouette -----------------------------------------------------------------------------------------
class Geo(NamedTuple):
    w: float
    h: float
    r: float
    ear: float


def _geo(w, h, r, ear):
    return Geo(s(w), s(h), s(r), s(ear))


# w, h = body size; r = outer radius; ear = fillet size. An ear must be <= (depth - r), so the pills use 12.
TOP_PILL = _geo(61, 24, 12, 12)
TOP_PEEK = _geo(134, 38, 19, 18)
TOP_OPEN = _geo(410, 300, 51, 21)  # tall enough for the Kiru page's four clips, and the TARS chat's question and reply
SIDE_PILL = _geo(24, 61, 12, 12)    # vertical mirror of the top pill (depth 24, along-edge 61)
SIDE_OPEN = _geo(372, 540, 36, 18)  # the one resizable-class exception: hosts the text helper
INSET = 18                          # content inset; child radius = island radius - INSET


def concentric(radius, inset=INSET):
    return max(0.0, radius - s(inset))


def docked_path(dock, w, h, radius, ear):
    """Island outline with concave ears, in local coordinates.

    dock "top": local size (w + 2*ear, h). Flush edge = y 0 (window top). Body rect = (ear, 0, w, h);
      ears are quarter-circle fillets in (0,0,ear,ear) and (ear+w,0,ear,ear).
    dock "right": local size (w, h + 2*ear), rotated 90 deg clockwise from "top" (w = depth, h = along the edge).
      Flush edge = x w (window right). Body rect = (0, ear, w, h); ears above and below at the right edge.
    The outline pokes 1px past the flush edge so no hairline shows against the screen edge. Needs ear <= depth - radius.
    """
    if dock == "right":
        return QTransform(0, 1, -1, 0, w, 0).map(docked_path("top", h, w, radius, ear))
    if dock != "top":
        raise ValueError("dock must be 'top' or 'right'")
    r = radius
    p = QPainterPath()
    p.moveTo(0, -1)
    p.lineTo(0, 0)
    p.arcTo(QRectF(-ear, 0, 2 * ear, 2 * ear), 90, -90)                    # left ear, concave
    p.lineTo(ear, h - r)
    p.arcTo(QRectF(ear, h - 2 * r, 2 * r, 2 * r), 180, 90)                 # bottom-left
    p.lineTo(ear + w - r, h)
    p.arcTo(QRectF(ear + w - 2 * r, h - 2 * r, 2 * r, 2 * r), 270, 90)    # bottom-right
    p.lineTo(ear + w, ear)
    p.arcTo(QRectF(ear + w, 0, 2 * ear, 2 * ear), 180, -90)                # right ear, concave
    p.lineTo(w + 2 * ear, -1)
    p.closeSubpath()
    return p


# ---- collapsed bar --------------------------------------------------------------------------------------
def paint_bar(p, rect, kind, value=None, t=0.0, orientation="h"):
    """kind: idle | progress | working | attention | done | text. value: 0..1 (progress/working) or str (text).
    t: seconds, drives shimmer/pulse. Glow reaches ~8px outside the 37x6 bar: leave room around rect."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(rect.center())
    if orientation == "v":
        p.rotate(90)
    bw, bh = s(37), s(6)
    bar = QRectF(-bw / 2, -bh / 2, bw, bh)
    r = bh / 2
    p.setPen(NOPEN)
    if kind == "idle":
        p.setBrush(PAPER)
        p.drawRoundedRect(bar, r, r)
    elif kind in ("progress", "working"):
        p.setBrush(RAIL_TRACK)
        p.drawRoundedRect(bar, r, r)
        p.setBrush(PAPER)
        if value is not None:
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), max(bh, bw * _clamp(value)), bh), r, r)
        else:  # unknown total: slow shimmer sweep (static half fill when motion is reduced)
            clip = QPainterPath()
            clip.addRoundedRect(bar, r, r)
            p.setClipPath(clip)
            seg = bw * 0.4
            x = bar.left() - seg + ((t * 0.7) % 1.0) * (bw + seg)
            p.drawRoundedRect(QRectF(bar.left() if REDUCED_MOTION else x, bar.top(),
                                     bw * 0.5 if REDUCED_MOTION else seg, bh), r, r)
    elif kind in ("attention", "done"):
        color = ATTENTION if kind == "attention" else ACCENT
        pulse = 0.5 if REDUCED_MOTION or kind == "done" else 0.5 + 0.5 * math.sin(t * 2 * math.pi / 1.6)
        for i in (4, 3, 2, 1):  # soft glow: stacked translucent halos
            g = s(2) * i
            p.setBrush(_alpha(color, 46 * (0.55 + 0.45 * pulse) / i * 1.5))
            p.drawRoundedRect(bar.adjusted(-g, -g, g, g), r + g, r + g)
        p.setBrush(color)
        p.drawRoundedRect(bar, r, r)
    elif kind == "text":
        hw, hh = (rect.height(), rect.width()) if orientation == "v" else (rect.width(), rect.height())
        p.setFont(font(13, QFont.Weight.DemiBold, tabular=True))
        p.setPen(PAPER)
        p.drawText(QRectF(-hw / 2, -hh / 2, hw, hh), CENTER, str(value or ""))
    p.restore()


# ---- face -----------------------------------------------------------------------------------------------
def _eyes(p, rect, color, ew, eh, blink, look, mood):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(NOPEN)
    p.setBrush(color)
    ox, oy = look * s(4), 0.0
    if mood == "think":  # eyes drift up-left
        ox, oy = ox - s(3), oy - s(2.5)
    h = max(s(1.5), eh * (1.0 - _clamp(blink)))  # shrink HEIGHT, radius follows, never a squashed circle
    for f in (0.171, 0.829):  # wide apart: the 120-unit face box has eyes at 14 and 93
        cx, cy = rect.left() + rect.width() * f + ox, rect.center().y() + oy
        p.drawRoundedRect(QRectF(cx - ew / 2, cy - h / 2, ew, h), min(ew, h) / 2, min(ew, h) / 2)
    p.restore()


def paint_face(p, rect, blink=0.0, look=0.0, mood="idle"):
    """Eyes-only face: white pill tab filling `rect` (about 96x25), two black pill eyes 10x14. mood: idle | think."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(NOPEN)
    p.setBrush(PAPER)
    p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
    p.restore()
    _eyes(p, rect, INK, s(10), s(14), blink, look, mood)


def paint_face_on_ink(p, rect, blink=0.0, look=0.0, mood="idle"):
    """Peek-state variant on the black island: white 16x3 slit eyes, no tab."""
    _eyes(p, rect, PAPER, s(16), s(3), blink, look, mood)


# ---- widgets --------------------------------------------------------------------------------------------
class _Ctl(QWidget):
    """Hover + press-scale base. Never takes keyboard focus (a click must not steal it from the text box)."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hov = Spring(self)
        self._press = Spring(self, 1.0)
        self._down = False
        for sp in (self._hov, self._press):
            sp.changed.connect(self.update)

    def enterEvent(self, e):
        self._hov.to(1.0)

    def leaveEvent(self, e):
        self._hov.to(0.0)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self._press.freq, self._press.damp = 40.0, 1.0  # fast down (~.08s)
            self._press.to(0.9)

    def mouseReleaseEvent(self, e):
        if self._down and e.button() == Qt.MouseButton.LeftButton:
            self._down = False
            self._press.freq, self._press.damp = 18.0, 0.55  # spring back (~.35s)
            self._press.to(1.0)
            if self.rect().contains(e.position().toPoint()):
                self.clicked.emit()

    def _apply_press(self, p):
        c = QPointF(self.width() / 2, self.height() / 2)
        k = min(self._press.pos, 1.0)  # no overshoot above 1: it would clip at the widget edge
        p.translate(c)
        p.scale(k, k)
        p.translate(-c)


# kind -> (width or None, height, label px, weight, icon px, side padding)
_KINDS = {
    "primary": (None, 36, 13, QFont.Weight.DemiBold, 16, 18),
    "round": (45, 45, 13, QFont.Weight.Medium, 18, 0),
    "ghost": (35, 35, 13, QFont.Weight.Medium, 18, 0),
    "chip": (None, 24, 12, QFont.Weight.Medium, 14, 12),
    "tile": (77, 77, 10, QFont.Weight.Medium, 19, 0),
}


class IBtn(_Ctl):
    def __init__(self, text="", icon="", kind="primary", checked=False, parent=None):
        super().__init__(parent)
        self._text, self._icon, self._kind, self._checked = text, icon, kind, checked
        _, _, fpx, fw, _, _ = _KINDS[kind]
        self._font = font(fpx, fw)
        self._fm = QFontMetricsF(self._font)  # built once: paintEvent runs every frame of a hover or press spring
        self.setAccessibleName(text or icon)
        self._resize()

    def _resize(self):
        w0, h, _, _, ipx, pad = _KINDS[self._kind]
        if w0 is None:
            tw = self._fm.horizontalAdvance(self._text) if self._text else 0.0
            gap = s(8) if self._text and self._icon else 0.0
            w = (s(ipx) if self._icon else 0.0) + gap + tw + 2 * s(pad)
        else:
            w = s(w0)
        self.setFixedSize(round(w), round(s(h)))
        self.update()

    def setText(self, text):
        self._text = text
        self.setAccessibleName(text or self._icon)
        self._resize()

    def setToolTip(self, tip):
        super().setToolTip(tip)
        if not self._text:  # icon-only buttons need a name (aria-label equivalent)
            self.setAccessibleName(tip)

    def isChecked(self):
        return self._checked

    def setChecked(self, v):
        self._checked = bool(v)
        self.update()

    def _colors(self):
        h, k = self._hov.pos, self._kind
        on = self._checked and k in ("chip", "tile")
        if k in ("primary", "round") or on:
            return _mix(PAPER, HOVER["paper"], h), INK
        if k == "ghost":
            return _alpha(SURFACE2, SURFACE2.alpha() * _clamp(h)), PAPER
        if k == "chip":
            return _mix(SURFACE2, HOVER["surface2"], h), PAPER
        return _mix(SURFACE, HOVER["surface"], h), PAPER

    def paintEvent(self, e):
        p = _painter(self)
        if not self.isEnabled():
            p.setOpacity(0.4)
        self._apply_press(p)
        bg, fg = self._colors()
        r = QRectF(self.rect())
        rad = r.height() / 2 if self._kind != "tile" else s(14)
        p.setPen(NOPEN)
        p.setBrush(bg)
        p.drawRoundedRect(r, rad, rad)
        ipx = round(s(_KINDS[self._kind][4]))
        pix = icon_pixmap(self._icon, fg, ipx, self.devicePixelRatioF()) if self._icon else None
        p.setFont(self._font)
        p.setPen(fg)
        fm = self._fm
        if self._kind == "tile":
            gap = s(6)
            top = (r.height() - ipx - gap - fm.height()) / 2
            if pix:
                p.drawPixmap(QPointF(round((r.width() - ipx) / 2), round(top)), pix)
            label = fm.elidedText(self._text, Qt.TextElideMode.ElideRight, r.width() - s(8))
            p.drawText(QRectF(0, top + ipx + gap, r.width(), fm.height()), CENTER, label)
            return
        tw = fm.horizontalAdvance(self._text) if self._text else 0.0
        gap = s(8) if pix and self._text else 0.0
        x = (r.width() - (ipx if pix else 0) - gap - tw) / 2
        if pix:
            p.drawPixmap(QPointF(round(x), round((r.height() - ipx) / 2)), pix)
        if self._text:
            p.drawText(QRectF(x + (ipx if pix else 0) + gap, 0, tw + 2, r.height()), VCENTER_L, self._text)


SCROLLBAR = (
    f"QScrollBar:vertical {{ background: transparent; width: {round(s(6))}px; margin: 0; }}"
    f"QScrollBar:horizontal {{ background: transparent; height: {round(s(6))}px; margin: 0; }}"
    f"QScrollBar::handle {{ background: rgba(255,255,255,77); border-radius: {round(s(3))}px; min-height: 24px; min-width: 24px; }}"
    "QScrollBar::handle:hover { background: rgba(255,255,255,115); }"
    "QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }"
    "QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }"
)


def style_edit(edit, placeholder=""):
    """Transparent, borderless, white 13px text; muted placeholder; white 35% selection; dark thin scrollbars."""
    edit.setObjectName("island_edit")
    edit.setFont(font(13))
    edit.setPlaceholderText(placeholder)
    pal = edit.palette()
    pal.setColor(QPalette.ColorRole.PlaceholderText, MUTED)
    edit.setPalette(pal)
    edit.setStyleSheet("#island_edit { background: transparent; color: #FFFFFF; border: none;"
                       " selection-background-color: rgba(255,255,255,89); selection-color: #FFFFFF; }" + SCROLLBAR)
    return edit


class IField(QWidget):
    """#141414 card (radius 14) around a QTextEdit/QLineEdit: 1px hairline, 2px white outline while focused."""

    def __init__(self, edit, height, parent=None):
        super().__init__(parent)
        self._edit = edit
        self.setFixedHeight(round(s(height)))
        lay = QHBoxLayout(self)
        m = round(s(12))
        lay.setContentsMargins(m, round(s(8)), m, round(s(8)))
        lay.addWidget(edit)
        edit.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return False

    def paintEvent(self, e):
        p = _painter(self)
        r, rad = QRectF(self.rect()), s(14)
        p.setPen(NOPEN)
        p.setBrush(SURFACE)
        p.drawRoundedRect(r, rad, rad)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._edit.hasFocus():
            p.setPen(QPen(PAPER, 2))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), rad - 1, rad - 1)
        else:
            p.setPen(QPen(LINE, 1))
            p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), rad, rad)


class Eyebrow(QLabel):
    """11px uppercase muted label, +0.08em tracking. Always plain text."""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        f = font(11, QFont.Weight.Medium)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.08 * f.pixelSize())
        self.setFont(f)
        self.setStyleSheet(f"color: {MUTED.name()}; background: transparent;")
        self.setText(text)

    def setText(self, text):
        super().setText(text.upper())


class RailDots(QWidget):
    """Capsule position dots: 6px, active 19px white, inactive white 45%. Widths snap to whole pixels."""

    def __init__(self, count, index=0, parent=None):
        super().__init__(parent)
        self._n = count
        self._pos = Spring(self, float(index), 22.0, 0.7)
        self._pos.changed.connect(self.update)
        self.setFixedSize(round(s(19) + (count - 1) * (s(6) + s(4))), round(s(6)))

    def setIndex(self, i):
        self._pos.to(float(_clamp(i, 0, self._n - 1)))

    def paintEvent(self, e):
        p = _painter(self)
        p.setPen(NOPEN)
        h, x = round(s(6)), 0
        for i in range(self._n):
            k = _clamp(1.0 - abs(i - self._pos.pos))
            w = round(s(6) + (s(19) - s(6)) * k)
            p.setBrush(_mix(RAIL_DIM, PAPER, k))
            p.drawRoundedRect(QRectF(x, 0, w, h), h / 2, h / 2)
            x += w + round(s(4))


class Switch(_Ctl):
    """32x19. Off: #333 track, grey thumb. On: white track, black thumb. Thumb slides on a spring."""
    toggled = Signal(bool)

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self._on = bool(checked)
        self._sw = Spring(self, 1.0 if checked else 0.0, 22.0, 0.6)
        self._sw.changed.connect(self.update)
        self.setFixedSize(round(s(32)), round(s(19)))
        self.setAccessibleName("Switch")
        self.clicked.connect(lambda: self.setChecked(not self._on))

    def isChecked(self):
        return self._on

    def setChecked(self, v):
        if bool(v) != self._on:
            self._on = bool(v)
            self._sw.to(1.0 if v else 0.0)
            self.toggled.emit(self._on)

    def paintEvent(self, e):
        p = _painter(self)
        if not self.isEnabled():
            p.setOpacity(0.4)
        self._apply_press(p)
        k = self._sw.pos
        w, h = self.width(), self.height()
        p.setPen(NOPEN)
        p.setBrush(_mix(SWITCH_OFF, PAPER, k))
        p.drawRoundedRect(QRectF(0, 0, w, h), h / 2, h / 2)
        inset = s(3)
        d = h - 2 * inset
        p.setBrush(_mix(MUTED, INK, k))
        p.drawEllipse(QRectF(inset + k * (w - h), inset, d, d))


class Seekbar(QWidget):
    """6px capsule track (white 30%), white fill, min fill 6px. `changed(float)` only when the user drags."""
    changed = Signal(float)

    def __init__(self, value=0.0, parent=None, stops=None):
        super().__init__(parent)
        self._v = _clamp(value)
        self._stops = stops  # list of colours: the track becomes a gradient and the fill a round thumb
        self.setFixedHeight(round(s(19)))
        self.setMinimumWidth(round(s(60)))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Seek")

    def value(self):
        return self._v

    def setValue(self, v):
        self._v = _clamp(v)
        self.update()

    def _drag(self, e):
        self.setValue(e.position().x() / max(1, self.width()))
        self.changed.emit(self._v)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag(e)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._drag(e)

    def paintEvent(self, e):
        p = _painter(self)
        p.setPen(NOPEN)
        th = round(s(6))
        y = (self.height() - th) / 2
        if self._stops:
            g = QLinearGradient(0, 0, self.width(), 0)
            for i, c in enumerate(self._stops):
                g.setColorAt(i / (len(self._stops) - 1), c)
            p.setBrush(g)
            p.drawRoundedRect(QRectF(0, y, self.width(), th), th / 2, th / 2)
            d = round(s(15))
            p.setBrush(PAPER)
            p.drawEllipse(QRectF(self._v * (self.width() - d), (self.height() - d) / 2, d, d))
            return
        p.setBrush(RAIL_TRACK)
        p.drawRoundedRect(QRectF(0, y, self.width(), th), th / 2, th / 2)
        p.setBrush(PAPER)
        p.drawRoundedRect(QRectF(0, y, max(th, self._v * self.width()), th), th / 2, th / 2)


# ---- preview gallery ------------------------------------------------------------------------------------
class _Demo(QWidget):
    """White 'screen' with an ink island docked to its top or right edge. `body` = island body rect in widget coords."""

    def __init__(self, dock, g, paint=None, margin=12):
        super().__init__()
        m, self._paint = margin, paint
        if dock == "top":
            self.setFixedSize(round(g.w + 2 * g.ear + 2 * m), round(g.h + m))
            ox, oy, self.body = m, 0, QRectF(m + g.ear, 0, g.w, g.h)
        else:
            self.setFixedSize(round(g.w + m), round(g.h + 2 * g.ear + 2 * m))
            ox, oy, self.body = m, m, QRectF(m, m + g.ear, g.w, g.h)
        self.path = docked_path(dock, g.w, g.h, g.r, g.ear).translated(ox, oy)

    def paintEvent(self, e):
        p = _painter(self)
        p.fillRect(self.rect(), PAPER)
        p.setPen(NOPEN)
        p.setBrush(INK)
        p.drawPath(self.path)
        if self._paint:
            p.setClipPath(self.path)
            self._paint(p, self.body)


def _row(*items, gap=8, fill=False):
    lay = QHBoxLayout()
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(round(s(gap)))
    for it in items:
        lay.addStretch(1) if it is None else lay.addWidget(it)
    if not fill:
        lay.addStretch(1)
    return lay


def _toggle(b):
    b.clicked.connect(lambda: b.setChecked(not b.isChecked()))
    return b


def _label(text):
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setText(text)
    lab.setFont(font(13))
    lab.setStyleSheet(f"color: {PAPER.name()}; background: transparent;")
    return lab


def _open_top():
    def paint(p, b):
        paint_face(p, QRectF(b.center().x() - s(48), b.top() + s(8), s(96), s(25)), mood="think")
    d = _Demo("top", TOP_OPEN, paint)
    b, ins = d.body, s(INSET)
    play = IBtn(icon="play", kind="round", parent=d)
    play.setToolTip("Play")
    px = round(b.center().x() - play.width() / 2)
    py = round(b.top() + s(56))
    play.move(px, py)
    for name, x in (("prev", px - round(s(16)) - round(s(35))), ("next", px + play.width() + round(s(16)))):
        g = IBtn(icon=name, kind="ghost", parent=d)
        g.setToolTip(name.capitalize())
        g.move(x, py + round((s(45) - s(35)) / 2))
    seek = Seekbar(0.4, d)
    seek.setGeometry(round(b.left() + ins), round(b.top() + s(110)), round(b.width() - 2 * ins), seek.height())
    dots = RailDots(4, 1, d)
    dots.move(round(b.right() - ins - dots.width()), round(b.top() + s(16)))
    return d


def _side_open():
    d = _Demo("right", SIDE_OPEN)
    b, ins = d.body, round(s(INSET))
    lay = QVBoxLayout(d)
    lay.setContentsMargins(round(b.left()) + ins, round(b.top()) + ins, ins, round(d.height() - b.bottom()) + ins)
    lay.setSpacing(round(s(12)))
    edit = style_edit(QTextEdit(), "Describe the change")
    lay.addWidget(Eyebrow("Helper"))
    lay.addWidget(IField(edit, 150))
    tips = [("attach", "Attach"), ("paste", "Paste"), ("refresh", "Refresh")]
    btns = []
    for n, tip in tips:
        g = IBtn(icon=n, kind="ghost")
        g.setToolTip(tip)
        btns.append(g)
    lay.addLayout(_row(*btns, None, IBtn("Ask", "claude", "primary"), fill=True))
    lay.addLayout(_row(_toggle(IBtn("Part", kind="chip", checked=True)), _toggle(IBtn("Sketch", kind="chip")),
                       _toggle(IBtn("Assembly", kind="chip"))))
    lay.addLayout(_row(_toggle(IBtn("Sync", "sync", "tile", True)), _toggle(IBtn("Part", "cube", "tile")),
                       _toggle(IBtn("Setup", "gear", "tile"))))
    lay.addLayout(_row(_label("Auto sync"), None, Switch(True), fill=True))
    lay.addStretch(1)
    return d


def preview():
    root = QWidget()
    root.setWindowTitle("Island UI kit")
    pal = root.palette()
    pal.setColor(QPalette.ColorRole.Window, INK)
    root.setPalette(pal)
    root.setAutoFillBackground(True)
    outer = QHBoxLayout(root)
    outer.setContentsMargins(24, 24, 24, 24)
    outer.setSpacing(28)
    left = QVBoxLayout()
    left.setSpacing(10)
    outer.addLayout(left)
    outer.addWidget(_side_open(), 0, Qt.AlignmentFlag.AlignTop)

    bars = [("idle", None), ("progress", 0.6), ("working", None), ("attention", None), ("done", None), ("text", "12:30")]
    left.addWidget(Eyebrow("Collapsed bars, top dock"))
    left.addLayout(_row(*[_Demo("top", TOP_PILL, lambda p, b, k=k, v=v: paint_bar(p, b, k, v, 0.35, "h"))
                          for k, v in bars]))
    left.addWidget(Eyebrow("Collapsed bars, right dock (rotated)"))
    left.addLayout(_row(*[_Demo("right", SIDE_PILL, lambda p, b, k=k, v=v: paint_bar(p, b, k, v, 0.35, "v"))
                          for k, v in bars]))
    left.addWidget(Eyebrow("Pill, peek, open"))
    left.addLayout(_row(
        _Demo("top", TOP_PILL, lambda p, b: paint_bar(p, b, "idle")),
        _Demo("top", TOP_PEEK, lambda p, b: paint_face_on_ink(p, b)),
        _Demo("top", TOP_PEEK, lambda p, b: paint_face_on_ink(p, b, blink=0.7, look=0.5)), gap=16))
    left.addWidget(_open_top())
    left.addWidget(Eyebrow("Buttons"))
    off = IBtn("Disabled", kind="primary")
    off.setEnabled(False)
    left.addLayout(_row(IBtn("Open", "cube", "primary"), IBtn("Sync", "sync", "primary"),
                        IBtn(icon="check", kind="round"), IBtn(icon="gear", kind="ghost"), off))
    left.addLayout(_row(_toggle(IBtn("Part", kind="chip", checked=True)), _toggle(IBtn("Sketch", kind="chip")),
                        IBtn("Check", "check", "chip")))
    left.addLayout(_row(_toggle(IBtn("Sync", "sync", "tile", True)), _toggle(IBtn("Part", "cube", "tile")),
                        _toggle(IBtn("Setup", "gear", "tile")), _toggle(IBtn("Help", "question", "tile"))))
    left.addWidget(Eyebrow("Dots, switches, seekbar"))
    seek = Seekbar(0.55)
    seek.setFixedWidth(round(s(160)))
    left.addLayout(_row(RailDots(5, 2), Switch(), Switch(True), seek, gap=16))
    left.addWidget(Eyebrow("Icons"))
    icons = []
    for n in ICONS:
        g = IBtn(icon=n, kind="ghost")
        g.setToolTip(n)
        icons.append(g)
    left.addLayout(_row(*icons, gap=2))
    left.addStretch(1)
    return root


if __name__ == "__main__":
    app = QApplication([])
    w = preview()
    w.show()
    app.processEvents()
    w.grab().save(sys.argv[1] if len(sys.argv) > 1 else "island_ui_preview.png")
