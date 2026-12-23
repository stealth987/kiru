"""Draws Kiru's logo, a target ring sliced in two around a blue dot, into assets\\kiru.ico and assets\\kiru.png."""
import math, os, struct

from PySide6.QtCore import QBuffer, QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen

from kiru_app import HERE, smooth_rrect

SIZES = (256, 64, 48, 32, 24, 16)


def draw(n):
    img = QImage(n, n, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(n / 140, n / 140)
    p.fillPath(smooth_rrect(QRectF(0, 0, 140, 140), 36), QColor("#000000"))
    # small sizes get a bolder drawing, or the cut and the dot blur away
    radius, width, dot, gap, slide = (39, 17, 13, 13, 7) if n <= 32 else (36, 13, 11, 10, 7)
    p.translate(70, 70)
    p.rotate(18.4)  # the lean of the slash
    soft = 3  # rounds the ends of the cut
    big, small, edge = radius + width / 2 - soft / 2, radius - width / 2 + soft / 2, gap / 2 + soft / 2
    for side in (0, 180):  # the right half, then the left
        a, b = (math.degrees(math.acos(edge / r)) for r in (big, small))
        outer, inner = (QRectF(-r, -r, 2 * r, 2 * r) for r in (big, small))
        piece = QPainterPath()
        piece.arcMoveTo(outer, side + a)
        piece.arcTo(outer, side + a, -2 * a)
        piece.arcTo(inner, side - b, 2 * b)
        piece.closeSubpath()
        piece.translate(0, -slide if side else slide)
        p.setPen(QPen(QColor("#FFFFFF"), soft, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(piece)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#00E7FF"))
    p.drawEllipse(QPointF(0, 0), dot, dot)
    p.end()
    return img


def png_bytes(img):
    ba, buf = QByteArray(), QBuffer()
    buf.setBuffer(ba)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def write_ico(path):
    pngs = [png_bytes(draw(n)) for n in SIZES]
    head, body, offset = struct.pack("<HHH", 0, 1, len(SIZES)), b"", 6 + 16 * len(SIZES)
    for n, data in zip(SIZES, pngs):  # PNG-compressed entries, supported since Vista; 0 means 256
        head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
        body += data
        offset += len(data)
    with open(path, "wb") as f:
        f.write(head + body)


if __name__ == "__main__":
    QGuiApplication([])
    write_ico(os.path.join(HERE, "assets", "kiru.ico"))
    draw(1024).save(os.path.join(HERE, "assets", "kiru.png"))
