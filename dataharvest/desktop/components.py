"""Reusable Roomy-inspired PySide6 components with subtle, performance-conscious animations."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QRectF, QSize, QTimer, QVariantAnimation, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from dataharvest.desktop import theme
from dataharvest.desktop.icons import make_icon


class RoomyCard(QFrame):
    """Anti-aliased rounded dark card (#19191B) with 1px subtle border (#27272A)."""

    def __init__(
        self,
        parent: QWidget | None = None,
        radius: int = 16,
        padding: tuple[int, int, int, int] = (24, 22, 24, 22),
        bg_color: str = theme.BG_CARD,
        border_color: str = theme.BORDER_SUBTLE,
    ) -> None:
        super().__init__(parent)
        self._radius = radius
        self._bg = QColor(bg_color)
        self._border = QColor(border_color)
        self.body_layout = QVBoxLayout(self)
        self.body_layout.setContentsMargins(*padding)
        self.body_layout.setSpacing(12)

    def set_colors(self, bg_color: str, border_color: str) -> None:
        self._bg = QColor(bg_color)
        self._border = QColor(border_color)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setBrush(self._bg)
        painter.setPen(QPen(self._border, 1.0))
        painter.drawRoundedRect(rect, self._radius, self._radius)
        painter.end()


class IconWell(QFrame):
    """36x36 rounded dark square icon container inside Roomy cards."""

    def __init__(self, icon_name: str, color: str = theme.TEXT_SECONDARY, size: int = 38, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._icon = make_icon(icon_name, color=color, size=18)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setBrush(QColor(theme.BG_SECONDARY))
        painter.setPen(QPen(QColor(theme.BORDER_SUBTLE), 1.0))
        painter.drawRoundedRect(rect, 10.0, 10.0)
        pm = self._icon.pixmap(18, 18)
        x = (self.width() - 18) / 2
        y = (self.height() - 18) / 2
        painter.drawPixmap(int(x), int(y), pm)
        painter.end()


class StatusPill(QLabel):
    """Subtle rounded status pill matching Roomy's calm badge style ('Ready', 'Checking', 'Access restricted')."""

    _VARIANTS = {
        "amber": (theme.ACCENT_PROGRESS, theme.ACCENT_AMBER_BG, theme.ACCENT_AMBER_BORDER),
        "success": (theme.STATUS_SUCCESS, theme.STATUS_SUCCESS_BG, theme.STATUS_SUCCESS_BORDER),
        "error": (theme.STATUS_ERROR, theme.STATUS_ERROR_BG, theme.STATUS_ERROR_BORDER),
        "neutral": (theme.TEXT_SECONDARY, theme.BG_SECONDARY, theme.BORDER_SUBTLE),
    }

    def __init__(self, text: str = "", variant: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setFont(theme.make_font(12, QFont.Weight.DemiBold))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_status(text, variant)

    def set_status(self, text: str, variant: str = "neutral") -> None:
        fg, bg, border = self._VARIANTS.get(variant, self._VARIANTS["neutral"])
        self.setText(text)
        self.setVisible(bool(text))
        self.setStyleSheet(
            f"""
            QLabel {{
                color: {fg};
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 11px;
                padding: 3px 11px;
            }}
            """
        )


class AnimatedProgressBar(QWidget):
    """Thin rounded Roomy progress bar (8px tall, #F4C65E fill) with 180ms smooth interpolation."""

    def __init__(
        self,
        fill_color: str = theme.ACCENT_PROGRESS,
        height: int = 8,
        reduced_motion: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self._fill_color = QColor(fill_color)
        self._track_color = QColor(theme.BORDER_SUBTLE)
        self._progress = 0.0
        self._indeterminate = False
        self._indet_offset = 0.0
        self.reduced_motion = reduced_motion

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)

        self._indet_timer = QTimer(self)
        self._indet_timer.setInterval(32)
        self._indet_timer.timeout.connect(self._step_indeterminate)

    def set_fill_color(self, hex_color: str) -> None:
        self._fill_color = QColor(hex_color)
        self.update()

    def set_indeterminate(self, active: bool) -> None:
        if self._indeterminate == active:
            return
        self._indeterminate = active
        if active and not self.reduced_motion:
            self._indet_timer.start()
        else:
            self._indet_timer.stop()
        self.update()

    def set_progress(self, fraction: float, animate: bool = True) -> None:
        clamped = max(0.0, min(1.0, float(fraction)))
        self.set_indeterminate(False)
        if not animate or self.reduced_motion or abs(clamped - self._progress) < 0.002:
            self._anim.stop()
            self._progress = clamped
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._progress)
        self._anim.setEndValue(clamped)
        self._anim.start()

    def _on_anim_value(self, val: float) -> None:
        self._progress = float(val)
        self.update()

    def _step_indeterminate(self) -> None:
        self._indet_offset = (self._indet_offset + 0.025) % 1.0
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        h = float(self.height())
        w = float(self.width())
        r = h / 2.0

        painter.setBrush(self._track_color)
        painter.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)

        painter.setBrush(self._fill_color)
        if self._indeterminate:
            seg_w = max(h * 3, w * 0.28)
            x = (w + seg_w) * self._indet_offset - seg_w * 0.5
            x_clamped = max(0.0, min(w - h, x))
            draw_w = max(h, min(seg_w, w - x_clamped))
            painter.drawRoundedRect(QRectF(x_clamped, 0.0, draw_w, h), r, r)
        elif self._progress > 0.001:
            fill_w = max(h, w * self._progress)
            painter.drawRoundedRect(QRectF(0.0, 0.0, min(w, fill_w), h), r, r)

        painter.end()


class AnimatedCounterLabel(QLabel):
    """Large tabular numeric counter with subtle 200ms count-up animation."""

    def __init__(
        self,
        initial: int = 0,
        size_px: int = 40,
        suffix: str = "",
        reduced_motion: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._current = initial
        self._suffix = suffix
        self.reduced_motion = reduced_motion
        self.setFont(theme.make_font(size_px, QFont.Weight.Bold, tabular=True))
        self.setStyleSheet(f"color: {theme.TEXT_PRIMARY};")

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_tick)
        self._render_value(initial)

    def set_value(self, target: int, animate: bool = True) -> None:
        target = int(target)
        if not animate or self.reduced_motion or target == self._current:
            self._anim.stop()
            self._current = target
            self._render_value(target)
            return
        self._anim.stop()
        self._anim.setStartValue(self._current)
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_tick(self, value: int | float) -> None:
        self._current = int(round(float(value)))
        self._render_value(self._current)

    def _render_value(self, val: int) -> None:
        self.setText(f"{val:,}{self._suffix}")


class PrimaryButton(QPushButton):
    """High-contrast Roomy primary action button (#F4F4F5 surface, #18181B dark text & crisp icon)."""

    def __init__(self, text: str, icon_name: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(theme.make_font(14, QFont.Weight.DemiBold))
        self.setMinimumHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        if icon_name:
            self.setIcon(make_icon(icon_name, color=theme.BTN_PRIMARY_TEXT, size=16))
            self.setIconSize(QSize(16, 16))
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {theme.BTN_PRIMARY_BG};
                color: {theme.BTN_PRIMARY_TEXT};
                border: none;
                border-radius: 10px;
                padding: 9px 20px;
            }}
            QPushButton:hover {{
                background-color: {theme.BTN_PRIMARY_HOVER};
            }}
            QPushButton:pressed {{
                background-color: {theme.BTN_PRIMARY_PRESSED};
            }}
            QPushButton:disabled {{
                background-color: {theme.BORDER_SUBTLE};
                color: {theme.TEXT_MUTED};
            }}
            """
        )


class SecondaryButton(QPushButton):
    """Subtle dark secondary action button (#222225 surface, 1px #27272A border)."""

    def __init__(self, text: str, icon_name: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(theme.make_font(13, QFont.Weight.Medium))
        self.setMinimumHeight(38)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        if icon_name:
            self.setIcon(make_icon(icon_name, color=theme.TEXT_PRIMARY, size=15))
            self.setIconSize(QSize(15, 15))
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {theme.BG_SECONDARY};
                color: {theme.TEXT_PRIMARY};
                border: 1px solid {theme.BORDER_SUBTLE};
                border-radius: 10px;
                padding: 7px 16px;
            }}
            QPushButton:hover {{
                background-color: {theme.BG_HOVER};
                border: 1px solid {theme.BORDER_HOVER};
            }}
            QPushButton:pressed {{
                background-color: #1F1F22;
            }}
            QPushButton:disabled {{
                background-color: #18181A;
                color: {theme.TEXT_MUTED};
                border: 1px solid #222225;
            }}
            """
        )


class GhostLinkButton(QPushButton):
    """Minimal text-only secondary link button for progressive disclosure or navigation."""

    def __init__(self, text: str, icon_name: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFont(theme.make_font(13, QFont.Weight.Medium))
        if icon_name:
            self.setIcon(make_icon(icon_name, color=theme.TEXT_SECONDARY, size=14))
            self.setIconSize(QSize(14, 14))
        self.setStyleSheet(
            f"""
            QPushButton {{
                background: transparent;
                color: {theme.TEXT_SECONDARY};
                border: none;
                padding: 6px 8px;
                border-radius: 8px;
            }}
            QPushButton:hover {{
                color: {theme.TEXT_PRIMARY};
                background-color: #1D1D20;
            }}
            """
        )


class HeaderIconButton(QToolButton):
    """Minimal monochromatic icon button for the top bar."""

    def __init__(self, icon_name: str, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setIcon(make_icon(icon_name, color=theme.TEXT_SECONDARY, size=17))
        self.setIconSize(QSize(17, 17))
        self.setFixedSize(34, 34)
        self.setStyleSheet(
            f"""
            QToolButton {{
                background: transparent;
                border: none;
                border-radius: 8px;
            }}
            QToolButton:hover {{
                background-color: {theme.BG_SECONDARY};
            }}
            """
        )


class ScreenHeader(QWidget):
    """Large friendly page headline and calm plain-English subtitle (no kicker/eyebrow)."""

    def __init__(self, headline: str, description: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(8)

        self.headline_label = QLabel(headline)
        self.headline_label.setFont(theme.make_font(36, QFont.Weight.Bold))
        self.headline_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY};")
        self.headline_label.setWordWrap(True)

        self.desc_label = QLabel(description)
        self.desc_label.setFont(theme.make_font(15, QFont.Weight.Normal))
        self.desc_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY};")
        self.desc_label.setWordWrap(True)

        layout.addWidget(self.headline_label)
        layout.addWidget(self.desc_label)


class PrimaryActionRow(QWidget):
    """Left-aligned primary button paired with calm inline reassurance micro-copy, matching Roomy."""

    def __init__(
        self,
        button_text: str,
        reassurance_text: str = "",
        icon_name: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(16)

        self.primary_btn = PrimaryButton(button_text, icon_name=icon_name)
        self.note_label = QLabel(reassurance_text)
        self.note_label.setFont(theme.make_font(13, QFont.Weight.Normal))
        self.note_label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        self.note_label.setWordWrap(True)

        layout.addWidget(self.primary_btn, 0)
        layout.addWidget(self.note_label, 1)


class ExpandableSection(QWidget):
    """Progressive disclosure section keeping advanced controls collapsed by default."""

    def __init__(self, title: str = "Advanced options", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._expanded = False
        self._title = title
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 4)
        root.setSpacing(8)

        self.toggle_btn = GhostLinkButton(title, icon_name="chevron_right")
        self.toggle_btn.clicked.connect(self.toggle)

        self.content_card = RoomyCard(radius=14, padding=(18, 16, 18, 16))
        self.content_card.setVisible(False)
        self.content_layout = self.content_card.body_layout

        root.addWidget(self.toggle_btn, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.content_card)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.content_card.setVisible(expanded)
        icon_name = "chevron_down" if expanded else "chevron_right"
        self.toggle_btn.setIcon(make_icon(icon_name, color=theme.TEXT_SECONDARY, size=14))


class FriendlyAlertCard(RoomyCard):
    """Customer-friendly error/notice card explaining what happened, data safety, and next steps."""

    def __init__(
        self,
        on_show_diagnostics: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            radius=14,
            padding=(18, 16, 18, 16),
            bg_color=theme.STATUS_ERROR_BG,
            border_color=theme.STATUS_ERROR_BORDER,
        )
        self._on_show_diagnostics = on_show_diagnostics
        self._technical_detail = ""
        self.setVisible(False)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.title_lbl = QLabel("")
        self.title_lbl.setFont(theme.make_font(14, QFont.Weight.DemiBold))
        self.title_lbl.setStyleSheet(f"color: {theme.TEXT_PRIMARY};")
        self.title_lbl.setWordWrap(True)
        top.addWidget(self.title_lbl, 1)

        self.diag_btn = GhostLinkButton("Technical details")
        self.diag_btn.clicked.connect(self._emit_diag)
        top.addWidget(self.diag_btn, 0)

        self.safety_lbl = QLabel("")
        self.safety_lbl.setFont(theme.make_font(13, QFont.Weight.Normal))
        self.safety_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY};")
        self.safety_lbl.setWordWrap(True)

        self.action_lbl = QLabel("")
        self.action_lbl.setFont(theme.make_font(13, QFont.Weight.Medium))
        self.action_lbl.setStyleSheet(f"color: {theme.TEXT_PRIMARY};")
        self.action_lbl.setWordWrap(True)

        self.body_layout.addLayout(top)
        self.body_layout.addWidget(self.safety_lbl)
        self.body_layout.addWidget(self.action_lbl)

    def show_friendly_error(
        self,
        what_happened: str,
        data_safety: str,
        what_to_do_next: str,
        technical_detail: str = "",
        variant: str = "error",
    ) -> None:
        if variant == "amber":
            self.set_colors(theme.ACCENT_AMBER_BG, theme.ACCENT_AMBER_BORDER)
        elif variant == "success":
            self.set_colors(theme.STATUS_SUCCESS_BG, theme.STATUS_SUCCESS_BORDER)
        else:
            self.set_colors(theme.STATUS_ERROR_BG, theme.STATUS_ERROR_BORDER)

        self.title_lbl.setText(what_happened)
        self.safety_lbl.setText(data_safety)
        self.safety_lbl.setVisible(bool(data_safety))
        self.action_lbl.setText(what_to_do_next)
        self.action_lbl.setVisible(bool(what_to_do_next))
        self._technical_detail = technical_detail
        self.diag_btn.setVisible(bool(technical_detail and self._on_show_diagnostics))
        self.setVisible(True)

    def clear_alert(self) -> None:
        self.setVisible(False)

    def _emit_diag(self) -> None:
        if self._on_show_diagnostics and self._technical_detail:
            self._on_show_diagnostics(self._technical_detail)


class CenteredStage(QScrollArea):
    """Scrollable viewport centering a constrained 760px (or wider) content column with generous breathing room."""

    def __init__(self, max_width: int = theme.CONTENT_MAX_WIDTH, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("CenteredStageScroll")
        self.setStyleSheet(f"QScrollArea#CenteredStageScroll {{ background-color: {theme.BG_WINDOW}; border: none; }}")
        self.viewport().setObjectName("CenteredStageViewport")
        self.viewport().setStyleSheet(f"QWidget#CenteredStageViewport {{ background-color: {theme.BG_WINDOW}; }}")

        outer = QWidget()
        outer.setObjectName("CenteredStageOuter")
        outer.setStyleSheet(f"QWidget#CenteredStageOuter {{ background-color: {theme.BG_WINDOW}; }}")
        self._outer_layout = QHBoxLayout(outer)
        self._outer_layout.setContentsMargins(32, 26, 32, 36)
        self._outer_layout.addStretch(1)

        self.column = QWidget()
        self.column.setMaximumWidth(max_width)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.column_layout = QVBoxLayout(self.column)
        self.column_layout.setContentsMargins(0, 0, 0, 0)
        self.column_layout.setSpacing(16)

        self._outer_layout.addWidget(self.column, 10)
        self._outer_layout.addStretch(1)
        self.setWidget(outer)

        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.setDuration(150)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide_anim.valueChanged.connect(self._on_slide_step)

    def _on_slide_step(self, top_margin: int | float) -> None:
        self._outer_layout.setContentsMargins(32, int(round(float(top_margin))), 32, 36)

    def play_entrance_transition(self, animate: bool = True) -> None:
        self.verticalScrollBar().setValue(0)
        self._slide_anim.stop()
        if not animate:
            self._outer_layout.setContentsMargins(32, 26, 32, 36)
            return
        self._outer_layout.setContentsMargins(32, 36, 32, 36)
        self._slide_anim.setStartValue(36)
        self._slide_anim.setEndValue(26)
        self._slide_anim.start()
