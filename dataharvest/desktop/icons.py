"""Authored monochromatic vector line icons and original DataHarvest Pro brand mark."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def render_brand_pixmap(size: int = 64) -> QPixmap:
    """Render the original DataHarvest Pro geometric brand mark (layered harvest rows inside rounded squircle)."""
    dpr = 2.0
    px = int(size * dpr)
    pixmap = QPixmap(px, px)
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    margin = size * 0.06
    rect = QRectF(margin, margin, size - 2 * margin, size - 2 * margin)
    radius = size * 0.24
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#F4F4F5"))
    painter.drawRoundedRect(rect, radius, radius)

    # Crisp dark geometric structured-rows + golden harvest dot motif
    dark = QColor("#121214")
    painter.setBrush(dark)
    bar_h = size * 0.115
    left_x = size * 0.25
    w_full = size * 0.50
    w_mid = size * 0.34

    painter.drawRoundedRect(QRectF(left_x, size * 0.27, w_full, bar_h), bar_h / 2, bar_h / 2)
    painter.drawRoundedRect(QRectF(left_x, size * 0.445, w_full, bar_h), bar_h / 2, bar_h / 2)
    painter.drawRoundedRect(QRectF(left_x, size * 0.62, w_mid, bar_h), bar_h / 2, bar_h / 2)

    painter.setBrush(QColor("#D99B26"))
    dot_d = bar_h * 1.08
    painter.drawEllipse(QRectF(left_x + w_full - dot_d, size * 0.616, dot_d, dot_d))

    painter.end()
    return pixmap


def render_brand_icon() -> QIcon:
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_brand_pixmap(sz))
    return icon


def export_brand_ico(output_path: str | Path) -> Path:
    """Save multi-resolution Windows .ico file for PyInstaller executable and shortcuts."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pm = render_brand_pixmap(256)
    pm.save(str(out), "ICO")
    return out


def make_icon(name: str, color: str = "#F4F4F5", size: int = 18, stroke: float = 1.75) -> QIcon:
    """Draw crisp 2x HiDPI monochromatic vector line icons with consistent round caps."""
    dpr = 2.0
    px = int(size * dpr)
    pixmap = QPixmap(px, px)
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)

    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size)

    if name == "plus":
        p.drawLine(QPointF(s * 0.5, s * 0.22), QPointF(s * 0.5, s * 0.78))
        p.drawLine(QPointF(s * 0.22, s * 0.5), QPointF(s * 0.78, s * 0.5))

    elif name == "search":
        p.drawEllipse(QRectF(s * 0.18, s * 0.18, s * 0.48, s * 0.48))
        p.drawLine(QPointF(s * 0.59, s * 0.59), QPointF(s * 0.82, s * 0.82))

    elif name == "globe":
        r = QRectF(s * 0.15, s * 0.15, s * 0.70, s * 0.70)
        p.drawEllipse(r)
        p.drawLine(QPointF(s * 0.16, s * 0.50), QPointF(s * 0.84, s * 0.50))
        p.drawEllipse(QRectF(s * 0.33, s * 0.15, s * 0.34, s * 0.70))

    elif name == "sliders":
        for idx, (y_frac, dot_x) in enumerate(((0.28, 0.38), (0.50, 0.66), (0.72, 0.44))):
            y = s * y_frac
            p.drawLine(QPointF(s * 0.18, y), QPointF(s * 0.82, y))
            p.setBrush(QColor("#19191B"))
            p.drawEllipse(QPointF(s * dot_x, y), s * 0.08, s * 0.08)
            p.setBrush(Qt.BrushStyle.NoBrush)

    elif name == "eye":
        path = QPainterPath()
        path.moveTo(s * 0.12, s * 0.50)
        path.quadTo(s * 0.50, s * 0.18, s * 0.88, s * 0.50)
        path.quadTo(s * 0.50, s * 0.82, s * 0.12, s * 0.50)
        p.drawPath(path)
        p.drawEllipse(QPointF(s * 0.50, s * 0.50), s * 0.12, s * 0.12)

    elif name == "sheet":
        rect = QRectF(s * 0.18, s * 0.16, s * 0.64, s * 0.68)
        p.drawRoundedRect(rect, 2.5, 2.5)
        p.drawLine(QPointF(s * 0.18, s * 0.38), QPointF(s * 0.82, s * 0.38))
        p.drawLine(QPointF(s * 0.18, s * 0.60), QPointF(s * 0.82, s * 0.60))
        p.drawLine(QPointF(s * 0.44, s * 0.16), QPointF(s * 0.44, s * 0.84))

    elif name == "play":
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.22)
        path.lineTo(s * 0.76, s * 0.50)
        path.lineTo(s * 0.30, s * 0.78)
        path.closeSubpath()
        p.setBrush(QColor(color))
        p.drawPath(path)

    elif name == "pause":
        p.drawLine(QPointF(s * 0.36, s * 0.24), QPointF(s * 0.36, s * 0.76))
        p.drawLine(QPointF(s * 0.64, s * 0.24), QPointF(s * 0.64, s * 0.76))

    elif name == "stop":
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.26, s * 0.48, s * 0.48), 2.0, 2.0)

    elif name == "check":
        path = QPainterPath()
        path.moveTo(s * 0.20, s * 0.52)
        path.lineTo(s * 0.41, s * 0.73)
        path.lineTo(s * 0.80, s * 0.28)
        p.drawPath(path)

    elif name == "refresh":
        arc_rect = QRectF(s * 0.18, s * 0.18, s * 0.64, s * 0.64)
        p.drawArc(arc_rect, 35 * 16, 285 * 16)
        p.drawLine(QPointF(s * 0.78, s * 0.18), QPointF(s * 0.78, s * 0.38))
        p.drawLine(QPointF(s * 0.58, s * 0.38), QPointF(s * 0.78, s * 0.38))

    elif name == "alert":
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.18)
        path.lineTo(s * 0.85, s * 0.80)
        path.lineTo(s * 0.15, s * 0.80)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.50, s * 0.42), QPointF(s * 0.50, s * 0.60))
        p.drawPoint(QPointF(s * 0.50, s * 0.71))

    elif name == "folder":
        path = QPainterPath()
        path.moveTo(s * 0.14, s * 0.28)
        path.lineTo(s * 0.40, s * 0.28)
        path.lineTo(s * 0.48, s * 0.38)
        path.lineTo(s * 0.86, s * 0.38)
        path.lineTo(s * 0.86, s * 0.78)
        path.lineTo(s * 0.14, s * 0.78)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "external":
        p.drawLine(QPointF(s * 0.44, s * 0.56), QPointF(s * 0.80, s * 0.20))
        p.drawLine(QPointF(s * 0.58, s * 0.20), QPointF(s * 0.80, s * 0.20))
        p.drawLine(QPointF(s * 0.80, s * 0.20), QPointF(s * 0.80, s * 0.42))
        path = QPainterPath()
        path.moveTo(s * 0.48, s * 0.26)
        path.lineTo(s * 0.22, s * 0.26)
        path.lineTo(s * 0.22, s * 0.78)
        path.lineTo(s * 0.74, s * 0.78)
        path.lineTo(s * 0.74, s * 0.52)
        p.drawPath(path)

    elif name == "gear":
        p.drawEllipse(QPointF(s * 0.50, s * 0.50), s * 0.16, s * 0.16)
        p.drawEllipse(QPointF(s * 0.50, s * 0.50), s * 0.32, s * 0.32)
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            p.drawLine(
                QPointF(s * 0.50 + dx * s * 0.32, s * 0.50 + dy * s * 0.32),
                QPointF(s * 0.50 + dx * s * 0.41, s * 0.50 + dy * s * 0.41),
            )

    elif name == "history":
        p.drawEllipse(QRectF(s * 0.16, s * 0.16, s * 0.68, s * 0.68))
        p.drawLine(QPointF(s * 0.50, s * 0.32), QPointF(s * 0.50, s * 0.52))
        p.drawLine(QPointF(s * 0.50, s * 0.52), QPointF(s * 0.66, s * 0.60))

    elif name == "trash":
        p.drawLine(QPointF(s * 0.22, s * 0.28), QPointF(s * 0.78, s * 0.28))
        p.drawRoundedRect(QRectF(s * 0.28, s * 0.28, s * 0.44, s * 0.54), 2.0, 2.0)
        p.drawLine(QPointF(s * 0.40, s * 0.20), QPointF(s * 0.60, s * 0.20))

    elif name == "arrow_left":
        p.drawLine(QPointF(s * 0.78, s * 0.50), QPointF(s * 0.22, s * 0.50))
        p.drawLine(QPointF(s * 0.42, s * 0.30), QPointF(s * 0.22, s * 0.50))
        p.drawLine(QPointF(s * 0.42, s * 0.70), QPointF(s * 0.22, s * 0.50))

    elif name == "chevron_down":
        p.drawLine(QPointF(s * 0.26, s * 0.38), QPointF(s * 0.50, s * 0.62))
        p.drawLine(QPointF(s * 0.50, s * 0.62), QPointF(s * 0.74, s * 0.38))

    elif name == "chevron_right":
        p.drawLine(QPointF(s * 0.38, s * 0.26), QPointF(s * 0.62, s * 0.50))
        p.drawLine(QPointF(s * 0.62, s * 0.50), QPointF(s * 0.38, s * 0.74))

    elif name == "sparkles":
        path = QPainterPath()
        path.moveTo(s * 0.50, s * 0.16)
        path.quadTo(s * 0.53, s * 0.47, s * 0.84, s * 0.50)
        path.quadTo(s * 0.53, s * 0.53, s * 0.50, s * 0.84)
        path.quadTo(s * 0.47, s * 0.53, s * 0.16, s * 0.50)
        path.quadTo(s * 0.47, s * 0.47, s * 0.50, s * 0.16)
        p.drawPath(path)

    else:
        p.drawEllipse(QRectF(s * 0.25, s * 0.25, s * 0.50, s * 0.50))

    p.end()
    return QIcon(pixmap)
