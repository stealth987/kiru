"""Kiru's looks: their colors, fonts and shapes, and the changes you make to them in Settings (kept in style.json).

A new look is one more entry in STYLES. Everything on screen reads its colors from island_ui's tokens and from this file
while it paints, so `use()` and a repaint are all a change takes.
"""
import json, os, re

from PySide6.QtGui import QColor

import clip_time as ct
import island_ui as ui

FILE = os.path.join(ct.HOME, "style.json")
COLORS, FONTS = ("text", "accent", "button", "back"), ("titles", "body")
STYLES = {
    "kiru": {"name": "Black and blue", "text": "#FFFFFF", "accent": "#00E7FF", "button": "#FFFFFF", "back": "#000000",
             "titles": "Bahnschrift", "body": "Poppins", "stripes": (), "deck": False},
    # 1970s and 80s tape decks: a warm plastic shell, one loud orange, a dark screen with a lit counter
    "cassette": {"name": "Cassette", "text": "#2A1A17", "accent": "#F2842B", "button": "#2A1A17", "back": "#E6DAC2",
                 "titles": "Century Gothic", "body": "Bahnschrift", "stripes": ("#2E8C84", "#E9B530", "#EC7A2C", "#B8392B"), "deck": True},
}
SCREEN = QColor("#150D0C")  # the deck's dark glass, behind the video and the counter
BLACK, WHITE = QColor("#000000"), QColor("#FFFFFF")


def light(c):
    """How bright a color looks, 0 to 1 (WCAG)."""
    r, g, b = (x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in (c.redF(), c.greenF(), c.blueF()))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def readable(c, on, least=3.0):
    """`c`, pushed toward black or white only as far as it takes to be read on `on`."""
    end = max(BLACK, WHITE, key=lambda x: contrast(x, on))
    return next((m for m in (ui._mix(c, end, i / 20) for i in range(21)) if contrast(m, on) >= least), end)


def resolve(name, own=None):
    """A look with your own colors and fonts laid over it."""
    look = {**STYLES[name], **(own or {})}
    c = {k: QColor(look[k]) for k in COLORS}
    c["text"] = readable(c["text"], c["back"])
    def best(on):  # the look's own two colors if one of them reads well, or else plain black or white
        mine = max(c["back"], c["text"], key=lambda x: contrast(x, on))
        return mine if contrast(mine, on) >= 4.5 else max(BLACK, WHITE, key=lambda x: contrast(x, on))
    c["on_button"], c["on_accent"] = best(c["button"]), best(c["accent"])
    c["muted"] = readable(ui._mix(c["text"], c["back"], 0.35), c["back"], min(4.5, contrast(c["text"], c["back"])))
    return {**look, **c}


now = resolve("kiru")


def use(name, own=None):
    """Make a look the one in use."""
    global now
    now = c = resolve(name, own)
    see = lambda a: ui._alpha(c["text"], a)  # noqa: E731
    ui.INK, ui.PAPER, ui.MUTED, ui.ACCENT = c["back"], c["text"], c["muted"], c["accent"]
    ui.SURFACE, ui.SURFACE2, ui.LINE, ui.RAIL_DIM, ui.RAIL_TRACK = (see(a) for a in (26, 41, 46, 115, 77))
    ui.HOVER.update(surface=see(38), surface2=see(56), paper=ui._mix(c["button"], c["on_button"], 0.09))
    ui.FAMILIES = [c["body"], STYLES[name]["body"], "Segoe UI Variable Text", "Segoe UI"]


def load():
    """What was saved: (the look in use, your changes to each look). Anything unreadable in there is left out."""
    try:
        with open(FILE, encoding="utf-8") as f:
            saved = json.load(f)
        own = {n: {k: v for k, v in saved[n].items() if isinstance(v, str) and (k in FONTS or k in COLORS and re.fullmatch("#[0-9A-Fa-f]{6}", v))}
               for n in STYLES if isinstance(saved.get(n), dict)}
        return saved["style"] if saved.get("style") in STYLES else "kiru", own
    except (OSError, ValueError, AttributeError):
        return "kiru", {}


def save(name, own):
    write(FILE, {"style": name, **own})


def write(file, what):
    """Write json so that a crash halfway can't leave half a file."""
    with open(file + ".new", "w", encoding="utf-8") as f:
        json.dump(what, f, indent=2)
    os.replace(file + ".new", file)


def selftest():
    import tempfile
    global FILE
    for name in STYLES:
        c = resolve(name)
        assert contrast(c["text"], c["back"]) > 7 and contrast(c["muted"], c["back"]) >= 4.4, name
        assert contrast(c["on_button"], c["button"]) > 7 and contrast(c["on_accent"], c["accent"]) >= 4.5, name
    assert contrast(resolve("kiru", {"text": "#000000"})["text"], BLACK) >= 3  # black on black can't happen
    assert resolve("kiru")["muted"].name() == "#a6a6a6"
    real = FILE
    with tempfile.TemporaryDirectory() as d:
        FILE = os.path.join(d, "style.json")
        assert load() == ("kiru", {})
        save("cassette", {"cassette": {"accent": "#112233"}})
        assert load() == ("cassette", {"cassette": {"accent": "#112233"}})
        write(FILE, {"style": "gone", "kiru": {"accent": "red;}", "text": 5, "body": "Arial"}, "cassette": 3})
        assert load() == ("kiru", {"kiru": {"body": "Arial"}})
        for bad in ("[]", "{", "3"):
            with open(FILE, "w") as f:
                f.write(bad)
            assert load() == ("kiru", {})
    FILE = real


if __name__ == "__main__":
    selftest()
    print("selftest ok")
