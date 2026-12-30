"""
Графический терминал КПК Зоны «Электроника-07» (ZPDA v1 / PySide6).

Сетевые события из потока ZPDAClient передаются в интерфейс через сигналы Qt.
Карта, портреты и шрифты загружаются из локального каталога assets.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import struct
import sys
import time
import zlib
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageEnhance, ImageOps
from PySide6 import QtCore, QtGui, QtWidgets

from pda_client import PacketLogEntry, ZPDAClient
from protocol import (
    CHANNEL_GLOBAL,
    CHANNEL_PRIVATE,
    FACTIONS,
    FLAG_BINARY,
    FLAG_EVENT,
    FLAG_HAS_TTL,
    FLAG_RESPONSE,
    FLAG_URGENT,
    HEADER_FORMAT,
    HEADER_SIZE,
    MARKER_KINDS,
    SECTORS,
    Frame,
    Opcode,
    Status,
    format_hex_dump,
    sector_for_coords,
)

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"

# ----------------------------------------------------------------------
# Палитра «Электроника-07» (индустриальный КПК Зоны)
# ----------------------------------------------------------------------
C_BACKDROP = "#0A0B09"
C_CASE = "#2b2c26"
C_CASE_HI = "#3b3c34"
C_CASE_LO = "#17180f"
C_CASE_PLATE = "#20211c"

C_SCR = "#11130e"
C_PANEL = "#191c15"
C_PANEL_2 = "#1f231a"
C_LINE = "#343829"
C_LINE_SOFT = "#252a1f"

C_TX = "#c9c5b0"
C_TX_2 = "#8b8b74"
C_TX_3 = "#5e604f"

C_ACC = "#d6a03f"
C_ACC_DIM = "#7d6029"
C_ACC_BG = "#2a2214"

C_OK = "#8fae5a"
C_RED = "#b8432f"
C_RED_BG = "#261411"
C_INFO = "#7f9ca3"

FACTION_FRAME_COLORS: dict[int, str] = {
    1: "#7d6029",  # Одиночки
    2: "#6f3329",  # Долг
    3: "#576d42",  # Свобода
    4: "#46666d",  # Экологи / Учёные
    5: "#4e5964",  # Наёмники
}

FACTION_DOT_COLORS: dict[int, str] = {
    1: "#c9c5b0",
    2: "#b8432f",
    3: "#8fae5a",
    4: "#7f9ca3",
    5: "#7a8c99",
}

ROLE_DIR_BADGE = QtCore.Qt.ItemDataRole.UserRole + 10
ROLE_ONLINE_DOT = QtCore.Qt.ItemDataRole.UserRole + 11

MAP_SECTOR_LABELS: list[tuple[int, int, str]] = [
    (530, 95, "ЧАЭС"),
    (285, 215, "ПРИПЯТЬ"),
    (115, 415, "ЯНТАРЬ"),
    (525, 505, "БАР «100 РЕНТГЕН»"),
    (285, 650, "АГРОПРОМ"),
    (575, 625, "СВАЛКА"),
    (515, 835, "КОРДОН"),
]


# ----------------------------------------------------------------------
# Хранилище подлинных ресурсов и векторных тактических глифов
# ----------------------------------------------------------------------
class AssetStore:
    """Подлинные текстуры, карта Зоны, индивидуальные портреты, нашивки и шрифты."""

    def __init__(self) -> None:
        self.ui_font = "PT Sans Narrow"
        self.mono_font = "PT Mono"
        for fn in (
            "PTSansNarrow-Regular.ttf",
            "PTSansNarrow-Bold.ttf",
            "PTMono-Regular.ttf",
        ):
            fpath = FONTS_DIR / fn
            if fpath.is_file():
                fid = QtGui.QFontDatabase.addApplicationFont(str(fpath))
                fams = QtGui.QFontDatabase.applicationFontFamilies(fid)
                if fams and "Mono" in fn:
                    self.mono_font = fams[0]
                elif fams:
                    self.ui_font = fams[0]

        self.metal_tile = self._build_matte_chassis_grain()
        self.zone_map = self._build_tactical_zone_map()
        self.pda_icon = self._load_pixmap("pda_icon.png")

        self.avatars_by_size: dict[str, dict[int, QtGui.QPixmap]] = {
            sz: {} for sz in ("lg", "md", "sm", "sq44", "sq36", "sq34")
        }
        self.patches_lg: dict[int, QtGui.QPixmap] = {}
        self.patches_md: dict[int, QtGui.QPixmap] = {}
        self.patches_sm: dict[int, QtGui.QPixmap] = {}
        self.patches_xs: dict[int, QtGui.QPixmap] = {}

        for fid, info in FACTIONS.items():
            pm_set = self._load_avatar_sizes(info["avatar"])
            for sz_key, pm in pm_set.items():
                self.avatars_by_size[sz_key][fid] = pm

            p_pm = self._load_pixmap(info.get("patch", "patch_loner.png"))
            self.patches_lg[fid] = p_pm.scaled(
                48, 48, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self.patches_md[fid] = p_pm.scaled(
                24, 24, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self.patches_sm[fid] = p_pm.scaled(
                20, 20, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self.patches_xs[fid] = p_pm.scaled(
                14, 14, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )

        self._named_avatars: list[tuple[tuple[str, ...], dict[str, QtGui.QPixmap]]] = []
        for keys, fname in (
            (("сидорович", "sidor"), "avatar_sidorovich.png"),
            (("бармен", "barkeep", "barman"), "avatar_barkeep.png"),
            (("сахаров", "sakharov", "saharov"), "avatar_sakharov.png"),
            (("шустр", "nimble"), "avatar_nimble.png"),
            (("стрелок", "мечен", "strelok"), "avatar_loner.png"),
            (("воронин", "voronin"), "avatar_duty.png"),
            (("волк", "wolf"), "avatar_wolf.png"),
            (("петрух", "petruha"), "avatar_petruha.png"),
            (("система", "system"), "avatar_loner_alt1.png"),
        ):
            if (ASSETS_DIR / fname).is_file():
                self._named_avatars.append((keys, self._load_avatar_sizes(fname)))

        self._faction_pools: dict[int, list[dict[str, QtGui.QPixmap]]] = {}
        pool_map = {
            1: (
                "avatar_wolf.png",
                "avatar_petruha.png",
                "avatar_loner_alt1.png",
                "avatar_loner_alt2.png",
                "avatar_loner.png",
            ),
            2: ("avatar_duty_alt.png", "avatar_duty.png"),
            3: ("avatar_freedom.png",),
            4: ("avatar_ecolog.png", "avatar_sakharov.png"),
            5: ("avatar_merc.png",),
        }
        for fid, fnames in pool_map.items():
            lst = [self._load_avatar_sizes(fn) for fn in fnames if (ASSETS_DIR / fn).is_file()]
            if lst:
                self._faction_pools[fid] = lst

        self.markers = {
            kind: self.make_vector_glyph(kind, 14)
            for kind in ("anomaly", "artifact", "stash", "sos", "mutant", "camp")
        }

    @staticmethod
    def _load_pixmap(name: str) -> QtGui.QPixmap:
        p = ASSETS_DIR / name
        return QtGui.QPixmap(str(p)) if p.is_file() else QtGui.QPixmap()

    @staticmethod
    def _pil_to_pixmap(img: Image.Image) -> QtGui.QPixmap:
        rgba = img.convert("RGBA")
        data = rgba.tobytes("raw", "RGBA")
        qimg = QtGui.QImage(
            data, rgba.width, rgba.height, rgba.width * 4, QtGui.QImage.Format.Format_RGBA8888
        ).copy()
        return QtGui.QPixmap.fromImage(qimg)

    def _build_matte_chassis_grain(self) -> QtGui.QPixmap:
        """Матовый мелкозернистый корпус #2b2c26 без глянцевых разводов."""
        sz = 192
        base_r, base_g, base_b = 43, 44, 38
        rng = random.Random(74192)
        buf = bytearray(sz * sz * 3)
        for i in range(0, len(buf), 3):
            delta = rng.randint(-6, 6)
            buf[i] = max(0, min(255, base_r + delta))
            buf[i + 1] = max(0, min(255, base_g + delta))
            buf[i + 2] = max(0, min(255, base_b + delta))
        grain = Image.frombytes("RGB", (sz, sz), bytes(buf))
        metal_p = ASSETS_DIR / "metal_chassis.jpg"
        if metal_p.is_file():
            raw = Image.open(metal_p).convert("RGB").resize((sz, sz), Image.Resampling.LANCZOS)
            raw = ImageEnhance.Color(raw).enhance(0.15)
            grain = Image.blend(grain, raw, 0.12)
        return self._pil_to_pixmap(grain)

    def _build_tactical_zone_map(self) -> QtGui.QPixmap:
        """Приглушённая оливково-тёмная спутниковая карта Зоны под сетку и метки."""
        p = ASSETS_DIR / "zone_map.png"
        if not p.is_file():
            return QtGui.QPixmap()
        img = Image.open(p).convert("RGB")
        img = ImageEnhance.Color(img).enhance(0.42)
        img = ImageEnhance.Brightness(img).enhance(0.58)
        img = ImageEnhance.Contrast(img).enhance(1.08)
        veil = Image.new("RGB", img.size, (17, 19, 14))  # #11130e
        blended = Image.blend(img, veil, 0.28)
        return self._pil_to_pixmap(blended)

    def _load_avatar_sizes(self, fname: str) -> dict[str, QtGui.QPixmap]:
        p = ASSETS_DIR / fname
        if not p.is_file():
            fb = QtGui.QPixmap(44, 44)
            fb.fill(QtGui.QColor(C_SCR))
            return {k: fb for k in ("lg", "md", "sm", "sq44", "sq36", "sq34")}

        raw = Image.open(p).convert("RGBA")
        bg = Image.new("RGBA", raw.size, (17, 19, 14, 255))
        comp = Image.alpha_composite(bg, raw).convert("RGB")

        def fit_box(w: int, h: int) -> QtGui.QPixmap:
            cropped = ImageOps.fit(
                comp, (w, h), method=Image.Resampling.LANCZOS, centering=(0.5, 0.24)
            )
            return self._pil_to_pixmap(cropped)

        return {
            "lg": fit_box(136, 136),
            "md": fit_box(44, 44),
            "sm": fit_box(36, 36),
            "sq44": fit_box(44, 44),
            "sq36": fit_box(36, 36),
            "sq34": fit_box(34, 34),
        }

    def get_avatar(self, callsign: str, faction: int, size: str = "sq36") -> QtGui.QPixmap:
        low = (callsign or "").lower()
        for keys, pixmap_set in self._named_avatars:
            if any(k in low for k in keys):
                return pixmap_set.get(size, pixmap_set["sq36"])
        pool = self._faction_pools.get(faction)
        if pool and low:
            idx = zlib.crc32(low.encode("utf-8")) % len(pool)
            return pool[idx].get(size, pool[idx]["sq36"])
        bucket = self.avatars_by_size.get(size, self.avatars_by_size["sq36"])
        return bucket.get(faction, bucket[1])

    @staticmethod
    def make_vector_glyph(kind: str, size: int = 12) -> QtGui.QPixmap:
        pm = QtGui.QPixmap(size, size)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        c = size / 2.0
        pad = 1.6
        if kind == "anomaly":
            col = QtGui.QColor(C_INFO)
            p.setPen(QtGui.QPen(col, 1.35))
            p.setBrush(QtGui.QColor(C_SCR))
            p.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(c, pad),
                        QtCore.QPointF(size - pad, size - pad),
                        QtCore.QPointF(pad, size - pad),
                    ]
                )
            )
        elif kind == "artifact":
            col = QtGui.QColor(C_ACC)
            p.setPen(QtGui.QPen(col, 1.35))
            p.setBrush(QtGui.QColor(C_SCR))
            p.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(c, pad),
                        QtCore.QPointF(size - pad, c),
                        QtCore.QPointF(c, size - pad),
                        QtCore.QPointF(pad, c),
                    ]
                )
            )
        elif kind == "stash":
            col = QtGui.QColor(C_OK)
            p.setPen(QtGui.QPen(col, 1.35))
            p.setBrush(QtGui.QColor(C_SCR))
            p.drawRect(QtCore.QRectF(pad + 0.4, pad + 0.4, size - 2 * pad - 0.8, size - 2 * pad - 0.8))
        else:  # sos / mutant
            col = QtGui.QColor(C_RED)
            p.setPen(QtGui.QPen(col, 1.35))
            p.setBrush(QtGui.QColor(C_RED_BG))
            p.drawEllipse(QtCore.QRectF(pad, pad, size - 2 * pad, size - 2 * pad))
            p.drawLine(QtCore.QPointF(c, pad + 1.8), QtCore.QPointF(c, size * 0.58))
            p.drawPoint(QtCore.QPointF(c, size - pad - 1.8))
        p.end()
        return pm

    @staticmethod
    def file_kind_for(filename: str) -> str:
        low = filename.lower()
        if low.endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp")):
            return "img"
        if low.endswith((".bin", ".dat", ".hex", ".rom")):
            return "bin"
        return "txt"

    def make_file_type_icon(self, filename: str, size: int = 14) -> QtGui.QPixmap:
        kind = self.file_kind_for(filename)
        pm = QtGui.QPixmap(size, size)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if kind == "img":
            p.setPen(QtGui.QPen(QtGui.QColor(C_INFO), 1.2))
            p.drawRect(QtCore.QRectF(1.5, 2.5, size - 3.0, size - 5.0))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(C_ACC))
            p.drawEllipse(QtCore.QPointF(4.8, 5.6), 1.2, 1.2)
            p.setPen(QtGui.QPen(QtGui.QColor(C_OK), 1.1))
            p.drawPolyline(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(2.5, size - 3.2),
                        QtCore.QPointF(5.5, size - 6.2),
                        QtCore.QPointF(7.6, size - 4.4),
                        QtCore.QPointF(9.8, size - 7.0),
                        QtCore.QPointF(size - 2.3, size - 3.2),
                    ]
                )
            )
        elif kind == "bin":
            p.setPen(QtGui.QPen(QtGui.QColor(C_ACC), 1.2))
            p.drawRect(QtCore.QRectF(2.0, 3.0, size - 4.0, size - 6.0))
            p.setPen(QtGui.QPen(QtGui.QColor(C_TX_2), 1.2))
            p.drawLine(QtCore.QPointF(4.2, 6.0), QtCore.QPointF(size - 4.2, 6.0))
            p.drawLine(QtCore.QPointF(4.2, 8.5), QtCore.QPointF(size - 6.2, 8.5))
        else:
            p.setPen(QtGui.QPen(QtGui.QColor(C_TX), 1.2))
            p.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(3.0, 1.5),
                        QtCore.QPointF(size - 5.0, 1.5),
                        QtCore.QPointF(size - 2.5, 4.0),
                        QtCore.QPointF(size - 2.5, size - 1.5),
                        QtCore.QPointF(3.0, size - 1.5),
                    ]
                )
            )
            p.setPen(QtGui.QPen(QtGui.QColor(C_TX_2), 1.1))
            p.drawLine(QtCore.QPointF(4.8, 6.5), QtCore.QPointF(size - 4.8, 6.5))
            p.drawLine(QtCore.QPointF(4.8, 9.0), QtCore.QPointF(size - 5.2, 9.0))
        p.end()
        return pm


class NetworkSignals(QtCore.QObject):
    """Потокобезопасный мост событий из _reader_loop в главный поток Qt."""

    event_received = QtCore.Signal(object)
    disconnected = QtCore.Signal(str)


# ----------------------------------------------------------------------
# Вспомогательные компоненты дизайна («Электроника-07»)
# ----------------------------------------------------------------------
class FlowLayout(QtWidgets.QLayout):
    """Обтекаемый layout для боксированных полей разбора кадра в F5."""

    def __init__(self, parent: QtWidgets.QWidget | None = None, margin: int = 0, hspacing: int = 4, vspacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list[QtWidgets.QLayoutItem] = []
        self._hspace = hspacing
        self._vspace = vspacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QtWidgets.QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> QtCore.Qt.Orientation:
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QtCore.QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QtCore.QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QtCore.QSize:
        return self.minimumSize()

    def minimumSize(self) -> QtCore.QSize:
        size = QtCore.QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QtCore.QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QtCore.QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._hspace
            if next_x - self._hspace > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._vspace
                next_x = x + hint.width() + self._hspace
                line_h = 0
            if not test_only:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class LeftAccentRowDelegate(QtWidgets.QStyledItemDelegate):
    """Делегат таблиц: приглушённое выделение --acc-bg + полоска 2px #d6a03f слева + пилюли RX/TX + онлайн-точка."""

    def paint(
        self,
        painter: QtGui.QPainter,
        option: QtWidgets.QStyleOptionViewItem,
        index: QtCore.QModelIndex,
    ) -> None:
        painter.save()
        rc = option.rect
        is_sel = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        is_hov = bool(option.state & QtWidgets.QStyle.StateFlag.State_MouseOver)

        if is_sel:
            painter.fillRect(rc, QtGui.QColor(C_ACC_BG))
        elif is_hov:
            painter.fillRect(rc, QtGui.QColor(C_PANEL_2))
        else:
            painter.fillRect(rc, QtGui.QColor(C_PANEL))

        # Нижний тонкий разделитель строки
        painter.setPen(QtGui.QColor(C_LINE_SOFT))
        painter.drawLine(rc.left(), rc.bottom(), rc.right(), rc.bottom())

        # Левая янтарная полоса строго у колонки 0 выбранной строки
        if is_sel and index.column() == 0:
            painter.fillRect(rc.left(), rc.top(), 2, rc.height() + 1, QtGui.QColor(C_ACC))

        badge = index.data(ROLE_DIR_BADGE)
        if badge in ("RX", "TX"):
            b_rc = QtCore.QRectF(rc.left() + 6, rc.top() + (rc.height() - 16) / 2, 26, 16)
            if badge == "RX":
                bg, br, fg = QtGui.QColor(143, 174, 90, 32), QtGui.QColor(143, 174, 90, 95), QtGui.QColor(C_OK)
            else:
                bg, br, fg = QtGui.QColor(C_ACC_BG), QtGui.QColor(C_ACC_DIM), QtGui.QColor(C_ACC)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtGui.QPen(br, 1))
            painter.setBrush(bg)
            painter.drawRoundedRect(b_rc, 2, 2)
            painter.setPen(fg)
            f = QtGui.QFont(option.font)
            f.setPixelSize(10)
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(b_rc, QtCore.Qt.AlignmentFlag.AlignCenter, badge)
            painter.restore()
            return

        opt = QtWidgets.QStyleOptionViewItem(option)
        opt.state &= ~(QtWidgets.QStyle.StateFlag.State_Selected | QtWidgets.QStyle.StateFlag.State_HasFocus)

        dot = index.data(ROLE_ONLINE_DOT)
        if dot is not None and index.column() == 0:
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(C_OK if dot else C_TX_3))
            cy = rc.top() + rc.height() / 2.0
            painter.drawEllipse(QtCore.QPointF(rc.left() + 12.0, cy), 3.0, 3.0)
            opt.rect = rc.adjusted(14, 0, 0, 0)

        painter.restore()
        super().paint(painter, opt, index)


class PdaToast(QtWidgets.QLabel):
    """Неблокирующий компактный статус-тост поверх нижней части LCD."""

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            f"background: {C_PANEL_2}; border: 1px solid {C_ACC_DIM}; border-radius: 2px; "
            f"color: {C_ACC}; font-family: '{assets.mono_font}'; font-size: 10px; padding: 4px 12px;"
        )
        self.hide()
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, duration_ms: int = 2200) -> None:
        self.setText(text)
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self._timer.start(duration_ms)

    def _reposition(self) -> None:
        p = self.parentWidget()
        if p is not None:
            x = max(8, (p.width() - self.width()) // 2)
            y = max(8, p.height() - self.height() - 42)
            self.move(x, y)


class LcdOverlayWidget(QtWidgets.QWidget):
    """Едва заметный LCD-растр (<=3%) и тень заглублённой рамки без мыла и свечения."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        r = self.rect()
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 4), 1))
        for y in range(2, r.height(), 3):
            p.drawLine(2, y, r.width() - 3, y)
        p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 80), 1))
        p.drawRect(r.adjusted(1, 1, -2, -2))


class LcdScreenFrame(QtWidgets.QFrame):
    """Утопленный матовый ЖК-дисплей #11130e с 2px рамкой и оверлеем."""

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("LcdScreen")
        self.overlay = LcdOverlayWidget(self)
        self.toast = PdaToast(assets, self)

    def resizeEvent(self, e: QtGui.QResizeEvent) -> None:
        super().resizeEvent(e)
        self.overlay.setGeometry(self.rect())
        self.overlay.raise_()
        if self.toast.isVisible():
            self.toast._reposition()
            self.toast.raise_()

    def paintEvent(self, e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        r = self.rect()
        p.fillRect(r, QtGui.QColor(C_SCR))
        p.setPen(QtGui.QPen(QtGui.QColor("#0a0b08"), 2))
        p.drawRect(r.adjusted(0, 0, -1, -1))
        p.setPen(QtGui.QPen(QtGui.QColor("#282a22"), 1))
        p.drawRect(r.adjusted(2, 2, -3, -3))
        super().paintEvent(e)


class FileDropZone(QtWidgets.QFrame):
    """Зона перетаскивания файла (drag & drop + клик для выбора)."""

    file_dropped = QtCore.Signal(str)
    clicked = QtCore.Signal()

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setObjectName("FileDropZone")
        self.setFixedHeight(32)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        self._lbl = QtWidgets.QLabel("Перетащите файл сюда или нажмите «ЗАГРУЗИТЬ НОСИТЕЛЬ»")
        self._lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._lbl.setStyleSheet(
            f"color: {C_TX_3}; font-family: '{assets.mono_font}'; font-size: 10px; border: none;"
        )
        lay.addWidget(self._lbl)

    def dragEnterEvent(self, e: QtGui.QDragEnterEvent) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.setProperty("dragOver", True)
            self.style().unpolish(self)
            self.style().polish(self)

    def dragLeaveEvent(self, _e: QtGui.QDragLeaveEvent) -> None:
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, e: QtGui.QDropEvent) -> None:
        self.dragLeaveEvent(None)  # type: ignore[arg-type]
        for url in e.mimeData().urls():
            lp = url.toLocalFile()
            if lp and Path(lp).is_file():
                self.file_dropped.emit(lp)
                break

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()


class FooterTabButton(QtWidgets.QFrame):
    """Плоская вкладка нижней панели с горячей клавишей F1..F5 и счётчиком непрочитанного."""

    tab_clicked = QtCore.Signal(int)

    def __init__(
        self,
        tab_idx: int,
        fkey: str,
        title: str,
        assets: AssetStore,
        compact: bool = False,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tab_idx = tab_idx
        self._active = False
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(32)
        self.setObjectName("FooterTab")

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(7 if compact else 10, 0, 7 if compact else 10, 0)
        lay.setSpacing(5)

        self._key_lbl = QtWidgets.QLabel(fkey)
        self._key_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._key_lbl.setFont(QtGui.QFont(assets.mono_font, 8 if compact else 9))
        lay.addWidget(self._key_lbl)

        self._title_lbl = QtWidgets.QLabel(title)
        tf = QtGui.QFont(assets.ui_font)
        tf.setPixelSize(11 if compact else 12)
        tf.setBold(True)
        self._title_lbl.setFont(tf)
        lay.addWidget(self._title_lbl)

        self._badge_lbl = QtWidgets.QLabel("0")
        bf = QtGui.QFont(assets.mono_font)
        bf.setPixelSize(9)
        bf.setBold(True)
        self._badge_lbl.setFont(bf)
        self._badge_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._badge_lbl.setStyleSheet(
            f"background: {C_ACC}; color: {C_SCR}; border-radius: 2px; padding: 0 4px;"
        )
        self._badge_lbl.hide()
        lay.addWidget(self._badge_lbl)

        self.set_active(False)

    def set_badge(self, count: int) -> None:
        if count > 0:
            self._badge_lbl.setText(str(count))
            self._badge_lbl.show()
        else:
            self._badge_lbl.hide()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self.setStyleSheet(
                f"QFrame#FooterTab {{ background: {C_ACC_BG}; border: none; "
                f"border-right: 1px solid {C_LINE_SOFT}; border-top: 2px solid {C_ACC}; }}"
            )
            self._key_lbl.setStyleSheet(
                f"background: {C_SCR}; border: 1px solid {C_ACC_DIM}; border-radius: 2px; "
                f"color: {C_ACC}; padding: 1px 4px;"
            )
            self._title_lbl.setStyleSheet(f"color: {C_TX}; background: transparent; border: none;")
        else:
            self.setStyleSheet(
                f"QFrame#FooterTab {{ background: {C_PANEL}; border: none; "
                f"border-right: 1px solid {C_LINE_SOFT}; border-top: 2px solid transparent; }}"
                f"QFrame#FooterTab:hover {{ background: {C_PANEL_2}; }}"
            )
            self._key_lbl.setStyleSheet(
                f"background: {C_SCR}; border: 1px solid {C_LINE_SOFT}; border-radius: 2px; "
                f"color: {C_TX_3}; padding: 1px 4px;"
            )
            self._title_lbl.setStyleSheet(f"color: {C_TX_2}; background: transparent; border: none;")

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.tab_clicked.emit(self.tab_idx)


class MarkerRowWidget(QtWidgets.QFrame):
    """Строка тактической метки с векторным значком, сектором и живым TTL-баром."""

    clicked = QtCore.Signal(int)

    def __init__(
        self,
        marker: dict,
        max_ttl: int,
        assets: AssetStore,
        selected: bool,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.marker_id = int(marker["marker_id"])
        self._is_sos = marker.get("kind") == "sos"
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setObjectName("MarkerRow")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(7, 5, 7, 5)
        lay.setSpacing(3)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(5)
        ico = QtWidgets.QLabel()
        ico.setFixedSize(12, 12)
        ico.setPixmap(assets.make_vector_glyph(marker.get("kind", "anomaly"), 12))
        ico.setStyleSheet("border: none; background: transparent;")
        top.addWidget(ico)

        raw_title = str(marker.get("title", "Метка"))
        prefix = f"#{self.marker_id} "
        if self._is_sos and not raw_title.upper().startswith("SOS"):
            prefix = f"#{self.marker_id} SOS: "
        full_title = prefix + raw_title
        if len(full_title) > 26:
            full_title = full_title[:25] + "…"
        self._name_lbl = QtWidgets.QLabel(full_title)
        self._name_lbl.setStyleSheet(
            f"color: {'#e5a398' if self._is_sos else C_TX}; font-weight: bold; font-size: 12px; border: none; background: transparent;"
        )
        top.addWidget(self._name_lbl, stretch=1)

        ttl = max(0, int(marker.get("ttl", 0)))
        self._ttl_lbl = QtWidgets.QLabel(f"{ttl}с" if ttl else "бесср.")
        self._ttl_lbl.setStyleSheet(
            f"color: {C_TX_2}; font-family: '{assets.mono_font}'; font-size: 10px; border: none; background: transparent;"
        )
        top.addWidget(self._ttl_lbl)
        lay.addLayout(top)

        bot = QtWidgets.QHBoxLayout()
        bot.setSpacing(8)
        sec_lbl = QtWidgets.QLabel(str(marker.get("sector_name", "Зона")))
        sec_lbl.setStyleSheet(f"color: {C_TX_3}; font-size: 10px; border: none; background: transparent;")
        bot.addWidget(sec_lbl)
        bot.addStretch(1)

        self._track = QtWidgets.QFrame()
        self._track.setFixedSize(76, 3)
        self._track.setStyleSheet(f"background: {C_LINE_SOFT}; border: none;")
        self._fill = QtWidgets.QFrame(self._track)
        self._fill.setFixedHeight(3)
        self._fill.setStyleSheet(
            f"background: {C_RED if self._is_sos else C_ACC_DIM}; border: none;"
        )
        bot.addWidget(self._track)
        lay.addLayout(bot)

        self._max_ttl = max(1, max_ttl)
        self.update_ttl(ttl)
        self.set_selected(selected)

    def update_ttl(self, ttl: int) -> None:
        self._ttl_lbl.setText(f"{ttl}с" if ttl > 0 else "бесср.")
        pct = 1.0 if ttl <= 0 else max(0.08, min(1.0, ttl / float(self._max_ttl)))
        self._fill.setGeometry(0, 0, max(6, int(76 * pct)), 3)

    def set_selected(self, selected: bool) -> None:
        if selected:
            self.setStyleSheet(
                f"QFrame#MarkerRow {{ background: {C_ACC_BG}; border: 1px solid {C_LINE_SOFT}; "
                f"border-left: 2px solid {C_ACC}; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#MarkerRow {{ background: {C_PANEL}; border: 1px solid {C_LINE_SOFT}; "
                f"border-left: 2px solid transparent; }}"
                f"QFrame#MarkerRow:hover {{ background: {C_PANEL_2}; }}"
            )

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit(self.marker_id)


# ----------------------------------------------------------------------
# Аппаратные элементы корпуса «Электроника-07»
# ----------------------------------------------------------------------
class HardwareLedStrip(QtWidgets.QWidget):
    """Левая рейка индикаторов PWR / NET / TX / SOS и 7 прорезей динамика."""

    def __init__(self, assets: AssetStore, compact: bool = False, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.assets = assets
        self.setFixedWidth(44 if compact else 50)
        self.net_online = False
        self.tx_active = False
        self.sos_count = 0
        self.sos_phase = 0

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        leds = [
            ("PWR", QtGui.QColor(C_OK), True),
            ("NET", QtGui.QColor(C_OK) if self.net_online else QtGui.QColor(C_RED), True),
            ("TX", QtGui.QColor(C_ACC), self.tx_active),
            ("SOS", QtGui.QColor(C_RED), self.sos_count > 0 and (self.sos_phase % 2 == 0)),
        ]

        y = 30
        for label, col, lit in leds:
            cx = w // 2
            p.setPen(QtGui.QPen(QtGui.QColor("#3c3d35"), 1))
            p.setBrush(QtGui.QColor("#141511"))
            p.drawEllipse(cx - 5, y - 5, 10, 10)

            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(col if lit else QtGui.QColor("#23251f"))
            p.drawEllipse(cx - 3.5, y - 3.5, 7, 7)

            p.setPen(QtGui.QColor("#808072"))
            p.setFont(QtGui.QFont(self.assets.mono_font, 7, QtGui.QFont.Weight.Bold))
            p.drawText(QtCore.QRect(0, y + 6, w, 12), QtCore.Qt.AlignmentFlag.AlignCenter, label)
            y += 38

        # 7 горизонтальных прорезей динамика внизу левой планки
        slot_w = 24
        sx = (w - slot_w) // 2
        start_y = max(y + 18, h - 62)
        for i in range(7):
            sy = start_y + i * 6
            if sy + 4 > h - 10:
                break
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor("#131410"))
            p.drawRect(sx, sy, slot_w, 2)
            p.setBrush(QtGui.QColor("#3c3e36"))
            p.drawRect(sx, sy + 2, slot_w, 1)


class HardwareDpad(QtWidgets.QWidget):
    """Компактная квадратная тактильная крестовина 44x44 на правом торце корпуса."""

    pan_requested = QtCore.Signal(int, int)
    center_requested = QtCore.Signal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(46, 46)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._hover_zone = ""

    def _zone_at(self, pos: QtCore.QPoint) -> str:
        c = 15
        col = min(2, max(0, pos.x() // c))
        row = min(2, max(0, pos.y() // c))
        mapping = {
            (1, 0): "up",
            (1, 2): "down",
            (0, 1): "left",
            (2, 1): "right",
            (1, 1): "center",
        }
        return mapping.get((col, row), "")

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        z = self._zone_at(e.position().toPoint())
        if z != self._hover_zone:
            self._hover_zone = z
            self.update()

    def leaveEvent(self, _e: QtCore.QEvent) -> None:
        self._hover_zone = ""
        self.update()

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        z = self._zone_at(e.position().toPoint())
        if z == "up":
            self.pan_requested.emit(0, 85)
        elif z == "down":
            self.pan_requested.emit(0, -85)
        elif z == "left":
            self.pan_requested.emit(85, 0)
        elif z == "right":
            self.pan_requested.emit(-85, 0)
        elif z == "center":
            self.center_requested.emit()

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtGui.QPen(QtGui.QColor("#141510"), 1))
        p.setBrush(QtGui.QColor("#1f201b"))
        p.drawRoundedRect(1, 1, 44, 44, 2, 2)

        cells = {
            "up": QtCore.QRect(16, 3, 14, 13),
            "left": QtCore.QRect(3, 16, 13, 14),
            "center": QtCore.QRect(16, 16, 14, 14),
            "right": QtCore.QRect(30, 16, 13, 14),
            "down": QtCore.QRect(16, 30, 14, 13),
        }
        for key, rc in cells.items():
            hi = self._hover_zone == key
            p.setPen(QtGui.QPen(QtGui.QColor(C_ACC_DIM if hi else "#141510"), 1))
            p.setBrush(QtGui.QColor("#2c2e27" if hi else "#23251f"))
            p.drawRect(rc)

        p.setPen(QtGui.QPen(QtGui.QColor("#92907e"), 1.3))
        p.drawPolyline([QtCore.QPoint(20, 11), QtCore.QPoint(23, 7), QtCore.QPoint(26, 11)])
        p.drawPolyline([QtCore.QPoint(20, 35), QtCore.QPoint(23, 39), QtCore.QPoint(26, 35)])
        p.drawPolyline([QtCore.QPoint(11, 20), QtCore.QPoint(7, 23), QtCore.QPoint(11, 26)])
        p.drawPolyline([QtCore.QPoint(35, 20), QtCore.QPoint(39, 23), QtCore.QPoint(35, 26)])
        p.setBrush(QtGui.QColor("#7e7e6f"))
        p.drawEllipse(21, 21, 4, 4)


class SignalBatteryIconWidget(QtWidgets.QWidget):
    """Только векторные шкалы сигнала (5 делений) и заряда батареи (4 секции)."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.online = False
        self.setFixedSize(48, 18)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        bars = 5 if self.online else 1
        for i in range(5):
            bh = 4 + i * 2
            col = QtGui.QColor(C_OK if self.online else C_RED) if i < bars else QtGui.QColor(C_LINE)
            p.fillRect(QtCore.QRectF(1 + i * 4, 15 - bh, 2.5, bh), col)

        bx = 24
        p.setPen(QtGui.QPen(QtGui.QColor(C_TX_2), 1))
        p.setBrush(QtGui.QColor(C_SCR))
        p.drawRect(bx, 4, 19, 10)
        p.fillRect(bx + 19, 7, 2, 4, QtGui.QColor(C_TX_2))
        for idx in range(4):
            col = QtGui.QColor(C_OK if idx < 3 else C_LINE)
            p.fillRect(bx + 2 + idx * 4, 6, 3, 6, col)


# ----------------------------------------------------------------------
# Тактическая карта Зоны (F1)
# ----------------------------------------------------------------------
class ZoneMapWidget(QtWidgets.QWidget):
    """Интерактивная тактическая карта Зоны на приглушённой подложке спутника."""

    map_clicked = QtCore.Signal(int, int)
    marker_selected = QtCore.Signal(int)

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.assets = assets
        self.setMinimumSize(340, 280)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        self.zoom = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.self_callsign = "Стрелок"
        self.self_x = 465
        self.self_y = 540
        self.stalkers: dict[str, dict] = {}
        self.markers: dict[int, dict] = {}
        self.selected_marker_id: int | None = None
        self.focus_point: tuple[int, int] | None = None
        self.pulse_step = 0

        self._panning = False
        self._pan_start = QtCore.QPointF()
        self._hover_coords: tuple[int, int] | None = None

    def _map_aspect(self) -> float:
        pm = self.assets.zone_map
        if pm.isNull() or pm.width() == 0:
            return 2.0
        return pm.height() / pm.width()

    def _draw_dims(self) -> tuple[float, float]:
        w = max(200.0, float(self.width())) * self.zoom
        h = w * self._map_aspect()
        return w, h

    def _clamp_offset(self) -> None:
        dw, dh = self._draw_dims()
        min_x = min(0.0, self.width() - dw)
        min_y = min(0.0, self.height() - dh)
        self.offset_x = max(min_x, min(0.0, self.offset_x))
        self.offset_y = max(min_y, min(0.0, self.offset_y))

    def center_on(self, x: int, y: int) -> None:
        dw, dh = self._draw_dims()
        px = (x / 1000.0) * dw
        py = (y / 1000.0) * dh
        self.offset_x = self.width() / 2.0 - px
        self.offset_y = self.height() / 2.0 - py
        self._clamp_offset()
        self.update()

    def pan_by(self, dx: int, dy: int) -> None:
        self.offset_x += dx
        self.offset_y += dy
        self._clamp_offset()
        self.update()

    def adjust_zoom(self, factor: float) -> None:
        old_dw, old_dh = self._draw_dims()
        cx_w = (self.width() / 2.0 - self.offset_x) / max(1.0, old_dw)
        cy_w = (self.height() / 2.0 - self.offset_y) / max(1.0, old_dh)
        self.zoom = max(0.85, min(2.4, self.zoom * factor))
        new_dw, new_dh = self._draw_dims()
        self.offset_x = self.width() / 2.0 - cx_w * new_dw
        self.offset_y = self.height() / 2.0 - cy_w * new_dh
        self._clamp_offset()
        self.update()

    def resizeEvent(self, _e: QtGui.QResizeEvent) -> None:
        self._clamp_offset()

    def _to_world(self, pos: QtCore.QPointF) -> tuple[int, int]:
        dw, dh = self._draw_dims()
        wx = int(round((pos.x() - self.offset_x) * 1000.0 / max(1.0, dw)))
        wy = int(round((pos.y() - self.offset_y) * 1000.0 / max(1.0, dh)))
        return max(0, min(1000, wx)), max(0, min(1000, wy))

    def wheelEvent(self, e: QtGui.QWheelEvent) -> None:
        delta = e.angleDelta().y()
        if delta != 0:
            self.adjust_zoom(1.12 if delta > 0 else 1 / 1.12)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.RightButton:
            self._panning = True
            self._pan_start = e.position()
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
            return
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            dw, dh = self._draw_dims()
            pt = e.position()
            for mid, m in self.markers.items():
                mx = self.offset_x + (m["x"] / 1000.0) * dw
                my = self.offset_y + (m["y"] / 1000.0) * dh
                if (pt.x() - mx) ** 2 + (pt.y() - my) ** 2 <= 18 ** 2:
                    self.selected_marker_id = mid
                    self.focus_point = (int(m["x"]), int(m["y"]))
                    self.marker_selected.emit(mid)
                    self.update()
                    return
            wx, wy = self._to_world(pt)
            self.focus_point = None
            self.map_clicked.emit(wx, wy)

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._panning:
            d = e.position() - self._pan_start
            self._pan_start = e.position()
            self.offset_x += d.x()
            self.offset_y += d.y()
            self._clamp_offset()
            self.update()
            return
        self._hover_coords = self._to_world(e.position())
        self.update()

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.RightButton and self._panning:
            self._panning = False
            self.setCursor(QtCore.Qt.CursorShape.CrossCursor)

    @staticmethod
    def _draw_pill_label(
        p: QtGui.QPainter, cx: float, cy: float, text: str, col: QtGui.QColor, font: QtGui.QFont
    ) -> None:
        p.setFont(font)
        fm = QtGui.QFontMetrics(font)
        tw = fm.horizontalAdvance(text) + 8
        th = fm.height() + 2
        rc = QtCore.QRectF(cx - tw / 2.0, cy, tw, th)
        p.fillRect(rc, QtGui.QColor(17, 19, 14, 210))
        p.setPen(col)
        p.drawText(rc, QtCore.Qt.AlignmentFlag.AlignCenter, text)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QtGui.QColor(C_SCR))

        dw, dh = self._draw_dims()
        if not self.assets.zone_map.isNull():
            target = QtCore.QRectF(self.offset_x, self.offset_y, dw, dh)
            p.drawPixmap(target, self.assets.zone_map, QtCore.QRectF(self.assets.zone_map.rect()))

        # Чёткая координатная сетка А–К / 1–9
        grid_pen = QtGui.QPen(QtGui.QColor(46, 52, 38, 120), 1)
        p.setPen(grid_pen)
        p.setFont(QtGui.QFont(self.assets.mono_font, 8))
        cols = "АБВГДЕЖЗИК"
        for i in range(1, 10):
            gx = self.offset_x + dw * (i / 10.0)
            p.drawLine(QtCore.QPointF(gx, 0), QtCore.QPointF(gx, h - 24))
        for i, ch in enumerate(cols):
            lx = self.offset_x + dw * ((i + 0.5) / 10.0)
            if 12 < lx < w - 12:
                p.setPen(QtGui.QColor(C_TX_3))
                p.drawText(int(lx - 4), 14, ch)
        p.setPen(grid_pen)
        for j in range(1, 10):
            gy = self.offset_y + dh * (j / 10.0)
            p.drawLine(QtCore.QPointF(0, gy), QtCore.QPointF(w, gy))
            if 22 < gy < h - 30:
                p.setPen(QtGui.QColor(C_TX_3))
                p.drawText(6, int(gy - 3), str(j))
                p.setPen(grid_pen)

        # Названия секторов
        sec_f = QtGui.QFont(self.assets.ui_font, 9, QtGui.QFont.Weight.Bold)
        p.setFont(sec_f)
        for sx, sy, sname in MAP_SECTOR_LABELS:
            px = self.offset_x + (sx / 1000.0) * dw
            py = self.offset_y + (sy / 1000.0) * dh
            if -60 < px < w + 60 and -20 < py < h:
                rc = QtCore.QRectF(px - 80, py - 10, 160, 20)
                p.setPen(QtGui.QColor(11, 13, 10, 225))
                p.drawText(rc.translated(1, 1), QtCore.Qt.AlignmentFlag.AlignCenter, sname)
                p.setPen(QtGui.QColor("#a8a590"))
                p.drawText(rc, QtCore.Qt.AlignmentFlag.AlignCenter, sname)

        # Кольцо фокусировки контакта или выбранной метки
        if self.focus_point is not None:
            fx = self.offset_x + (self.focus_point[0] / 1000.0) * dw
            fy = self.offset_y + (self.focus_point[1] / 1000.0) * dh
            fpen = QtGui.QPen(QtGui.QColor(C_ACC), 1.4, QtCore.Qt.PenStyle.DashLine)
            p.setPen(fpen)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawEllipse(QtCore.QPointF(fx, fy), 14.0, 14.0)

        # Векторные тактические метки
        lbl_f = QtGui.QFont(self.assets.mono_font, 8)
        for mid, m in sorted(self.markers.items()):
            mx = self.offset_x + (m["x"] / 1000.0) * dw
            my = self.offset_y + (m["y"] / 1000.0) * dh
            mkind = m.get("kind", "anomaly")

            if mkind == "sos":
                r_pulse = 11.0 + self.pulse_step * 1.4
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.setPen(QtGui.QPen(QtGui.QColor(184, 67, 47, 195), 1.5))
                p.drawEllipse(QtCore.QPointF(mx, my), r_pulse, r_pulse)

            if mid == self.selected_marker_id:
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.setPen(QtGui.QPen(QtGui.QColor(C_ACC), 1.3))
                p.drawRect(QtCore.QRectF(mx - 11, my - 11, 22, 22))

            glyph = self.assets.make_vector_glyph(mkind, 14)
            p.drawPixmap(int(mx - 7), int(my - 7), glyph)

            txt = f"SOS #{mid}: {m['author']}" if mkind == "sos" else m.get("title", "Метка")
            tcol = QtGui.QColor("#e59d91" if mkind == "sos" else C_ACC)
            ty = my - 26 if mkind == "sos" else my + 10
            self._draw_pill_label(p, mx, ty, txt, tcol, lbl_f)

        # Сталкеры в сети
        st_f = QtGui.QFont(self.assets.ui_font, 9, QtGui.QFont.Weight.Bold)
        for st in self.stalkers.values():
            sx = self.offset_x + (st["x"] / 1000.0) * dw
            sy = self.offset_y + (st["y"] / 1000.0) * dh
            fcol = QtGui.QColor(FACTION_DOT_COLORS.get(st.get("faction", 1), C_TX))
            if st["callsign"] == self.self_callsign:
                p.setPen(QtGui.QPen(QtGui.QColor(C_TX), 1.3))
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.drawEllipse(QtCore.QPointF(sx, sy), 9.0, 9.0)
            p.setPen(QtGui.QPen(QtGui.QColor(C_SCR), 1.5))
            p.setBrush(fcol)
            p.drawEllipse(QtCore.QPointF(sx, sy), 4.5, 4.5)
            self._draw_pill_label(p, sx, sy - 23, st["callsign"], fcol, st_f)

        # Верхняя правая масштабная линейка 500 м
        sb_rc = QtCore.QRect(w - 86, 8, 76, 20)
        p.fillRect(sb_rc, QtGui.QColor(17, 19, 14, 224))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(C_LINE), 1))
        p.drawRect(sb_rc)
        p.setPen(QtGui.QColor(C_TX_2))
        p.setFont(QtGui.QFont(self.assets.mono_font, 8))
        p.drawLine(w - 80, 22, w - 50, 22)
        p.drawLine(w - 80, 19, w - 80, 22)
        p.drawLine(w - 50, 19, w - 50, 22)
        p.drawText(w - 45, 22, "500 м")

        # Нижняя телеметрическая полоса
        bar_rc = QtCore.QRect(0, h - 24, w, 24)
        p.fillRect(bar_rc, QtGui.QColor(17, 19, 14, 235))
        p.setPen(QtGui.QColor(C_LINE))
        p.drawLine(0, h - 24, w, h - 24)
        sec_id = sector_for_coords(self.self_x, self.self_y)
        sec_name = SECTORS.get(sec_id, "Зона").upper()
        cur_s = (
            f"  КУРСОР: X={self._hover_coords[0]} Y={self._hover_coords[1]}"
            if self._hover_coords
            else ""
        )
        hud_l = f"СЕКТОР: {sec_name}   КПК: X={self.self_x} Y={self.self_y}{cur_s}   ЗУМ {self.zoom:.2f}×"
        hud_r = "СЕТКА ZPDA // КООРДИНАТЫ В РЕАЛЬНОМ ВРЕМЕНИ"
        hud_font = QtGui.QFont(self.assets.mono_font, 8)
        fm_hud = QtGui.QFontMetrics(hud_font)
        p.setPen(QtGui.QColor(C_TX_2))
        p.setFont(hud_font)
        p.drawText(bar_rc.adjusted(10, 0, -10, 0), QtCore.Qt.AlignmentFlag.AlignVCenter, hud_l)
        if fm_hud.horizontalAdvance(hud_l) + fm_hud.horizontalAdvance(hud_r) + 36 <= w:
            p.setPen(QtGui.QColor(C_TX_3))
            p.drawText(
                bar_rc.adjusted(10, 0, -10, 0),
                QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignRight,
                hud_r,
            )


class AddMarkerDialog(QtWidgets.QDialog):
    """Плоский диалог установки тактической метки на карту Зоны."""

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Постановка метки КПК")
        self.setModal(True)
        self.setFixedWidth(360)
        self.setStyleSheet(
            f"QDialog {{ background: {C_PANEL}; border: 1px solid {C_LINE}; color: {C_TX}; }}"
            f"QLabel {{ color: {C_TX}; font-family: '{assets.ui_font}'; font-size: 13px; }}"
            f"QRadioButton {{ color: {C_TX}; font-family: '{assets.ui_font}'; font-size: 13px; spacing: 6px; }}"
            f"QRadioButton::indicator {{ width: 12px; height: 12px; border: 1px solid {C_LINE}; background: {C_SCR}; }}"
            f"QRadioButton::indicator:checked {{ background: {C_ACC}; border-color: {C_ACC}; }}"
        )

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        hdr = QtWidgets.QLabel("ТИП ТАКТИЧЕСКОЙ МЕТКИ")
        hdr.setStyleSheet(f"color: {C_TX_2}; font-size: 11px; font-weight: bold;")
        lay.addWidget(hdr)

        self.kind_group = QtWidgets.QButtonGroup(self)
        grid = QtWidgets.QGridLayout()
        for label, val, r, c in (
            ("Аномалия", "anomaly", 0, 0),
            ("Артефакт", "artifact", 0, 1),
            ("Тайник", "stash", 1, 0),
            ("Опасность / Мутанты", "mutant", 1, 1),
        ):
            rb = QtWidgets.QRadioButton(label)
            rb.setProperty("kind_val", val)
            if val == "anomaly":
                rb.setChecked(True)
            self.kind_group.addButton(rb)
            grid.addWidget(rb, r, c)
        lay.addLayout(grid)

        lay.addWidget(QtWidgets.QLabel("Описание метки:"))
        self.title_edit = QtWidgets.QLineEdit("Аномалия «Жарка»")
        lay.addWidget(self.title_edit)

        btns = QtWidgets.QHBoxLayout()
        ok_btn = QtWidgets.QPushButton("УСТАНОВИТЬ МЕТКУ")
        ok_btn.setObjectName("BtnAcc")
        ok_btn.clicked.connect(self.accept)
        cancel_btn = QtWidgets.QPushButton("ОТМЕНА")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(ok_btn)
        btns.addWidget(cancel_btn)
        lay.addLayout(btns)

    def result_values(self) -> tuple[str, str]:
        checked = self.kind_group.checkedButton()
        kind = str(checked.property("kind_val")) if checked else "anomaly"
        return kind, self.title_edit.text().strip()


# ----------------------------------------------------------------------
# Побайтовый разбор 28-байтового заголовка ZPDA v1 (F5)
# ----------------------------------------------------------------------
class HexDissectorWidget(QtWidgets.QFrame):
    """Инженерный декодер выбранного кадра ZPDA v1 с чипами полей и легендой."""

    def __init__(self, assets: AssetStore, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.assets = assets
        self.setObjectName("PanelBox")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        hdr = QtWidgets.QFrame()
        hdr.setObjectName("PanelHeaderBar")
        hdr.setFixedHeight(26)
        hl = QtWidgets.QHBoxLayout(hdr)
        hl.setContentsMargins(10, 0, 10, 0)
        self._hdr_left = QtWidgets.QLabel("ДЕКОДЕР КАДРА ZPDA V1 // BIG-ENDIAN (!2sBBBBHHHHIIII)")
        self._hdr_left.setObjectName("PanelTitle")
        self._hdr_left.setFont(QtGui.QFont(assets.mono_font, 8))
        hl.addWidget(self._hdr_left)
        hl.addStretch(1)
        self._hdr_right = QtWidgets.QLabel("—")
        self._hdr_right.setObjectName("PanelSub")
        hl.addWidget(self._hdr_right)
        lay.addWidget(hdr)

        body = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(body)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(6)

        self._chips_wrap = QtWidgets.QWidget()
        self._chips_flow = FlowLayout(self._chips_wrap, margin=0, hspacing=4, vspacing=4)
        bl.addWidget(self._chips_wrap)

        legend = QtWidgets.QLabel(
            f"<span style='color:{C_ACC}'>■</span> Magic / Meta &nbsp;&nbsp;"
            f"<span style='color:{C_OK}'>■</span> Ver/Flg / Sect &nbsp;&nbsp;"
            f"<span style='color:{C_INFO}'>■</span> Op/St / ReqID &nbsp;&nbsp;"
            f"<span style='color:{C_TX}'>■</span> Координаты / Данные &nbsp;&nbsp;"
            f"<span style='color:{C_RED}'>■</span> CRC32"
        )
        legend.setTextFormat(QtCore.Qt.TextFormat.RichText)
        legend.setStyleSheet(f"color: {C_TX_2}; font-family: '{assets.mono_font}'; font-size: 9.5px;")
        bl.addWidget(legend)

        div = QtWidgets.QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet(f"background: {C_LINE_SOFT}; border: none;")
        bl.addWidget(div)

        self._human_lbl = QtWidgets.QLabel("Выберите кадр в таблице выше для разбора заголовка ZPDA v1.")
        self._human_lbl.setWordWrap(True)
        self._human_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self._human_lbl.setStyleSheet(
            f"color: {C_TX}; font-family: '{assets.mono_font}'; font-size: 10.5px;"
        )
        bl.addWidget(self._human_lbl)

        lay.addWidget(body)

    def show_entry(self, ent: PacketLogEntry) -> None:
        raw = ent.raw
        hdr = raw[:HEADER_SIZE]
        magic, ver, flags, op, st, ch, cx, cy, mlen, sect, req_id, plen, ttl = struct.unpack(
            HEADER_FORMAT, hdr
        )
        f_names = [
            name
            for bit, name in (
                (FLAG_RESPONSE, "RESPONSE"),
                (FLAG_EVENT, "EVENT"),
                (FLAG_BINARY, "BINARY"),
                (FLAG_HAS_TTL, "HAS_TTL"),
                (FLAG_URGENT, "URGENT"),
            )
            if flags & bit
        ]

        self._hdr_left.setText(
            f"[{ent.direction} {ent.timestamp}] КАДР {len(raw)} БАЙТ // BIG-ENDIAN (!2sBBBBHHHHIIII)"
        )
        self._hdr_right.setText(f"REQ #{req_id} · {ent.frame.opcode_name()}")

        while self._chips_flow.count():
            it = self._chips_flow.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

        body_end = min(len(raw) - 4, HEADER_SIZE + min(12, len(raw) - HEADER_SIZE - 4))
        segs = [
            ("Magic", raw[0:2], C_ACC),
            ("Ver/Flg", raw[2:4], C_OK),
            ("Op/St", raw[4:6], C_INFO),
            ("Chan", raw[6:8], C_TX),
            ("X", raw[8:10], C_TX),
            ("Y", raw[10:12], C_TX),
            ("Meta", raw[12:14], C_ACC),
            ("Sect", raw[14:16], C_OK),
            ("ReqID", raw[16:20], C_INFO),
            ("PayL", raw[20:24], C_TX),
            ("TTL", raw[24:28], C_TX),
        ]
        if body_end > HEADER_SIZE:
            segs.append(("Data", raw[HEADER_SIZE:body_end], C_TX))
        segs.append(("CRC32", raw[-4:], C_RED))

        mono = self.assets.mono_font
        for key, chunk, vcol in segs:
            hx = " ".join(f"{b:02X}" for b in chunk)
            if key == "Data" and len(raw) - 4 - HEADER_SIZE > 12:
                hx += "…"
            chip = QtWidgets.QLabel(
                f"<span style='color:{C_TX_2}'>{key}:</span> <span style='color:{vcol}'>{hx}</span>"
            )
            chip.setTextFormat(QtCore.Qt.TextFormat.RichText)
            chip.setStyleSheet(
                f"background: {C_SCR}; border: 1px solid {C_LINE_SOFT}; border-radius: 2px; "
                f"padding: 2px 5px; font-family: '{mono}'; font-size: 10px;"
            )
            self._chips_flow.addWidget(chip)

        crc_hex = " ".join(f"{b:02X}" for b in raw[-4:])
        self._human_lbl.setText(
            f"Magic={magic!r} | Ver={ver} | Flags=0x{flags:02X} ({', '.join(f_names) or 'REQUEST'}) | "
            f"Opcode={ent.frame.opcode_name()} (0x{op:02X}) | Status={ent.frame.status_name()} (0x{st:02X}) | "
            f"Coords=({cx}, {cy}) | Sector={SECTORS.get(sect, sect)} ({sect}) | ReqID={req_id} | "
            f"Meta={mlen} Б | PayL={plen} Б | TTL={ttl} с | CRC32={crc_hex}"
        )


# ----------------------------------------------------------------------
# Главное окно терминала КПК «Электроника-07»
# ----------------------------------------------------------------------
class StalkerPDAWindow(QtWidgets.QWidget):
    """Физический корпус КПК «Электроника-07» и 5 плоских разделов на базе ZPDA v1."""

    def __init__(self, args: argparse.Namespace, assets: AssetStore) -> None:
        super().__init__()
        self.args = args
        self.assets = assets
        self.signals = NetworkSignals()
        self.signals.event_received.connect(self._handle_server_event)
        self.signals.disconnected.connect(self._on_network_disconnect)

        self.callsign = args.callsign or "Стрелок"
        self.setWindowTitle(f"КПК Сталкера — {self.callsign} (ZPDA v1)")
        self.setWindowFlags(
            QtCore.Qt.WindowType.Window | QtCore.Qt.WindowType.FramelessWindowHint
        )

        rect_vals: tuple[int, int, int, int] | None = None
        raw_rect = getattr(args, "rect", "").strip()
        if raw_rect:
            parts = [int(x.strip()) for x in raw_rect.split(",")]
            if len(parts) == 4:
                rect_vals = (parts[0], parts[1], max(760, parts[2]), max(500, parts[3]))
        self.compact = bool(getattr(args, "compact", False)) or (
            rect_vals is not None and rect_vals[2] < 1100
        )

        self.resize(1160, 732)
        slot = getattr(args, "slot", "")
        if rect_vals is not None:
            rx, ry, rw, rh = rect_vals
            self.setMinimumSize(min(820, rw), min(540, rh))
            self.resize(rw, rh)
            self.move(rx, ry)
        else:
            screen = QtGui.QGuiApplication.primaryScreen()
            if slot in ("left", "right") and screen is not None:
                avail = screen.availableGeometry()
                if avail.width() >= 2240:
                    w = min(1160, avail.width() // 2 - 24)
                    h = min(740, avail.height() - 48)
                    x = avail.x() + 16 if slot == "left" else avail.x() + avail.width() // 2 + 8
                    y = avail.y() + 16
                else:
                    w = min(1140, max(980, avail.width() - 90))
                    h = min(720, max(640, avail.height() - 60))
                    x = avail.x() + 16 if slot == "left" else avail.x() + avail.width() - w - 16
                    y = avail.y() + 16 if slot == "left" else avail.y() + avail.height() - h - 16
                self.resize(w, h)
                self.move(x, y)

        if not assets.pda_icon.isNull():
            self.setWindowIcon(QtGui.QIcon(assets.pda_icon))

        self.client: ZPDAClient | None = None
        self.faction = args.faction if args.faction in FACTIONS else 1
        self.pos_x = max(0, min(1000, args.x))
        self.pos_y = max(0, min(1000, args.y))

        self.stalkers: dict[str, dict] = {}
        self.markers: dict[int, dict] = {}
        self._marker_max_ttl: dict[int, int] = {}
        self._marker_widgets: dict[int, MarkerRowWidget] = {}
        self._last_ttl_tick = time.monotonic()

        self.files: list[dict] = []
        self._packet_entries: list[PacketLogEntry] = []
        self._selected_marker_id: int | None = None
        self._selected_contact: str = ""
        self._selected_file_id_val: int | None = None
        self._active_chat_channel = "global"
        self._chat_messages: dict[str, list[dict]] = {"global": [], "faction": [], "dm": []}
        self._unread: dict[str, int] = {"global": 0, "faction": 0, "dm": 0}

        self._tx_blink_until = 0.0
        self._auto_preview_done = False
        self._drag_pos: QtCore.QPoint | None = None

        self._apply_global_qss()
        self._build_chassis_ui()
        self._bind_hotkeys()

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.timeout.connect(self._on_tick)
        self._anim_timer.start(200)

        if args.auto_connect and args.callsign:
            self._switch_to_main_screen()
            self._connect_to_server(args.host, args.port, self.callsign, self.faction)
            if args.tab:
                self.select_tab(args.tab)
        else:
            self._screen_stack.setCurrentIndex(0)

    def _apply_global_qss(self) -> None:
        ui, mono = self.assets.ui_font, self.assets.mono_font
        self.setStyleSheet(
            f"""
            QWidget {{
                color: {C_TX};
                font-family: '{ui}', 'Segoe UI', sans-serif;
                font-size: 13px;
            }}
            QFrame#PanelBox {{
                background-color: {C_PANEL};
                border: 1px solid {C_LINE};
            }}
            QFrame#PanelHeaderBar {{
                background-color: {C_PANEL_2};
                border: none;
                border-bottom: 1px solid {C_LINE};
            }}
            QLabel#PanelTitle {{
                color: {C_TX_2};
                font-size: 11px;
                font-weight: bold;
                letter-spacing: 0.7px;
                border: none;
                background: transparent;
            }}
            QLabel#PanelSub {{
                color: {C_TX_3};
                font-family: '{mono}';
                font-size: 10px;
                border: none;
                background: transparent;
            }}
            QLineEdit {{
                background-color: {C_SCR};
                color: {C_TX};
                border: 1px solid {C_LINE};
                border-radius: 2px;
                padding: 4px 8px;
                font-family: '{ui}';
                font-size: 12px;
            }}
            QLineEdit:focus {{
                border: 1px solid {C_ACC};
            }}
            QComboBox {{
                background-color: {C_SCR};
                color: {C_TX};
                border: 1px solid {C_LINE};
                border-radius: 2px;
                padding: 2px 8px;
                min-height: 20px;
                font-family: '{ui}';
                font-size: 12px;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 18px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {C_PANEL};
                color: {C_TX};
                border: 1px solid {C_ACC_DIM};
                selection-background-color: {C_ACC_BG};
                selection-color: {C_ACC};
            }}
            QPushButton {{
                background-color: {C_PANEL_2};
                color: {C_TX};
                border: 1px solid {C_LINE};
                border-radius: 2px;
                padding: 3px 9px;
                min-height: 20px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background-color: #272c21;
                border-color: #464c38;
                color: #dfd9c3;
            }}
            QPushButton:pressed {{
                background-color: {C_SCR};
            }}
            QPushButton:disabled {{
                color: {C_TX_3};
                border-color: {C_LINE_SOFT};
                background-color: {C_PANEL};
            }}
            QPushButton:checked, QPushButton#BtnAcc {{
                background-color: {C_ACC_BG};
                border: 1px solid {C_ACC_DIM};
                color: {C_ACC};
            }}
            QPushButton#BtnAcc:hover {{
                background-color: #352b19;
                border-color: {C_ACC};
            }}
            QPushButton#BtnDanger {{
                background-color: {C_RED_BG};
                border: 1px solid #5c271d;
                color: #df9a8f;
            }}
            QPushButton#BtnDanger:hover {{
                background-color: #351b16;
                border-color: {C_RED};
            }}
            QPushButton#BtnSm {{
                min-height: 17px;
                padding: 1px 7px;
                font-size: 10px;
            }}
            QPushButton#HwSos {{
                background-color: #4e1f18;
                border: 1px solid #2b100c;
                border-radius: 2px;
                color: #e6b9b0;
                font-size: 10px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton#HwSos:hover {{
                background-color: #64261c;
            }}
            QPushButton#HwSos[sosActive="true"] {{
                background-color: #782b1f;
                border: 1px solid {C_RED};
                color: #f6dcd6;
            }}
            QPushButton#HwPing {{
                background-color: #252620;
                border: 1px solid #161712;
                border-radius: 2px;
                color: #a9a693;
                font-size: 10px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton#HwPing:hover {{
                background-color: #31322a;
                color: #d6d2c0;
            }}
            QPushButton#WinBtn, QPushButton#WinClose {{
                background-color: #22231e;
                border: 1px solid #161712;
                border-radius: 2px;
                color: #8c8c7e;
                font-family: '{mono}';
                font-size: 10px;
                padding: 0px;
                min-height: 0px;
            }}
            QPushButton#WinBtn:hover {{
                background-color: #2e3028;
                color: {C_TX};
            }}
            QPushButton#WinClose:hover {{
                background-color: #5e251c;
                color: #f0c4bc;
            }}
            QTableWidget {{
                background-color: {C_PANEL};
                border: none;
                gridline-color: {C_LINE_SOFT};
                outline: none;
            }}
            QHeaderView::section {{
                background-color: {C_PANEL_2};
                color: {C_TX_2};
                border: none;
                border-bottom: 1px solid {C_LINE};
                padding: 5px 8px;
                font-size: 10.5px;
                font-weight: bold;
            }}
            QFrame#FileDropZone {{
                background-color: {C_SCR};
                border: 1px dashed {C_LINE};
                border-radius: 2px;
            }}
            QFrame#FileDropZone:hover, QFrame#FileDropZone[dragOver="true"] {{
                border-color: {C_ACC_DIM};
                background-color: {C_ACC_BG};
            }}
            QScrollBar:vertical {{
                background: {C_SCR};
                width: 8px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C_LINE};
                min-height: 24px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {C_ACC_DIM};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            """
        )

    def _make_panel(
        self, title: str, sub_text: str = ""
    ) -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout, QtWidgets.QLabel, QtWidgets.QHBoxLayout]:
        """Создаёт плоский модульный контейнер с 28px заголовком."""
        panel = QtWidgets.QFrame()
        panel.setObjectName("PanelBox")
        lay = QtWidgets.QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        hdr = QtWidgets.QFrame()
        hdr.setObjectName("PanelHeaderBar")
        hdr.setFixedHeight(28)
        hl = QtWidgets.QHBoxLayout(hdr)
        hl.setContentsMargins(10, 0, 10, 0)
        hl.setSpacing(6)

        t_lbl = QtWidgets.QLabel(title)
        t_lbl.setObjectName("PanelTitle")
        hl.addWidget(t_lbl)
        hl.addStretch(1)

        sub_lbl = QtWidgets.QLabel(sub_text)
        sub_lbl.setObjectName("PanelSub")
        hl.addWidget(sub_lbl)
        lay.addWidget(hdr)

        return panel, lay, sub_lbl, hl

    # ------------------------------------------------------------------
    # Отрисовка матового корпуса «Электроника-07» и сборка каркаса
    # ------------------------------------------------------------------
    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        p.fillRect(self.rect(), QtGui.QColor(C_BACKDROP))

        body = QtCore.QRect(4, 4, w - 8, h - 8)
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(body), 6, 6)
        p.save()
        p.setClipPath(path)
        p.drawTiledPixmap(body, self.assets.metal_tile)
        p.restore()

        # Внешняя кромка корпуса + внутренний 1px скос
        p.setPen(QtGui.QPen(QtGui.QColor("#141511"), 1))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body, 6, 6)
        p.setPen(QtGui.QPen(QtGui.QColor(C_CASE_HI), 1))
        p.drawLine(body.left() + 6, body.top() + 1, body.right() - 6, body.top() + 1)
        p.drawLine(body.left() + 1, body.top() + 6, body.left() + 1, body.bottom() - 6)
        p.setPen(QtGui.QPen(QtGui.QColor(C_CASE_LO), 1))
        p.drawLine(body.left() + 6, body.bottom() - 1, body.right() - 6, body.bottom() - 1)
        p.drawLine(body.right() - 1, body.top() + 6, body.right() - 1, body.bottom() - 6)

        # 4 угловых шлицевых винта Ø 10px
        for bx, by in ((15, 15), (w - 15, 15), (15, h - 15), (w - 15, h - 15)):
            p.setPen(QtGui.QPen(QtGui.QColor("#161712"), 1))
            p.setBrush(QtGui.QColor("#20211c"))
            p.drawEllipse(bx - 5, by - 5, 10, 10)
            p.setPen(QtGui.QPen(QtGui.QColor("#12130e"), 1.3))
            p.drawLine(bx - 3, by + 1, bx + 3, by - 2)

        # Выдавленная маркировка на верхней планке
        engraved = "ПДА «ЭЛЕКТРОНИКА-07» · ТЕРМИНАЛ СПЕЦСВЯЗИ ЗОНЫ · ZPDA V1"
        ef = QtGui.QFont(self.assets.ui_font, 9, QtGui.QFont.Weight.Bold)
        p.setFont(ef)
        tr = QtCore.QRect(32, 7, w - 180, 17)
        p.setPen(QtGui.QColor("#484a3e"))
        p.drawText(tr.translated(0, 1), QtCore.Qt.AlignmentFlag.AlignVCenter, engraved)
        p.setPen(QtGui.QColor("#141510"))
        p.drawText(tr, QtCore.Qt.AlignmentFlag.AlignVCenter, engraved)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and e.buttons() & QtCore.Qt.MouseButton.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, _e: QtGui.QMouseEvent) -> None:
        self._drag_pos = None

    def _build_chassis_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 10 if self.compact else 12)
        root.setSpacing(2)

        # Верхняя кромка: серийная табличка + мини-кнопки окна
        top_bar = QtWidgets.QHBoxLayout()
        top_bar.setContentsMargins(24, 3, 24, 2)
        top_bar.setSpacing(5)
        top_bar.addStretch(1)

        serial = QtWidgets.QLabel("№ 07-4192-З")
        serial.setStyleSheet(
            f"background: {C_CASE_PLATE}; border: 1px solid #161712; border-radius: 2px; "
            f"color: #7a7c6e; font-family: '{self.assets.mono_font}'; font-size: 9px; padding: 1px 6px;"
        )
        top_bar.addWidget(serial)

        min_btn = QtWidgets.QPushButton("–")
        min_btn.setObjectName("WinBtn")
        min_btn.setFixedSize(18, 16)
        min_btn.setToolTip("Свернуть окно")
        min_btn.clicked.connect(self.showMinimized)
        top_bar.addWidget(min_btn)

        cls_btn = QtWidgets.QPushButton("×")
        cls_btn.setObjectName("WinClose")
        cls_btn.setFixedSize(18, 16)
        cls_btn.setToolTip("Закрыть терминал КПК")
        cls_btn.clicked.connect(self.close)
        top_bar.addWidget(cls_btn)
        root.addLayout(top_bar)

        # Средняя строка: левые диоды + экран + правые аппаратные клавиши
        mid = QtWidgets.QHBoxLayout()
        mid.setContentsMargins(2, 0, 2, 0)
        mid.setSpacing(4 if self.compact else 6)

        self._led_strip = HardwareLedStrip(self.assets, compact=self.compact)
        mid.addWidget(self._led_strip)

        self._lcd = LcdScreenFrame(self.assets)
        lcd_lay = QtWidgets.QVBoxLayout(self._lcd)
        lcd_lay.setContentsMargins(3, 3, 3, 3)
        lcd_lay.setSpacing(0)

        self._screen_stack = QtWidgets.QStackedWidget()
        lcd_lay.addWidget(self._screen_stack)
        mid.addWidget(self._lcd, stretch=1)

        right_bezel = QtWidgets.QWidget()
        right_bezel.setFixedWidth(56 if self.compact else 64)
        rb_lay = QtWidgets.QVBoxLayout(right_bezel)
        rb_lay.setContentsMargins(2, 8, 2, 8)
        rb_lay.setSpacing(6)
        rb_lay.addStretch(1)

        self._dpad = HardwareDpad()
        self._dpad.pan_requested.connect(self._on_dpad_pan)
        self._dpad.center_requested.connect(self._on_dpad_center)
        rb_lay.addWidget(self._dpad, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        rb_lay.addSpacing(10)

        bw = 48 if self.compact else 52
        self._hw_sos = QtWidgets.QPushButton("SOS")
        self._hw_sos.setObjectName("HwSos")
        self._hw_sos.setFixedSize(bw, 28)
        self._hw_sos.setProperty("sosActive", False)
        self._hw_sos.clicked.connect(self._ui_send_sos)
        rb_lay.addWidget(self._hw_sos, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

        hw_ping = QtWidgets.QPushButton("PING")
        hw_ping.setObjectName("HwPing")
        hw_ping.setFixedSize(bw, 26)
        hw_ping.clicked.connect(self._ui_ping)
        rb_lay.addWidget(hw_ping, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        rb_lay.addStretch(1)

        mid.addWidget(right_bezel)
        root.addLayout(mid, stretch=1)

        self._build_login_page()
        self._build_main_page()

    def _bind_hotkeys(self) -> None:
        for i in range(5):
            sc = QtGui.QShortcut(QtGui.QKeySequence(f"F{i + 1}"), self)
            sc.activated.connect(lambda idx=i: self._on_hotkey_tab(idx))

    def _on_hotkey_tab(self, idx: int) -> None:
        if self._screen_stack.currentIndex() == 1:
            self.select_tab_index(idx)

    # ------------------------------------------------------------------
    # Экран входа (инициализация КПК)
    # ------------------------------------------------------------------
    def _build_login_page(self) -> None:
        page = QtWidgets.QWidget()
        root_lay = QtWidgets.QVBoxLayout(page)
        root_lay.addStretch(1)

        card, c_lay, _, _ = self._make_panel(
            "ИНИЦИАЛИЗАЦИЯ МОДУЛЯ СВЯЗИ КПК // ПРОТОКОЛ ZPDA V1", "TCP/IP"
        )
        card.setFixedSize(620, 368)

        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(16, 16, 16, 16)
        body.setSpacing(18)

        left_box = QtWidgets.QVBoxLayout()
        left_box.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignHCenter)
        self._login_av_lbl = QtWidgets.QLabel()
        self._login_av_lbl.setFixedSize(136, 136)
        self._login_av_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        left_box.addWidget(self._login_av_lbl)

        self._login_patch_lbl = QtWidgets.QLabel()
        self._login_patch_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        left_box.addSpacing(8)
        left_box.addWidget(self._login_patch_lbl)

        self._login_fac_lbl = QtWidgets.QLabel(FACTIONS[self.faction]["name"].upper())
        self._login_fac_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._login_fac_lbl.setStyleSheet(f"color: {C_ACC}; font-weight: bold; font-size: 14px;")
        left_box.addWidget(self._login_fac_lbl)
        left_box.addStretch(1)
        body.addLayout(left_box)

        form = QtWidgets.QVBoxLayout()
        form.setSpacing(7)
        self._ed_host = QtWidgets.QLineEdit(self.args.host)
        self._ed_port = QtWidgets.QLineEdit(str(self.args.port))
        self._ed_callsign = QtWidgets.QLineEdit(self.callsign)
        self._ed_callsign.textChanged.connect(self._refresh_login_avatar)

        for lbl_txt, ed in (
            ("IP-адрес узла ретранслятора:", self._ed_host),
            ("TCP-порт сервера:", self._ed_port),
            ("Позывной сталкера в сети:", self._ed_callsign),
        ):
            lb = QtWidgets.QLabel(lbl_txt)
            lb.setStyleSheet(f"color: {C_TX_2}; font-size: 12px;")
            form.addWidget(lb)
            form.addWidget(ed)

        lb_f = QtWidgets.QLabel("Группировка:")
        lb_f.setStyleSheet(f"color: {C_TX_2}; font-size: 12px;")
        form.addWidget(lb_f)

        f_row = QtWidgets.QHBoxLayout()
        f_row.setSpacing(4)
        self._fac_group = QtWidgets.QButtonGroup(self)
        for fid in (1, 2, 3, 4, 5):
            btn = QtWidgets.QPushButton(FACTIONS[fid]["name"])
            btn.setCheckable(True)
            btn.setProperty("fid", fid)
            if fid == self.faction:
                btn.setChecked(True)
            btn.clicked.connect(self._on_login_faction_btn)
            self._fac_group.addButton(btn)
            f_row.addWidget(btn)
        form.addLayout(f_row)

        self._login_err = QtWidgets.QLabel("")
        self._login_err.setStyleSheet(f"color: {C_RED}; font-size: 12px;")
        form.addWidget(self._login_err)

        conn_btn = QtWidgets.QPushButton("ПОДКЛЮЧИТЬСЯ К СЕТИ ЗОНЫ")
        conn_btn.setObjectName("BtnAcc")
        conn_btn.clicked.connect(self._submit_login)
        form.addWidget(conn_btn)
        body.addLayout(form, stretch=1)

        c_lay.addLayout(body)
        root_lay.addWidget(card, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        root_lay.addStretch(1)
        self._screen_stack.addWidget(page)
        self._refresh_login_avatar()
        self._login_patch_lbl.setPixmap(self.assets.patches_lg[self.faction])

    def _refresh_login_avatar(self) -> None:
        cs = self._ed_callsign.text().strip() or self.callsign
        fcol = FACTION_FRAME_COLORS.get(self.faction, C_LINE)
        self._login_av_lbl.setStyleSheet(
            f"background: {C_SCR}; border: 1px solid {fcol}; border-radius: 2px;"
        )
        self._login_av_lbl.setPixmap(self.assets.get_avatar(cs, self.faction, "lg"))

    def _on_login_faction_btn(self) -> None:
        btn = self.sender()
        if btn is None:
            return
        fid = int(btn.property("fid"))
        self.faction = fid
        self._refresh_login_avatar()
        self._login_patch_lbl.setPixmap(self.assets.patches_lg[fid])
        self._login_fac_lbl.setText(FACTIONS[fid]["name"].upper())

    def _submit_login(self) -> None:
        host = self._ed_host.text().strip() or "127.0.0.1"
        try:
            port = int(self._ed_port.text().strip())
        except ValueError:
            self._login_err.setText("Некорректный TCP-порт")
            return
        cs = self._ed_callsign.text().strip()
        if not cs:
            self._login_err.setText("Укажите позывной сталкера")
            return
        self.callsign = cs
        self._switch_to_main_screen()
        self._connect_to_server(host, port, cs, self.faction)

    # ------------------------------------------------------------------
    # Главный экран: рабочая область + плоский футер F1–F5 + статус-бар
    # ------------------------------------------------------------------
    def _build_main_page(self) -> None:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._tab_stack = QtWidgets.QStackedWidget()
        lay.addWidget(self._tab_stack, stretch=1)

        self._build_tab_map()
        self._build_tab_chat()
        self._build_tab_contacts()
        self._build_tab_files()
        self._build_tab_hex()

        nav_bar = QtWidgets.QFrame()
        nav_bar.setFixedHeight(32)
        nav_bar.setStyleSheet(
            f"background-color: {C_PANEL}; border: none; border-top: 1px solid {C_LINE};"
        )
        n_lay = QtWidgets.QHBoxLayout(nav_bar)
        n_lay.setContentsMargins(0, 0, 10 if self.compact else 12, 0)
        n_lay.setSpacing(0)

        self._nav_buttons: list[FooterTabButton] = []
        tabs = (
            ("F1", "КАРТА"),
            ("F2", "СЕТЬ"),
            ("F3", "КОНТАКТЫ"),
            ("F4", "НОСИТЕЛИ"),
            ("F5", "ОТЛАДКА"),
        )
        for idx, (fkey, title) in enumerate(tabs):
            tb = FooterTabButton(idx, fkey, title, self.assets, compact=self.compact)
            tb.tab_clicked.connect(self.select_tab_index)
            self._nav_buttons.append(tb)
            n_lay.addWidget(tb)
        self._nav_buttons[0].set_active(True)

        n_lay.addStretch(1)

        # Статус-бар справа с 1px вертикальными разделителями (без символа |)
        st_box = QtWidgets.QHBoxLayout()
        st_box.setSpacing(6 if self.compact else 8)

        self._hdr_patch = QtWidgets.QLabel()
        self._hdr_patch.setFixedSize(14, 14)
        self._hdr_patch.setPixmap(self.assets.patches_xs.get(self.faction, QtGui.QPixmap()))
        st_box.addWidget(self._hdr_patch)

        self._hdr_me = QtWidgets.QLabel(self.callsign)
        self._hdr_me.setStyleSheet(f"color: {C_TX}; font-weight: bold; font-size: 12px;")
        st_box.addWidget(self._hdr_me)

        self._hdr_fac = QtWidgets.QLabel(f"[{FACTIONS[self.faction]['name']}]")
        self._hdr_fac.setStyleSheet(f"color: {C_TX_2}; font-size: 12px;")
        st_box.addWidget(self._hdr_fac)

        st_box.addWidget(self._make_status_sep())

        self._sig_bat = SignalBatteryIconWidget()
        st_box.addWidget(self._sig_bat)

        st_box.addWidget(self._make_status_sep())

        self._lbl_rtt = QtWidgets.QLabel("0.00 мс")
        self._lbl_rtt.setStyleSheet(
            f"color: {C_TX_2}; font-family: '{self.assets.mono_font}'; font-size: 10.5px;"
        )
        st_box.addWidget(self._lbl_rtt)

        st_box.addWidget(self._make_status_sep())

        self._lbl_clock = QtWidgets.QLabel(datetime.now().strftime("%H:%M"))
        self._lbl_clock.setStyleSheet(
            f"color: {C_TX}; font-family: '{self.assets.mono_font}'; font-size: 10.5px;"
        )
        st_box.addWidget(self._lbl_clock)

        n_lay.addLayout(st_box)
        lay.addWidget(nav_bar)
        self._screen_stack.addWidget(page)

    @staticmethod
    def _make_status_sep() -> QtWidgets.QFrame:
        sep = QtWidgets.QFrame()
        sep.setFixedSize(1, 14)
        sep.setStyleSheet(f"background: {C_LINE}; border: none;")
        return sep

    def _switch_to_main_screen(self) -> None:
        self._screen_stack.setCurrentIndex(1)
        self._refresh_header_info()

    def select_tab(self, name: str) -> None:
        mapping = {"map": 0, "chat": 1, "contacts": 2, "files": 3, "hex": 4, "debug": 4}
        self.select_tab_index(mapping.get(name.lower(), 0))

    def select_tab_index(self, idx: int) -> None:
        idx = max(0, min(4, idx))
        self._tab_stack.setCurrentIndex(idx)
        for i, btn in enumerate(self._nav_buttons):
            btn.set_active(i == idx)
        if idx == 1:
            self._unread[self._active_chat_channel] = 0
            self._sync_unread_badges()
        elif idx == 4:
            self._ui_refresh_hex()

    # --- F1: КАРТА ЗОНЫ ---
    def _build_tab_map(self) -> None:
        tab = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        map_box = QtWidgets.QFrame()
        map_box.setObjectName("PanelBox")
        ml = QtWidgets.QVBoxLayout(map_box)
        ml.setContentsMargins(0, 0, 0, 0)
        self.map_widget = ZoneMapWidget(self.assets)
        self.map_widget.zoom = max(0.85, min(2.4, self.args.zoom))
        self.map_widget.self_callsign = self.callsign
        self.map_widget.self_x = self.pos_x
        self.map_widget.self_y = self.pos_y
        self.map_widget.map_clicked.connect(self._on_map_click)
        self.map_widget.marker_selected.connect(self._on_map_marker_pick)
        ml.addWidget(self.map_widget)
        lay.addWidget(map_box, stretch=1)

        right, r_lay, self._markers_cnt_lbl, _ = self._make_panel(
            "ТАКТИЧЕСКАЯ ОБСТАНОВКА", "0 МЕТОК"
        )
        right.setFixedWidth(258 if self.compact else 284)

        body = QtWidgets.QWidget()
        bl = QtWidgets.QVBoxLayout(body)
        bl.setContentsMargins(8, 8, 8, 8)
        bl.setSpacing(7)

        # Карточка SOS / выбранного маяка
        self._sos_card = QtWidgets.QFrame()
        self._sos_card.setObjectName("SosCard")
        self._sos_card.setStyleSheet(
            f"QFrame#SosCard {{ background: {C_PANEL_2}; border: 1px solid {C_LINE}; "
            f"border-left: 2px solid {C_ACC_DIM}; }}"
        )
        sc_lay = QtWidgets.QVBoxLayout(self._sos_card)
        sc_lay.setContentsMargins(8, 7, 8, 8)
        sc_lay.setSpacing(5)

        top_sc = QtWidgets.QHBoxLayout()
        top_sc.setSpacing(8)
        self._sc_av = QtWidgets.QLabel()
        self._sc_av.setFixedSize(34, 34)
        self._sc_av.setStyleSheet(
            f"background: {C_SCR}; border: 1px solid {C_LINE}; border-radius: 2px;"
        )
        self._sc_av.setPixmap(self.assets.get_avatar(self.callsign, self.faction, "sq34"))
        top_sc.addWidget(self._sc_av)

        sc_info = QtWidgets.QVBoxLayout()
        sc_info.setSpacing(1)
        self._sc_title = QtWidgets.QLabel("Активных сигналов бедствия нет")
        self._sc_title.setStyleSheet(f"color: {C_TX}; font-weight: bold; font-size: 12px; border: none;")
        self._sc_title.setWordWrap(True)
        self._sc_sub = QtWidgets.QLabel("Радиоэфир спокоен.")
        self._sc_sub.setStyleSheet(
            f"color: {C_TX_2}; font-family: '{self.assets.mono_font}'; font-size: 10px; border: none;"
        )
        sc_info.addWidget(self._sc_title)
        sc_info.addWidget(self._sc_sub)
        top_sc.addLayout(sc_info, stretch=1)
        sc_lay.addLayout(top_sc)

        self._sc_body = QtWidgets.QLabel("Нажмите ЛКМ по карте для передачи координат.")
        self._sc_body.setWordWrap(True)
        self._sc_body.setStyleSheet(f"color: {C_TX}; font-size: 12px; border: none;")
        sc_lay.addWidget(self._sc_body)

        self._sc_ack = QtWidgets.QLabel("")
        self._sc_ack.setWordWrap(True)
        self._sc_ack.setStyleSheet(f"color: {C_ACC}; font-size: 11px; border: none;")
        self._sc_ack.hide()
        sc_lay.addWidget(self._sc_ack)

        self._sc_btn_resp = QtWidgets.QPushButton("ОТКЛИКНУТЬСЯ НА SOS")
        self._sc_btn_resp.clicked.connect(self._ui_respond_sos)
        sc_lay.addWidget(self._sc_btn_resp)
        bl.addWidget(self._sos_card)

        sub_lbl = QtWidgets.QLabel("АКТИВНЫЕ МЕТКИ И МАЯКИ (TTL)")
        sub_lbl.setStyleSheet(f"color: {C_TX_2}; font-size: 10.5px; font-weight: bold;")
        bl.addWidget(sub_lbl)

        self._markers_scroll = QtWidgets.QScrollArea()
        self._markers_scroll.setWidgetResizable(True)
        self._markers_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._markers_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._markers_container = QtWidgets.QWidget()
        self._markers_container.setStyleSheet("background: transparent;")
        self._markers_vbox = QtWidgets.QVBoxLayout(self._markers_container)
        self._markers_vbox.setContentsMargins(0, 0, 2, 0)
        self._markers_vbox.setSpacing(4)
        self._markers_vbox.addStretch(1)
        self._markers_scroll.setWidget(self._markers_container)
        bl.addWidget(self._markers_scroll, stretch=1)

        btn_grid = QtWidgets.QGridLayout()
        btn_grid.setSpacing(5)
        b_sos = QtWidgets.QPushButton("МАЯК SOS")
        b_sos.setObjectName("BtnDanger")
        b_sos.clicked.connect(self._ui_send_sos)
        b_mark = QtWidgets.QPushButton("+ МЕТКА")
        b_mark.clicked.connect(self._ui_add_marker)
        b_ctr = QtWidgets.QPushButton("ЦЕНТР")
        b_ctr.clicked.connect(lambda: self.map_widget.center_on(self.pos_x, self.pos_y))
        b_zout = QtWidgets.QPushButton("−")
        b_zout.setFixedWidth(30)
        b_zout.clicked.connect(lambda: self.map_widget.adjust_zoom(1 / 1.18))
        b_zin = QtWidgets.QPushButton("+")
        b_zin.setFixedWidth(30)
        b_zin.clicked.connect(lambda: self.map_widget.adjust_zoom(1.18))

        btn_grid.addWidget(b_sos, 0, 0, 1, 2)
        btn_grid.addWidget(b_mark, 0, 2, 1, 2)
        btn_grid.addWidget(b_ctr, 1, 0, 1, 2)
        btn_grid.addWidget(b_zout, 1, 2, 1, 1)
        btn_grid.addWidget(b_zin, 1, 3, 1, 1)
        bl.addLayout(btn_grid)

        r_lay.addWidget(body, stretch=1)
        lay.addWidget(right)
        self._tab_stack.addWidget(tab)

    # --- F2: СТАЛКЕРСКАЯ СЕТЬ ---
    def _build_tab_chat(self) -> None:
        outer = QtWidgets.QWidget()
        ol = QtWidgets.QVBoxLayout(outer)
        ol.setContentsMargins(8, 8, 8, 8)
        panel = QtWidgets.QFrame()
        panel.setObjectName("PanelBox")
        lay = QtWidgets.QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        hdr_row = QtWidgets.QFrame()
        hdr_row.setObjectName("PanelHeaderBar")
        hdr_row.setFixedHeight(34)
        hr = QtWidgets.QHBoxLayout(hdr_row)
        hr.setContentsMargins(10, 0, 10, 0)
        hr.setSpacing(8)

        lb_ch = QtWidgets.QLabel("КАНАЛ:")
        lb_ch.setObjectName("PanelTitle")
        hr.addWidget(lb_ch)

        seg_wrap = QtWidgets.QFrame()
        seg_wrap.setStyleSheet(
            f"background: {C_SCR}; border: 1px solid {C_LINE}; border-radius: 2px;"
        )
        sl = QtWidgets.QHBoxLayout(seg_wrap)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(2)

        self._ch_group = QtWidgets.QButtonGroup(self)
        self._ch_btns: dict[str, QtWidgets.QPushButton] = {}
        for idx, (key, title) in enumerate(
            (("global", "ОБЩИЙ ЭФИР"), ("faction", "ГРУППИРОВКА"), ("dm", "ЛИЧНЫЕ (ЛС)"))
        ):
            b = QtWidgets.QPushButton(title)
            b.setCheckable(True)
            b.setProperty("ch_mode", idx)
            b.setProperty("ch_key", key)
            b.setProperty("base_title", title)
            b.setStyleSheet(
                "QPushButton { border: none; min-height: 18px; padding: 2px 9px; font-size: 11px; }"
                f"QPushButton:checked {{ background: {C_ACC_BG}; color: {C_ACC}; border: 1px solid {C_ACC_DIM}; }}"
            )
            if idx == 0:
                b.setChecked(True)
            b.clicked.connect(self._on_chat_mode_changed)
            self._ch_group.addButton(b)
            self._ch_btns[key] = b
            sl.addWidget(b)
        hr.addWidget(seg_wrap)

        hr.addStretch(1)
        lb_pm = QtWidgets.QLabel("АДРЕСАТ ЛС:")
        lb_pm.setObjectName("PanelTitle")
        hr.addWidget(lb_pm)
        self._pm_cb = QtWidgets.QComboBox()
        self._pm_cb.setMinimumWidth(132 if self.compact else 150)
        self._pm_cb.setEnabled(False)
        self._pm_cb.currentTextChanged.connect(lambda _: self._update_composer_prefix())
        hr.addWidget(self._pm_cb)
        lay.addWidget(hdr_row)

        self._chat_scroll = QtWidgets.QScrollArea()
        self._chat_scroll.setWidgetResizable(True)
        self._chat_scroll.setStyleSheet(f"QScrollArea {{ background: {C_SCR}; border: none; }}")
        self._chat_container = QtWidgets.QWidget()
        self._chat_container.setStyleSheet(f"background: {C_SCR};")
        self._chat_layout = QtWidgets.QVBoxLayout(self._chat_container)
        self._chat_layout.setContentsMargins(10, 8, 10, 8)
        self._chat_layout.setSpacing(3)
        self._chat_layout.addStretch(1)
        self._chat_scroll.setWidget(self._chat_container)
        lay.addWidget(self._chat_scroll, stretch=1)

        comp = QtWidgets.QFrame()
        comp.setStyleSheet(
            f"background: {C_PANEL_2}; border: none; border-top: 1px solid {C_LINE};"
        )
        cl = QtWidgets.QVBoxLayout(comp)
        cl.setContentsMargins(10, 6, 10, 5)
        cl.setSpacing(3)

        bot = QtWidgets.QHBoxLayout()
        bot.setSpacing(6)
        self._composer_prefix = QtWidgets.QLabel("[ОБЩИЙ] >")
        self._composer_prefix.setStyleSheet(
            f"color: {C_ACC}; font-family: '{self.assets.mono_font}'; font-size: 11px; border: none;"
        )
        bot.addWidget(self._composer_prefix)

        self._chat_input = QtWidgets.QLineEdit()
        self._chat_input.setPlaceholderText("Введите сообщение для передачи по сети ZPDA...")
        self._chat_input.returnPressed.connect(self._ui_send_chat)
        bot.addWidget(self._chat_input, stretch=1)

        b_send = QtWidgets.QPushButton("ПЕРЕДАТЬ")
        b_send.setObjectName("BtnAcc")
        b_send.clicked.connect(self._ui_send_chat)
        bot.addWidget(b_send)

        b_file = QtWidgets.QPushButton("ФАЙЛ...")
        b_file.clicked.connect(self._ui_upload_file)
        bot.addWidget(b_file)
        cl.addLayout(bot)

        hint = QtWidgets.QLabel("Enter — передать · Сквозное шифрование ZPDA v1")
        hint.setStyleSheet(
            f"color: {C_TX_3}; font-family: '{self.assets.mono_font}'; font-size: 9.5px; border: none;"
        )
        cl.addWidget(hint)
        lay.addWidget(comp)

        ol.addWidget(panel)
        self._tab_stack.addWidget(outer)

    # --- F3: КОНТАКТЫ ---
    def _build_tab_contacts(self) -> None:
        tab = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        left, ll, self._contacts_sub_lbl, l_hl = self._make_panel(
            "РАДИОСЕТИ СТАЛКЕРОВ", "0 В СЕТИ"
        )
        b_ref = QtWidgets.QPushButton("ОБНОВИТЬ")
        b_ref.setObjectName("BtnSm")
        b_ref.clicked.connect(self._ui_refresh_world)
        l_hl.addWidget(b_ref)

        fbar = QtWidgets.QFrame()
        fbar.setStyleSheet(f"background: {C_PANEL}; border: none; border-bottom: 1px solid {C_LINE_SOFT};")
        fl = QtWidgets.QHBoxLayout(fbar)
        fl.setContentsMargins(10, 6, 10, 6)
        self._contacts_filter = QtWidgets.QLineEdit()
        self._contacts_filter.setPlaceholderText("Поиск по позывному, группировке или сектору...")
        self._contacts_filter.textChanged.connect(lambda _: self._render_contacts_table())
        fl.addWidget(self._contacts_filter)
        ll.addWidget(fbar)

        self.contacts_table = QtWidgets.QTableWidget(0, 5)
        self.contacts_table.setHorizontalHeaderLabels(
            ["Позывной", "Группировка", "Сектор", "Статус", "Координаты"]
        )
        self.contacts_table.setItemDelegate(LeftAccentRowDelegate(self.contacts_table))
        self.contacts_table.verticalHeader().setVisible(False)
        self.contacts_table.verticalHeader().setDefaultSectionSize(28)
        self.contacts_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.contacts_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.contacts_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.contacts_table.setShowGrid(False)
        self.contacts_table.setWordWrap(False)
        ch = self.contacts_table.horizontalHeader()
        ch.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        ch.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Fixed)
        ch.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Fixed)
        ch.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Fixed)
        ch.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Fixed)
        self.contacts_table.setColumnWidth(1, 96)
        self.contacts_table.setColumnWidth(2, 92)
        self.contacts_table.setColumnWidth(3, 68)
        self.contacts_table.setColumnWidth(4, 88)
        self.contacts_table.itemSelectionChanged.connect(self._on_contact_row_selected)
        ll.addWidget(self.contacts_table, stretch=1)
        lay.addWidget(left, stretch=1)

        right, rl, self._contact_id_lbl, _ = self._make_panel("ДОСЬЕ КОНТАКТА", "ID #—")
        right.setFixedWidth(254 if self.compact else 284)

        dbody = QtWidgets.QWidget()
        dl = QtWidgets.QVBoxLayout(dbody)
        dl.setContentsMargins(10, 10, 10, 10)
        dl.setSpacing(10)

        hero = QtWidgets.QHBoxLayout()
        hero.setSpacing(10)
        self._cd_av = QtWidgets.QLabel()
        self._cd_av.setFixedSize(44, 44)
        hero.addWidget(self._cd_av)

        hinfo = QtWidgets.QVBoxLayout()
        hinfo.setSpacing(2)
        self._cd_name = QtWidgets.QLabel("—")
        self._cd_name.setStyleSheet(f"color: {C_TX}; font-weight: bold; font-size: 15px;")
        self._cd_fac = QtWidgets.QLabel("—")
        self._cd_fac.setStyleSheet(f"color: {C_TX_2}; font-size: 12px;")
        hinfo.addWidget(self._cd_name)
        hinfo.addWidget(self._cd_fac)
        hero.addLayout(hinfo, stretch=1)

        self._cd_patch = QtWidgets.QLabel()
        self._cd_patch.setFixedSize(24, 24)
        hero.addWidget(self._cd_patch)
        dl.addLayout(hero)

        kv = QtWidgets.QGridLayout()
        kv.setHorizontalSpacing(10)
        kv.setVerticalSpacing(5)
        self._cd_kv: dict[str, QtWidgets.QLabel] = {}
        for r_idx, (k_key, k_label) in enumerate(
            (("status", "Статус"), ("sector", "Сектор"), ("coords", "Координаты"), ("node", "Тип узла"))
        ):
            kl = QtWidgets.QLabel(k_label)
            kl.setStyleSheet(f"color: {C_TX_3}; font-size: 11.5px;")
            vl = QtWidgets.QLabel("—")
            vl.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            vl.setStyleSheet(
                f"color: {C_TX}; font-family: '{self.assets.mono_font}'; font-size: 11px;"
            )
            kv.addWidget(kl, r_idx, 0)
            kv.addWidget(vl, r_idx, 1)
            self._cd_kv[k_key] = vl
        dl.addLayout(kv)

        self._cd_note = QtWidgets.QLabel("Выберите сталкера в списке для просмотра радиоданных.")
        self._cd_note.setWordWrap(True)
        self._cd_note.setStyleSheet(
            f"background: {C_SCR}; border: 1px solid {C_LINE_SOFT}; padding: 8px; "
            f"color: {C_TX_2}; font-size: 12px;"
        )
        dl.addWidget(self._cd_note)
        dl.addStretch(1)

        acts = QtWidgets.QHBoxLayout()
        acts.setSpacing(6)
        self._cd_btn_pm = QtWidgets.QPushButton("ЛС")
        self._cd_btn_pm.setObjectName("BtnAcc")
        self._cd_btn_pm.clicked.connect(self._on_dossier_pm)
        self._cd_btn_map = QtWidgets.QPushButton("НА КАРТЕ")
        self._cd_btn_map.clicked.connect(self._on_dossier_map)
        acts.addWidget(self._cd_btn_pm)
        acts.addWidget(self._cd_btn_map)
        dl.addLayout(acts)

        rl.addWidget(dbody, stretch=1)
        lay.addWidget(right)
        self._tab_stack.addWidget(tab)

    # --- F4: НОСИТЕЛИ ---
    def _build_tab_files(self) -> None:
        tab = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        left, ll, self._files_cnt_lbl, _ = self._make_panel(
            "РЕЕСТР ЭЛЕКТРОННЫХ НОСИТЕЛЕЙ И ДОКУМЕНТОВ", "0 НОСИТЕЛЕЙ"
        )

        tbar = QtWidgets.QFrame()
        tbar.setStyleSheet(f"background: {C_PANEL}; border: none; border-bottom: 1px solid {C_LINE_SOFT};")
        tl = QtWidgets.QHBoxLayout(tbar)
        tl.setContentsMargins(10, 6, 10, 6)
        tl.setSpacing(6)
        b_up = QtWidgets.QPushButton("ЗАГРУЗИТЬ НОСИТЕЛЬ")
        b_up.setObjectName("BtnAcc")
        b_up.clicked.connect(self._ui_upload_file)
        b_dl = QtWidgets.QPushButton("СОХРАНИТЬ НА ДИСК")
        b_dl.clicked.connect(self._ui_download_file)
        b_pv = QtWidgets.QPushButton("ПРЕДПРОСМОТР")
        b_pv.clicked.connect(self._ui_preview_file)
        tl.addWidget(b_up)
        tl.addWidget(b_dl)
        tl.addWidget(b_pv)
        tl.addStretch(1)
        ll.addWidget(tbar)

        self.files_table = QtWidgets.QTableWidget(0, 6)
        self.files_table.setHorizontalHeaderLabels(
            ["ID", "Носитель / Имя файла", "Отправитель", "Размер", "SHA-256", "TTL"]
        )
        self.files_table.setItemDelegate(LeftAccentRowDelegate(self.files_table))
        self.files_table.setIconSize(QtCore.QSize(14, 14))
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.verticalHeader().setDefaultSectionSize(28)
        self.files_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.files_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files_table.setShowGrid(False)
        self.files_table.setWordWrap(False)
        hh = self.files_table.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeMode.Fixed)
        self.files_table.setColumnWidth(0, 34)
        self.files_table.setColumnWidth(2, 92)
        self.files_table.setColumnWidth(3, 76)
        self.files_table.setColumnWidth(5, 54)
        self.files_table.itemSelectionChanged.connect(self._on_file_row_selected)
        self.files_table.itemDoubleClicked.connect(lambda _: self._ui_preview_file())
        ll.addWidget(self.files_table, stretch=1)

        dz_wrap = QtWidgets.QVBoxLayout()
        dz_wrap.setContentsMargins(10, 6, 10, 8)
        self._file_dropzone = FileDropZone(self.assets)
        self._file_dropzone.file_dropped.connect(self._upload_file_path)
        self._file_dropzone.clicked.connect(self._ui_upload_file)
        dz_wrap.addWidget(self._file_dropzone)
        ll.addLayout(dz_wrap)
        lay.addWidget(left, stretch=1)

        right, rl, _, _ = self._make_panel("ПРОСМОТР НОСИТЕЛЯ", "SHA-256")
        right.setFixedWidth(274 if self.compact else 312)

        pbody = QtWidgets.QWidget()
        pvl = QtWidgets.QVBoxLayout(pbody)
        pvl.setContentsMargins(10, 9, 10, 9)
        pvl.setSpacing(8)

        self._file_pv_meta = QtWidgets.QLabel("Носитель не выбран")
        self._file_pv_meta.setWordWrap(True)
        self._file_pv_meta.setStyleSheet(
            f"color: {C_ACC}; font-family: '{self.assets.mono_font}'; font-size: 10.5px;"
        )
        pvl.addWidget(self._file_pv_meta)

        self._file_pv_img = QtWidgets.QLabel("Выберите файл в реестре и нажмите «ПРЕДПРОСМОТР».")
        self._file_pv_img.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self._file_pv_img.setWordWrap(True)
        self._file_pv_img.setMinimumHeight(180 if self.compact else 216)
        self._file_pv_img.setStyleSheet(
            f"background: {C_SCR}; border: 1px solid {C_LINE}; color: {C_TX_2}; padding: 8px;"
        )
        pvl.addWidget(self._file_pv_img, stretch=1)

        meta_box = QtWidgets.QFrame()
        meta_box.setStyleSheet(f"background: {C_SCR}; border: 1px solid {C_LINE_SOFT};")
        ml = QtWidgets.QVBoxLayout(meta_box)
        ml.setContentsMargins(9, 7, 9, 7)
        ml.setSpacing(3)
        self._file_pv_info = QtWidgets.QLabel("Ожидание загрузки носителя…")
        self._file_pv_info.setStyleSheet(
            f"color: {C_TX_2}; font-family: '{self.assets.mono_font}'; font-size: 10px; border: none;"
        )
        self._file_pv_sha = QtWidgets.QLabel("")
        self._file_pv_sha.setWordWrap(True)
        self._file_pv_sha.setStyleSheet(
            f"color: {C_OK}; font-family: '{self.assets.mono_font}'; font-size: 10px; border: none;"
        )
        self._file_pv_hash_line = QtWidgets.QLabel("")
        self._file_pv_hash_line.setWordWrap(True)
        self._file_pv_hash_line.setStyleSheet(
            f"color: {C_TX_3}; font-family: '{self.assets.mono_font}'; font-size: 9.5px; border: none;"
        )
        ml.addWidget(self._file_pv_info)
        ml.addWidget(self._file_pv_sha)
        ml.addWidget(self._file_pv_hash_line)
        pvl.addWidget(meta_box)

        rl.addWidget(pbody, stretch=1)
        lay.addWidget(right)
        self._tab_stack.addWidget(tab)

    # --- F5: ОТЛАДКА ZPDA ---
    def _build_tab_hex(self) -> None:
        tab = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        # Верхняя строка: 5 плоских карточек телеметрии
        stat_row = QtWidgets.QHBoxLayout()
        stat_row.setSpacing(6)
        self._stat_cells: list[QtWidgets.QLabel] = []
        val_px = 13 if self.compact else 15
        for title in ("КПК В СЕТИ", "ЗАПРОСОВ", "RX / TX БАЙТ", "АКТИВНЫХ SOS", "АПТАЙМ / RTT"):
            box = QtWidgets.QFrame()
            box.setObjectName("PanelBox")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(10, 6, 10, 6)
            bl.setSpacing(2)
            t_lbl = QtWidgets.QLabel(title)
            t_lbl.setStyleSheet(f"color: {C_TX_2}; font-size: 10px; font-weight: bold; letter-spacing: 0.5px;")
            v_lbl = QtWidgets.QLabel("—")
            v_lbl.setStyleSheet(
                f"color: {C_TX}; font-family: '{self.assets.mono_font}'; font-weight: bold; font-size: {val_px}px;"
            )
            bl.addWidget(t_lbl)
            bl.addWidget(v_lbl)
            self._stat_cells.append(v_lbl)
            stat_row.addWidget(box)
        lay.addLayout(stat_row)

        # Таблица кадров
        tbl_panel, tbl_lay, _, hl = self._make_panel(
            "ИНЖЕНЕРНОЕ МЕНЮ // АНАЛИЗАТОР БИНАРНЫХ КАДРОВ ZPDA V1"
        )
        b_ref = QtWidgets.QPushButton("ОБНОВИТЬ")
        b_ref.setObjectName("BtnSm")
        b_ref.clicked.connect(self._ui_refresh_hex)
        b_png = QtWidgets.QPushButton("PING")
        b_png.setObjectName("BtnSm")
        b_png.clicked.connect(self._ui_ping)
        hl.addWidget(b_ref)
        hl.addWidget(b_png)

        self.hex_table = QtWidgets.QTableWidget(0, 7)
        self.hex_table.setHorizontalHeaderLabels(
            ["Напр.", "Время", "Команда", "Статус", "ReqID", "Байт", "Первые байты кадра (Big-Endian)"]
        )
        self.hex_table.setItemDelegate(LeftAccentRowDelegate(self.hex_table))
        self.hex_table.verticalHeader().setVisible(False)
        self.hex_table.verticalHeader().setDefaultSectionSize(25)
        self.hex_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.hex_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.hex_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hex_table.setShowGrid(False)
        self.hex_table.setWordWrap(False)
        hh = self.hex_table.horizontalHeader()
        for col_idx, col_w in ((0, 44), (1, 102), (2, 114), (3, 62), (4, 54), (5, 52)):
            hh.setSectionResizeMode(col_idx, QtWidgets.QHeaderView.ResizeMode.Fixed)
            self.hex_table.setColumnWidth(col_idx, col_w)
        hh.setSectionResizeMode(6, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.hex_table.itemSelectionChanged.connect(self._on_hex_selected)
        tbl_lay.addWidget(self.hex_table, stretch=1)
        lay.addWidget(tbl_panel, stretch=1)

        self._hex_dissector = HexDissectorWidget(self.assets)
        lay.addWidget(self._hex_dissector)

        self._tab_stack.addWidget(tab)

    # ------------------------------------------------------------------
    # Подключение и сетевые обработчики (100% реальный протокол ZPDA v1)
    # ------------------------------------------------------------------
    def _connect_to_server(
        self, host: str, port: int, callsign: str, faction: int
    ) -> None:
        self.client = ZPDAClient(
            host=host,
            port=port,
            timeout=8.0,
            on_event=lambda f: self.signals.event_received.emit(f),
            on_disconnect=lambda e: self.signals.disconnected.emit(str(e)),
        )
        try:
            self.client.connect()
            resp, rtt = self.client.auth(callsign, faction, self.pos_x, self.pos_y)
            if resp.status != Status.OK:
                msg = resp.payload.decode("utf-8", errors="replace")
                raise ConnectionError(f"{resp.status_name()}: {msg}")
            snap = json.loads(resp.payload.decode("utf-8"))
            self._apply_snapshot(snap)
            self._led_strip.net_online = True
            self._led_strip.update()

            cy = self.args.center_y if self.args.center_y >= 0 else self.pos_y
            self.map_widget.self_callsign = self.callsign
            self.map_widget.self_x = self.pos_x
            self.map_widget.self_y = self.pos_y
            QtCore.QTimer.singleShot(
                40, lambda: self.map_widget.center_on(self.pos_x, cy)
            )

            self._append_chat_event(
                channel="global",
                kind="sys",
                msg_type="sys",
                author="СИСТЕМА ЗОНЫ",
                faction=4,
                sector="Связь",
                text=f"Соединение ZPDA v1 установлено ({host}:{port}, RTT={rtt:.2f} мс).",
            )
            self._ui_refresh_hex()
            if getattr(self.args, "auto_preview", False) and self.files:
                self._trigger_auto_preview()
        except Exception as exc:
            if self.client:
                self.client.close()
                self.client = None
            self._led_strip.net_online = False
            self._led_strip.update()
            QtWidgets.QMessageBox.critical(self, "Ошибка подключения КПК", str(exc))
            self._screen_stack.setCurrentIndex(0)

    def _on_network_disconnect(self, reason: str) -> None:
        self._led_strip.net_online = False
        self._led_strip.update()
        self._sig_bat.online = False
        self._sig_bat.update()
        self._append_chat_event(
            channel="global",
            kind="msg",
            msg_type="sos",
            author="СИСТЕМА ЗОНЫ",
            faction=2,
            sector="Обрыв",
            text=f"Связь с узлом потеряна: {reason}",
        )

    def _handle_server_event(self, frame: Frame) -> None:
        self._tx_blink_until = time.monotonic() + 0.35
        op = Opcode(frame.opcode)
        meta = json.loads(frame.meta.decode("utf-8")) if frame.meta else {}

        if op == Opcode.AUTH:
            cs = meta.get("callsign", "")
            if cs:
                self.stalkers[cs] = meta
                self._refresh_contacts()
                self.map_widget.stalkers = dict(self.stalkers)
                self.map_widget.update()
                ts = datetime.now().strftime("%H:%M:%S")
                sec_name = meta.get("sector_name", "Зона")
                self._append_chat_event(
                    channel="global",
                    kind="sys",
                    msg_type="sys",
                    author="РАДИОЭФИР",
                    faction=meta.get("faction", 1),
                    sector=sec_name,
                    text=f"РАДИОЭФИР [{sec_name}] · {ts} — КПК сталкера «{cs}» вошёл в сеть.",
                )
        elif op == Opcode.LOGOUT:
            cs = meta.get("callsign", "")
            if cs and cs in self.stalkers:
                self.stalkers.pop(cs, None)
                self._refresh_contacts()
                self.map_widget.stalkers = dict(self.stalkers)
                self.map_widget.update()
        elif op == Opcode.POS_UPDATE:
            cs = meta.get("callsign", "")
            if cs:
                self.stalkers[cs] = meta
                self._refresh_contacts()
                self.map_widget.stalkers = dict(self.stalkers)
                self.map_widget.update()
        elif op == Opcode.CHAT_SEND:
            who = meta.get("sender", "?")
            fac = int(meta.get("faction", 1))
            sec = meta.get("sector_name", "Зона")
            text = frame.payload.decode("utf-8", errors="replace")
            if frame.channel_id == CHANNEL_PRIVATE:
                ch_key = "dm"
                msg_type = "pm"
                sec_lbl = f"ЛС → {meta.get('target', '')}"
            elif frame.channel_id in FACTIONS:
                ch_key = "faction"
                msg_type = "normal"
                sec_lbl = FACTIONS[frame.channel_id]["name"]
            else:
                ch_key = "global"
                msg_type = "normal"
                sec_lbl = sec
            self._append_chat_event(
                channel=ch_key,
                kind="msg",
                msg_type=msg_type,
                author=who,
                author_key=who,
                faction=fac,
                sector=sec_lbl,
                text=text,
            )
        elif op == Opcode.SOS_BEACON:
            mid = int(meta.get("marker_id", 0))
            if mid:
                self.markers[mid] = meta
                self._marker_max_ttl[mid] = max(int(meta.get("ttl", 120)), self._marker_max_ttl.get(mid, 1))
                self._selected_marker_id = mid
                self.map_widget.selected_marker_id = mid
                self._refresh_markers()
            author = meta.get("author", "?")
            text = frame.payload.decode("utf-8", errors="replace")
            self._append_chat_event(
                channel="global",
                kind="msg",
                msg_type="sos",
                author=f"SOS: {author}",
                author_key=author,
                faction=int(meta.get("faction", 1)),
                sector=f"{meta.get('sector_name', 'Зона')} ({frame.coord_x}, {frame.coord_y})",
                text=f"ЭКСТРЕННЫЙ МАЯК #{mid}: {text}",
            )
        elif op == Opcode.SOS_RESPOND:
            mid = int(meta.get("marker_id", 0))
            if mid:
                self.markers[mid] = meta
                self._refresh_markers()
            resp_name = meta.get("responder", "Сталкер")
            resp_fac = int(self.stalkers.get(resp_name, {}).get("faction", 1))
            text = frame.payload.decode("utf-8", errors="replace")
            self._append_chat_event(
                channel="global",
                kind="msg",
                msg_type="ack",
                author=f"ОТКЛИК SOS · {resp_name}",
                author_key=resp_name,
                faction=resp_fac,
                sector=meta.get("sector_name", "Зона"),
                text=text,
            )
        elif op == Opcode.MARKER_ADD:
            mid = int(meta.get("marker_id", 0))
            if mid:
                self.markers[mid] = meta
                self._marker_max_ttl[mid] = max(int(meta.get("ttl", 300)), self._marker_max_ttl.get(mid, 1))
                self._refresh_markers()
        elif op == Opcode.MARKER_DEL:
            mid = int(meta.get("marker_id", 0))
            if mid in self.markers:
                self.markers.pop(mid, None)
                self._refresh_markers()
        elif op == Opcode.FILE_UPLOAD:
            if meta:
                fid_val = meta.get("file_id")
                self.files = [f for f in self.files if f.get("file_id") != fid_val]
                self.files.append(meta)
                self._refresh_files_table()
                author = str(meta.get("author", "?"))
                sender_fac = int(self.stalkers.get(author, {}).get("faction", 1))
                self._append_chat_event(
                    channel="global",
                    kind="msg",
                    msg_type="file",
                    author=author,
                    author_key=author,
                    faction=sender_fac,
                    sector="Передача",
                    text="Загрузил носитель в реестр сети.",
                    file_id=int(fid_val or 0),
                    file_name=str(meta.get("filename", "")),
                    file_size=f"{meta.get('size', 0)} Б",
                )
                if getattr(self.args, "auto_preview", False) and not self._auto_preview_done:
                    self._trigger_auto_preview()
        self._refresh_hex_table()

    def _apply_snapshot(self, snap: dict) -> None:
        self.stalkers = {s["callsign"]: s for s in snap.get("stalkers", [])}
        self.markers = {}
        for m in snap.get("markers", []):
            mid = int(m["marker_id"])
            self.markers[mid] = m
            self._marker_max_ttl[mid] = max(int(m.get("ttl", 300)), self._marker_max_ttl.get(mid, 1))
        self.files = list(snap.get("files", []))
        self.map_widget.stalkers = dict(self.stalkers)
        self._refresh_contacts()
        self._refresh_markers()
        self._refresh_files_table()

    def _on_tick(self) -> None:
        self.map_widget.pulse_step = (self.map_widget.pulse_step + 1) % 8
        self.map_widget.update()
        now = time.monotonic()
        if now - self._last_ttl_tick >= 1.0:
            self._last_ttl_tick = now
            for mid, m in list(self.markers.items()):
                ttl = int(m.get("ttl", 0))
                if ttl > 1:
                    m["ttl"] = ttl - 1
                    rw = self._marker_widgets.get(mid)
                    if rw is not None:
                        rw.update_ttl(m["ttl"])
        self._refresh_header_info()

    def _refresh_header_info(self) -> None:
        if not hasattr(self, "_hdr_me"):
            return
        fname = FACTIONS.get(self.faction, FACTIONS[1])["name"]
        self._hdr_patch.setPixmap(self.assets.patches_xs.get(self.faction, QtGui.QPixmap()))
        self._hdr_me.setText(self.callsign)
        self._hdr_fac.setText(f"[{fname}]")

        online = bool(self.client and self.client.connected)
        rtt = self.client.last_rtt_ms if self.client else 0.0
        self._sig_bat.online = online
        self._sig_bat.update()
        self._lbl_rtt.setText(f"{rtt:.2f} мс")
        self._lbl_clock.setText(datetime.now().strftime("%H:%M"))

        sos_cnt = sum(1 for m in self.markers.values() if m.get("kind") == "sos")
        self._led_strip.net_online = online
        self._led_strip.tx_active = time.monotonic() < self._tx_blink_until
        self._led_strip.sos_count = sos_cnt
        self._led_strip.sos_phase = (self._led_strip.sos_phase + 1) % 4
        self._led_strip.update()

        sos_on = sos_cnt > 0
        if bool(self._hw_sos.property("sosActive")) != sos_on:
            self._hw_sos.setProperty("sosActive", sos_on)
            self._hw_sos.style().unpolish(self._hw_sos)
            self._hw_sos.style().polish(self._hw_sos)

    # ------------------------------------------------------------------
    # F1: Карта, SOS и список меток
    # ------------------------------------------------------------------
    def _on_dpad_pan(self, dx: int, dy: int) -> None:
        self.select_tab_index(0)
        self.map_widget.pan_by(dx, dy)

    def _on_dpad_center(self) -> None:
        self.select_tab_index(0)
        self.map_widget.center_on(self.pos_x, self.pos_y)
        self._lcd.toast.show_message(f"КАРТА ЦЕНТРИРОВАНА НА {self.callsign.upper()}")

    def _on_map_click(self, x: int, y: int) -> None:
        if not self.client:
            return
        self.pos_x, self.pos_y = x, y
        self.map_widget.self_x, self.map_widget.self_y = x, y
        if self.callsign in self.stalkers:
            self.stalkers[self.callsign]["x"] = x
            self.stalkers[self.callsign]["y"] = y
            sec = sector_for_coords(x, y)
            self.stalkers[self.callsign]["sector"] = sec
            self.stalkers[self.callsign]["sector_name"] = SECTORS[sec]
            self.map_widget.stalkers = dict(self.stalkers)
        self.map_widget.update()
        try:
            self.client.update_pos(x, y)
            self._tx_blink_until = time.monotonic() + 0.25
            self._refresh_contacts()
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка сети", str(exc))

    def _on_map_marker_pick(self, mid: int) -> None:
        self._selected_marker_id = mid
        for wid_mid, rw in self._marker_widgets.items():
            rw.set_selected(wid_mid == mid)
        self._refresh_sos_card()

    def _on_marker_card_clicked(self, mid: int) -> None:
        self._selected_marker_id = mid
        m = self.markers.get(mid)
        if m:
            self.map_widget.selected_marker_id = mid
            self.map_widget.focus_point = (int(m["x"]), int(m["y"]))
            self.map_widget.center_on(int(m["x"]), int(m["y"]))
        for wid_mid, rw in self._marker_widgets.items():
            rw.set_selected(wid_mid == mid)
        self._refresh_sos_card()

    def _refresh_markers(self) -> None:
        self.map_widget.markers = dict(self.markers)
        self.map_widget.update()

        while self._markers_vbox.count() > 1:
            it = self._markers_vbox.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        self._marker_widgets.clear()

        ordered = sorted(self.markers.values(), key=lambda v: int(v["marker_id"]))
        n = len(ordered)
        word = "МЕТКА" if n % 10 == 1 and n % 100 != 11 else ("МЕТКИ" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "МЕТОК")
        self._markers_cnt_lbl.setText(f"{n} {word}")

        if self._selected_marker_id not in self.markers and ordered:
            sos_first = next((m for m in ordered if m.get("kind") == "sos"), ordered[0])
            self._selected_marker_id = int(sos_first["marker_id"])

        for m in ordered:
            mid = int(m["marker_id"])
            max_ttl = max(int(m.get("ttl", 1)), self._marker_max_ttl.get(mid, 1))
            self._marker_max_ttl[mid] = max_ttl
            rw = MarkerRowWidget(m, max_ttl, self.assets, selected=(mid == self._selected_marker_id))
            rw.clicked.connect(self._on_marker_card_clicked)
            self._marker_widgets[mid] = rw
            self._markers_vbox.insertWidget(max(0, self._markers_vbox.count() - 1), rw)

        self._refresh_sos_card()

    def _refresh_sos_card(self) -> None:
        target = None
        if self._selected_marker_id in self.markers:
            target = self.markers[self._selected_marker_id]
        else:
            target = next((m for m in self.markers.values() if m.get("kind") == "sos"), None)
        if target is None and self.markers:
            target = next(iter(self.markers.values()))

        if target is None:
            self._sos_card.setStyleSheet(
                f"QFrame#SosCard {{ background: {C_PANEL_2}; border: 1px solid {C_LINE}; border-left: 2px solid {C_LINE}; }}"
            )
            self._sc_av.setStyleSheet(f"background: {C_SCR}; border: 1px solid {C_LINE}; border-radius: 2px;")
            self._sc_av.setPixmap(self.assets.get_avatar(self.callsign, self.faction, "sq34"))
            self._sc_title.setText("Активных меток и SOS нет")
            self._sc_title.setStyleSheet(f"color: {C_TX}; font-weight: bold; font-size: 12px; border: none;")
            self._sc_sub.setText("Радиоэфир спокоен.")
            self._sc_body.setText("Нажмите ЛКМ по карте для передачи координат.")
            self._sc_ack.hide()
            self._sc_btn_resp.setEnabled(False)
            self._sc_btn_resp.setText("ОТКЛИКНУТЬСЯ НА SOS")
            return

        fid = int(target.get("faction", 1))
        author = str(target.get("author", ""))
        fcol = FACTION_FRAME_COLORS.get(fid, C_LINE)
        self._sc_av.setStyleSheet(f"background: {C_SCR}; border: 1px solid {fcol}; border-radius: 2px;")
        self._sc_av.setPixmap(self.assets.get_avatar(author, fid, "sq34"))

        is_sos = target.get("kind") == "sos"
        if is_sos:
            self._sos_card.setStyleSheet(
                f"QFrame#SosCard {{ background: {C_RED_BG}; border: 1px solid #52231a; border-left: 2px solid {C_RED}; }}"
            )
            self._sc_title.setText(f"SOS #{target['marker_id']} — {author}")
            self._sc_title.setStyleSheet("color: #e5a398; font-weight: bold; font-size: 12px; border: none;")
        else:
            self._sos_card.setStyleSheet(
                f"QFrame#SosCard {{ background: {C_PANEL_2}; border: 1px solid {C_LINE}; border-left: 2px solid {C_ACC_DIM}; }}"
            )
            k_ru = MARKER_KINDS.get(target.get("kind", ""), "Метка")
            self._sc_title.setText(f"{k_ru} #{target['marker_id']} — {author}")
            self._sc_title.setStyleSheet(f"color: {C_ACC}; font-weight: bold; font-size: 12px; border: none;")

        self._sc_sub.setText(
            f"{target['sector_name']} ({target['x']}, {target['y']}) · TTL {target.get('ttl', 0)}с"
        )
        self._sc_body.setText(str(target.get("title", "")))
        responders = target.get("responders") or []
        if responders:
            self._sc_ack.setText(f"Откликнулись: {', '.join(responders)}")
            self._sc_ack.show()
        else:
            self._sc_ack.hide()

        already = self.callsign in responders
        self._sc_btn_resp.setEnabled(is_sos and not already)
        self._sc_btn_resp.setText("ОТКЛИК ОТПРАВЛЕН" if (is_sos and already) else "ОТКЛИКНУТЬСЯ НА SOS")

    def _ui_send_sos(self) -> None:
        if not self.client:
            return
        msg, ok = QtWidgets.QInputDialog.getText(
            self,
            "Экстренный сигнал SOS",
            "Укажите причину сигнала бедствия:",
            text="Зажаты мутантами, нужна помощь!",
        )
        if not ok or not msg.strip():
            return
        try:
            self.client.send_sos(msg.strip(), self.pos_x, self.pos_y, ttl=120)
            self._tx_blink_until = time.monotonic() + 0.35
            self._lcd.toast.show_message("АВАРИЙНЫЙ МАЯК SOS ПЕРЕДАН В ЭФИР")
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка SOS", str(exc))

    def _ui_add_marker(self) -> None:
        if not self.client:
            return
        dlg = AddMarkerDialog(self.assets, self)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        kind, title = dlg.result_values()
        if not title:
            return
        try:
            self.client.add_marker(kind, title, self.pos_x, self.pos_y, ttl=300)
            self._tx_blink_until = time.monotonic() + 0.3
            self._lcd.toast.show_message(f"МЕТКА «{title.upper()}» ДОБАВЛЕНА")
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка метки", str(exc))

    def _ui_respond_sos(self) -> None:
        if not self.client:
            return
        mid = self._selected_marker_id
        if mid is None or mid not in self.markers or self.markers[mid].get("kind") != "sos":
            mid = next((int(m["marker_id"]) for m in self.markers.values() if m.get("kind") == "sos"), None)
        if mid is None:
            self._lcd.toast.show_message("НЕТ АКТИВНЫХ МАЯКОВ SOS")
            return
        try:
            self.client.respond_sos(mid)
            self._lcd.toast.show_message(f"ОТКЛИК НА SOS #{mid} ПЕРЕДАН В ЭФИР")
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка", str(exc))

    # ------------------------------------------------------------------
    # F2: Сталкерская сеть
    # ------------------------------------------------------------------
    def _on_chat_mode_changed(self) -> None:
        btn = self._ch_group.checkedButton()
        mode = int(btn.property("ch_mode")) if btn else 0
        key = str(btn.property("ch_key")) if btn else "global"
        self._active_chat_channel = key
        self._pm_cb.setEnabled(mode == 2)
        self._unread[key] = 0
        self._sync_unread_badges()
        self._update_composer_prefix()
        self._render_chat_feed()

    def _update_composer_prefix(self) -> None:
        if self._active_chat_channel == "global":
            self._composer_prefix.setText("[ОБЩИЙ] >")
        elif self._active_chat_channel == "faction":
            fname = FACTIONS.get(self.faction, FACTIONS[1])["name"].upper()
            self._composer_prefix.setText(f"[{fname}] >")
        else:
            target = self._pm_cb.currentText().strip() or "—"
            self._composer_prefix.setText(f"[ЛС: {target}] >")

    def _sync_unread_badges(self) -> None:
        total = sum(self._unread.values())
        self._nav_buttons[1].set_badge(total if self._tab_stack.currentIndex() != 1 else 0)
        for key, btn in self._ch_btns.items():
            base = str(btn.property("base_title"))
            cnt = self._unread.get(key, 0)
            btn.setText(f"{base} [{cnt}]" if cnt > 0 else base)

    def _ui_send_chat(self) -> None:
        if not self.client:
            return
        text = self._chat_input.text().strip()
        if not text:
            return
        btn = self._ch_group.checkedButton()
        mode = int(btn.property("ch_mode")) if btn else 0
        target = ""
        if mode == 1:
            ch_id = self.faction
        elif mode == 2:
            ch_id = CHANNEL_PRIVATE
            target = self._pm_cb.currentText().strip()
            if not target:
                self._lcd.toast.show_message("ВЫБЕРИТЕ ПОЛУЧАТЕЛЯ ЛС")
                return
        else:
            ch_id = CHANNEL_GLOBAL

        try:
            r, _ = self.client.send_chat(text, channel_id=ch_id, target=target)
            if r.status != Status.OK:
                QtWidgets.QMessageBox.warning(
                    self, "Ошибка", r.payload.decode("utf-8", errors="replace")
                )
            else:
                self._chat_input.clear()
            self._tx_blink_until = time.monotonic() + 0.25
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка чата", str(exc))

    def _append_chat_event(
        self,
        channel: str,
        kind: str,
        msg_type: str,
        author: str,
        faction: int,
        sector: str,
        text: str,
        author_key: str = "",
        file_id: int = 0,
        file_name: str = "",
        file_size: str = "",
    ) -> None:
        entry = {
            "kind": kind,
            "type": msg_type,
            "author": author,
            "author_key": author_key or author,
            "faction": faction,
            "sector": sector,
            "time": datetime.now().strftime("%H:%M:%S"),
            "text": text,
            "file_id": file_id,
            "file_name": file_name,
            "file_size": file_size,
        }
        self._chat_messages.setdefault(channel, []).append(entry)
        on_chat = self._tab_stack.currentIndex() == 1 and self._active_chat_channel == channel
        if not on_chat and kind != "sys":
            self._unread[channel] = self._unread.get(channel, 0) + 1
            self._sync_unread_badges()
        if self._active_chat_channel == channel:
            self._render_chat_feed()

    def _render_chat_feed(self) -> None:
        while self._chat_layout.count() > 1:
            it = self._chat_layout.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()

        entries = self._chat_messages.get(self._active_chat_channel, [])
        prev_author: str | None = None
        mono = self.assets.mono_font

        for item in entries:
            if item["kind"] == "sys":
                prev_author = None
                sys_lbl = QtWidgets.QLabel(item["text"])
                sys_lbl.setWordWrap(True)
                sys_lbl.setStyleSheet(
                    f"color: {C_TX_3}; font-family: '{mono}'; font-size: 10px; "
                    f"padding: 3px 8px; border-left: 2px solid {C_LINE}; background: transparent;"
                )
                self._chat_layout.insertWidget(max(0, self._chat_layout.count() - 1), sys_lbl)
                continue

            grouped = prev_author == item["author"] and item["type"] == "normal"
            prev_author = item["author"]

            row = QtWidgets.QFrame()
            row.setObjectName("ChatRow")
            mtype = item["type"]
            if mtype == "sos":
                row_style = f"background: {C_RED_BG}; border-left: 2px solid {C_RED};"
                author_col = "#e59d91"
            elif mtype == "ack":
                row_style = f"background: #1b1912; border-left: 2px solid {C_ACC};"
                author_col = C_ACC
            elif mtype == "file":
                row_style = f"background: transparent; border-left: 2px solid {C_INFO};"
                author_col = C_TX
            elif mtype == "pm":
                row_style = f"background: transparent; border-left: 2px solid {C_INFO};"
                author_col = C_INFO
            else:
                border_top = f"border-top: 1px dashed {C_LINE_SOFT};" if grouped else ""
                row_style = f"background: transparent; border-left: 2px solid transparent; {border_top}"
                author_col = C_ACC if item["author"] == self.callsign else C_TX

            row.setStyleSheet(f"QFrame#ChatRow {{ {row_style} }}")

            hl = QtWidgets.QHBoxLayout(row)
            hl.setContentsMargins(7, 2 if grouped else 5, 8, 2 if grouped else 5)
            hl.setSpacing(8)

            av_holder = QtWidgets.QLabel()
            av_holder.setFixedSize(36, 1 if grouped else 36)
            if not grouped:
                fcol = FACTION_FRAME_COLORS.get(int(item["faction"]), C_LINE)
                av_holder.setStyleSheet(
                    f"background: {C_SCR}; border: 1px solid {fcol}; border-radius: 2px;"
                )
                av_holder.setPixmap(self.assets.get_avatar(item["author_key"], int(item["faction"]), "sq36"))
            else:
                av_holder.setStyleSheet("border: none; background: transparent;")
            hl.addWidget(av_holder, alignment=QtCore.Qt.AlignmentFlag.AlignTop)

            col = QtWidgets.QVBoxLayout()
            col.setSpacing(2)
            if not grouped:
                hd = QtWidgets.QHBoxLayout()
                hd.setSpacing(6)
                a_lbl = QtWidgets.QLabel(item["author"])
                a_lbl.setStyleSheet(f"color: {author_col}; font-weight: bold; font-size: 13px; border: none;")
                s_lbl = QtWidgets.QLabel(f"[{item['sector']}]")
                s_lbl.setStyleSheet(f"color: {C_TX_2}; font-size: 11px; border: none;")
                t_lbl = QtWidgets.QLabel(item["time"])
                t_lbl.setStyleSheet(f"color: {C_TX_3}; font-family: '{mono}'; font-size: 10px; border: none;")
                hd.addWidget(a_lbl)
                hd.addWidget(s_lbl)
                hd.addStretch(1)
                hd.addWidget(t_lbl)
                col.addLayout(hd)

            msg_lbl = QtWidgets.QLabel(item["text"])
            msg_lbl.setWordWrap(True)
            msg_lbl.setStyleSheet(f"color: {C_TX}; font-size: 13px; border: none;")
            col.addWidget(msg_lbl)

            if item.get("file_name"):
                chip = QtWidgets.QPushButton(f"  {item['file_name']} ({item['file_size']})")
                chip.setIcon(QtGui.QIcon(self.assets.make_file_type_icon(item["file_name"], 12)))
                chip.setIconSize(QtCore.QSize(12, 12))
                chip.setStyleSheet(
                    f"QPushButton {{ background: {C_PANEL}; border: 1px solid {C_LINE}; border-radius: 2px; "
                    f"color: {C_ACC}; font-family: '{mono}'; font-size: 10.5px; padding: 2px 7px; min-height: 18px; }}"
                    f"QPushButton:hover {{ border-color: {C_ACC_DIM}; background: {C_ACC_BG}; }}"
                )
                fid_target = int(item.get("file_id", 0))
                chip.clicked.connect(lambda _=False, fid=fid_target: self._open_file_from_chat(fid))
                col.addWidget(chip, alignment=QtCore.Qt.AlignmentFlag.AlignLeft)

            hl.addLayout(col, stretch=1)
            self._chat_layout.insertWidget(max(0, self._chat_layout.count() - 1), row)

        QtCore.QTimer.singleShot(
            20,
            lambda: self._chat_scroll.verticalScrollBar().setValue(
                self._chat_scroll.verticalScrollBar().maximum()
            ),
        )

    def _open_file_from_chat(self, file_id: int) -> None:
        self.select_tab_index(3)
        for r in range(self.files_table.rowCount()):
            it = self.files_table.item(r, 0)
            if it and it.text() == str(file_id):
                self.files_table.selectRow(r)
                self._ui_preview_file()
                return

    # ------------------------------------------------------------------
    # F3: Контакты (таблица слева + досье справа)
    # ------------------------------------------------------------------
    def _refresh_contacts(self) -> None:
        if hasattr(self, "_pm_cb"):
            cur = self._pm_cb.currentText()
            others = [s for s in sorted(self.stalkers) if s != self.callsign]
            self._pm_cb.blockSignals(True)
            self._pm_cb.clear()
            self._pm_cb.addItems(others)
            if cur in others:
                self._pm_cb.setCurrentText(cur)
            self._pm_cb.blockSignals(False)
            self._update_composer_prefix()

        self._render_contacts_table()

    def _render_contacts_table(self) -> None:
        q = self._contacts_filter.text().strip().lower() if hasattr(self, "_contacts_filter") else ""
        items = sorted(self.stalkers.values(), key=lambda s: s["callsign"])
        self._contacts_sub_lbl.setText(f"{len(items)} В СЕТИ")

        filtered = [
            s
            for s in items
            if not q
            or q in s["callsign"].lower()
            or q in str(s.get("faction_name", "")).lower()
            or q in str(s.get("sector_name", "")).lower()
        ]

        if not self._selected_contact or self._selected_contact not in {s["callsign"] for s in filtered}:
            non_self = next((s["callsign"] for s in filtered if s["callsign"] != self.callsign), None)
            self._selected_contact = non_self or (filtered[0]["callsign"] if filtered else "")

        self.contacts_table.blockSignals(True)
        self.contacts_table.setRowCount(0)
        sel_row = -1
        mfont = QtGui.QFont(self.assets.mono_font, 9)

        for idx, st in enumerate(filtered):
            r = self.contacts_table.rowCount()
            self.contacts_table.insertRow(r)
            cs = st["callsign"]
            if cs == self._selected_contact:
                sel_row = r

            c0 = QtWidgets.QTableWidgetItem(cs)
            c0.setData(ROLE_ONLINE_DOT, True)
            c1 = QtWidgets.QTableWidgetItem(str(st.get("faction_name", "—")))
            c1.setForeground(QtGui.QColor(C_TX_2))
            c2 = QtWidgets.QTableWidgetItem(str(st.get("sector_name", "—")))
            c3 = QtWidgets.QTableWidgetItem("В сети")
            c3.setForeground(QtGui.QColor(C_OK))
            c4 = QtWidgets.QTableWidgetItem(f"{st.get('x', 0)}, {st.get('y', 0)}")
            c4.setFont(mfont)
            c4.setForeground(QtGui.QColor(C_TX_2))

            for c_idx, it in enumerate((c0, c1, c2, c3, c4)):
                self.contacts_table.setItem(r, c_idx, it)

        if sel_row >= 0:
            self.contacts_table.selectRow(sel_row)
        self.contacts_table.blockSignals(False)
        self._render_contact_detail()

    def _on_contact_row_selected(self) -> None:
        row = self.contacts_table.currentRow()
        if row >= 0:
            it = self.contacts_table.item(row, 0)
            if it:
                self._selected_contact = it.text()
                self._render_contact_detail()

    def _render_contact_detail(self) -> None:
        st = self.stalkers.get(self._selected_contact)
        if st is None and self.stalkers:
            st = next(iter(self.stalkers.values()))
        if st is None:
            self._contact_id_lbl.setText("ID #—")
            self._cd_name.setText("Нет контактов")
            return

        cs = str(st["callsign"])
        fid = int(st.get("faction", 1))
        idx_num = sorted(self.stalkers).index(cs) + 1 if cs in self.stalkers else 1
        fcol = FACTION_FRAME_COLORS.get(fid, C_LINE)

        self._contact_id_lbl.setText(f"ID #{idx_num:02d}")
        self._cd_av.setStyleSheet(f"background: {C_SCR}; border: 1px solid {fcol}; border-radius: 2px;")
        self._cd_av.setPixmap(self.assets.get_avatar(cs, fid, "sq44"))
        self._cd_name.setText(cs)
        self._cd_fac.setText(str(st.get("faction_name", "Одиночки")))
        self._cd_patch.setPixmap(self.assets.patches_md.get(fid, self.assets.patches_md[1]))

        self._cd_kv["status"].setText("В СЕТИ (ZPDA)")
        self._cd_kv["status"].setStyleSheet(
            f"color: {C_OK}; font-family: '{self.assets.mono_font}'; font-size: 11px;"
        )
        self._cd_kv["sector"].setText(str(st.get("sector_name", "Зона")))
        self._cd_kv["coords"].setText(f"X={st.get('x', 0)} Y={st.get('y', 0)}")
        self._cd_kv["node"].setText("A-LIFE [NPC]" if st.get("is_npc") else "КПК Сталкера")

        status_txt = st.get("status_text", "Устойчивый приём ретранслятора")
        self._cd_note.setText(
            f"Сталкер «{cs}» ({st.get('faction_name', '')}), сектор {st.get('sector_name', '')}. {status_txt}."
        )
        can_pm = cs != self.callsign and not st.get("is_npc")
        self._cd_btn_pm.setEnabled(can_pm)

    def _on_dossier_pm(self) -> None:
        if self._selected_contact and self._selected_contact != self.callsign:
            self._jump_to_pm(self._selected_contact)

    def _on_dossier_map(self) -> None:
        st = self.stalkers.get(self._selected_contact)
        if not st:
            return
        x, y = int(st.get("x", 500)), int(st.get("y", 500))
        self.select_tab_index(0)
        self.map_widget.focus_point = (x, y)
        self.map_widget.center_on(x, y)
        self._lcd.toast.show_message(
            f"ФОКУС КАРТЫ: {st['callsign'].upper()} ({str(st.get('sector_name', '')).upper()})"
        )

    def _jump_to_pm(self, target: str) -> None:
        for b in self._ch_group.buttons():
            if int(b.property("ch_mode")) == 2:
                b.setChecked(True)
        self._active_chat_channel = "dm"
        self._pm_cb.setEnabled(True)
        self._pm_cb.setCurrentText(target)
        self._update_composer_prefix()
        self._render_chat_feed()
        self.select_tab("chat")
        self._chat_input.setFocus()

    def _ui_refresh_world(self) -> None:
        if not self.client:
            return
        try:
            snap, _, _ = self.client.get_world_snapshot()
            self._apply_snapshot(snap)
            self._refresh_hex_table()
            self._lcd.toast.show_message("СПИСОК КОНТАКТОВ И КАРТА ОБНОВЛЕНЫ")
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка", str(exc))

    # ------------------------------------------------------------------
    # F4: Носители (файлы, drag & drop, предпросмотр, SHA-256)
    # ------------------------------------------------------------------
    def _ui_upload_file(self) -> None:
        if not self.client:
            return
        fpath, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Выберите носитель / документ", str(ASSETS_DIR)
        )
        if fpath:
            self._upload_file_path(fpath)

    def _upload_file_path(self, fpath: str) -> None:
        if not self.client:
            return
        p = Path(fpath)
        data = p.read_bytes()
        try:
            r, rtt = self.client.upload_file(p.name, data, ttl=600)
            if r.status == Status.OK:
                sha = hashlib.sha256(data).hexdigest()[:20]
                self._file_pv_sha.setText("[SHA-256 ✓ ОТПРАВЛЕН]")
                self._file_pv_hash_line.setText(f"{sha}... · {rtt:.2f} мс")
                self._lcd.toast.show_message(f"НОСИТЕЛЬ «{p.name.upper()}» ЗАГРУЖЕН ({len(data)} Б)")
                self._refresh_hex_table()
            else:
                QtWidgets.QMessageBox.warning(self, "Ошибка", r.status_name())
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка сети", str(exc))

    def _selected_file_id(self) -> int | None:
        row = self.files_table.currentRow()
        if row < 0:
            return None
        it = self.files_table.item(row, 0)
        return int(it.text()) if it else None

    def _on_file_row_selected(self) -> None:
        fid = self._selected_file_id()
        if fid is None:
            return
        self._selected_file_id_val = fid
        fmeta = next((f for f in self.files if int(f["file_id"]) == fid), None)
        if fmeta:
            self._file_pv_meta.setText(
                f"НОСИТЕЛЬ #{fid:02d} // {fmeta['filename']} // {fmeta['size']} Б"
            )
            self._file_pv_info.setText(
                f"ОТКУДА: {fmeta['author']} · РАЗМЕР: {fmeta['size']} Б · TTL: {fmeta.get('ttl', 0)}с"
            )
            self._file_pv_sha.setText("[ОЖИДАНИЕ ПРЕДПРОСМОТРА]")
            self._file_pv_hash_line.setText(f"{fmeta['sha256'][:36]}...")

    def _ui_download_file(self) -> None:
        if not self.client:
            return
        fid = self._selected_file_id()
        if fid is None:
            return
        try:
            resp, rtt = self.client.download_file(fid)
            if resp.status != Status.OK:
                QtWidgets.QMessageBox.warning(self, "Ошибка", resp.status_name())
                return
            meta = json.loads(resp.meta.decode("utf-8"))
            save_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Сохранить носитель", meta.get("filename", f"file_{fid}.bin")
            )
            if not save_path:
                return
            Path(save_path).write_bytes(resp.payload)
            sha = hashlib.sha256(resp.payload).hexdigest()
            ok = sha == meta.get("sha256", "")
            self._file_pv_sha.setText(
                "[SHA-256 ✓ ПОДТВЕРЖДЁН]" if ok else "[ОШИБКА ХЭША SHA-256]"
            )
            self._file_pv_hash_line.setText(f"{sha[:36]}... · {rtt:.2f} мс")
            self._lcd.toast.show_message("НОСИТЕЛЬ СОХРАНЁН НА ЛОКАЛЬНЫЙ ДИСК")
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка", str(exc))

    def _ui_preview_file(self) -> None:
        if not self.client:
            return
        fid = self._selected_file_id()
        if fid is None:
            return
        try:
            resp, rtt = self.client.download_file(fid)
            if resp.status != Status.OK:
                return
            meta = json.loads(resp.meta.decode("utf-8"))
            sha = hashlib.sha256(resp.payload).hexdigest()
            ok_sha = sha == meta.get("sha256", "")
            fname = str(meta.get("filename", "?"))
            self._file_pv_meta.setText(
                f"НОСИТЕЛЬ #{fid:02d} // {fname} // {len(resp.payload)} Б"
            )

            pm = QtGui.QPixmap()
            if pm.loadFromData(resp.payload):
                tw = 248 if self.compact else 284
                th = 174 if self.compact else 208
                scaled = pm.scaled(
                    tw, th, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
                self._file_pv_img.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                self._file_pv_img.setPixmap(scaled)
            elif self.assets.file_kind_for(fname) == "bin":
                lines = [f"HEXDUMP // {len(resp.payload)} Б (ПЕРВЫЕ 96 Б)"]
                chunk = resp.payload[:96]
                for off in range(0, len(chunk), 8):
                    hx = " ".join(f"{b:02X}" for b in chunk[off : off + 8])
                    lines.append(f"{off:04X}: {hx}")
                self._file_pv_img.setPixmap(QtGui.QPixmap())
                self._file_pv_img.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
                self._file_pv_img.setStyleSheet(
                    f"background: {C_SCR}; border: 1px solid {C_LINE}; color: {C_TX_2}; "
                    f"font-family: '{self.assets.mono_font}'; font-size: 10px; padding: 10px;"
                )
                self._file_pv_img.setText("\n".join(lines))
            else:
                txt = resp.payload[:600].decode("utf-8", errors="replace")
                self._file_pv_img.setPixmap(QtGui.QPixmap())
                self._file_pv_img.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
                self._file_pv_img.setStyleSheet(
                    f"background: {C_SCR}; border: 1px solid {C_LINE}; color: {C_TX}; "
                    f"font-family: '{self.assets.mono_font}'; font-size: 10.5px; padding: 10px;"
                )
                self._file_pv_img.setText(txt)

            self._file_pv_info.setText(
                f"ОТКУДА: {meta.get('author', '—')} · РАЗМЕР: {len(resp.payload)} Б · {rtt:.2f} мс"
            )
            self._file_pv_sha.setText(
                "[SHA-256 ✓ ПОДТВЕРЖДЁН]" if ok_sha else "[SHA-256 ✕ ОШИБКА]"
            )
            self._file_pv_sha.setStyleSheet(
                f"color: {C_OK if ok_sha else C_RED}; font-family: '{self.assets.mono_font}'; font-size: 10px; border: none;"
            )
            self._file_pv_hash_line.setText(f"{sha[:36]}...")
            self._refresh_hex_table()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "Ошибка", str(exc))

    def _trigger_auto_preview(self) -> None:
        if self.files_table.rowCount() > 0:
            self.files_table.selectRow(0)
            self._ui_preview_file()
            self._auto_preview_done = True

    def _refresh_files_table(self) -> None:
        self._files_cnt_lbl.setText(f"{len(self.files)} НОСИТЕЛЕЙ В СЕТИ")
        self.files_table.setRowCount(0)
        mfont = QtGui.QFont(self.assets.mono_font, 9)
        for f in self.files:
            r = self.files_table.rowCount()
            self.files_table.insertRow(r)
            ttl_s = f"{f['ttl']}с" if f.get("ttl") else "бесср."

            id_it = QtWidgets.QTableWidgetItem(str(f["file_id"]))
            id_it.setFont(mfont)
            id_it.setForeground(QtGui.QColor(C_TX_2))

            name_it = QtWidgets.QTableWidgetItem(f["filename"])
            ico = self.assets.make_file_type_icon(f["filename"], 14)
            if not ico.isNull():
                name_it.setIcon(QtGui.QIcon(ico))

            auth_it = QtWidgets.QTableWidgetItem(f["author"])
            size_it = QtWidgets.QTableWidgetItem(f"{f['size']} Б")
            size_it.setFont(mfont)

            sha_it = QtWidgets.QTableWidgetItem(f["sha256"][:20] + "...")
            sha_it.setFont(mfont)
            sha_it.setForeground(QtGui.QColor(C_ACC))

            ttl_it = QtWidgets.QTableWidgetItem(ttl_s)
            ttl_it.setFont(mfont)
            ttl_it.setForeground(QtGui.QColor(C_TX_2))

            for c_idx, it in enumerate((id_it, name_it, auth_it, size_it, sha_it, ttl_it)):
                self.files_table.setItem(r, c_idx, it)
        if self.files_table.rowCount() > 0 and self.files_table.currentRow() < 0:
            self.files_table.selectRow(0)

    # ------------------------------------------------------------------
    # F5: Инженерное меню и HEX-разбор ZPDA v1
    # ------------------------------------------------------------------
    def _ui_ping(self) -> None:
        if not self.client:
            return
        try:
            r, rtt = self.client.ping("PING_PDA")
            self._tx_blink_until = time.monotonic() + 0.25
            self._ui_refresh_hex()
            self._refresh_header_info()
            self._lcd.toast.show_message(f"PING ZPDA ({r.payload.decode(errors='ignore')}): {rtt:.2f} МС")
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "PING", str(exc))

    def _ui_refresh_hex(self) -> None:
        if self.client:
            try:
                st, _, rtt = self.client.get_stat()
                vals = [
                    (str(st["stalkers_online"]), C_TX),
                    (str(st["total_requests"]), C_TX),
                    (f"{st['bytes_in']} / {st['bytes_out']}", C_TX),
                    (str(st["sos_active"]), C_RED if int(st["sos_active"]) > 0 else C_OK),
                    (f"{st['uptime_sec']} с / {rtt:.2f} мс", C_TX),
                ]
                val_px = 13 if self.compact else 15
                for lbl, (val, col) in zip(self._stat_cells, vals):
                    lbl.setText(val)
                    lbl.setStyleSheet(
                        f"color: {col}; font-family: '{self.assets.mono_font}'; font-weight: bold; font-size: {val_px}px;"
                    )
            except OSError:
                pass
        self._refresh_hex_table()

    def _refresh_hex_table(self) -> None:
        if not hasattr(self, "hex_table") or not self.client:
            return
        entries = self.client.get_packet_log()
        self._packet_entries = entries
        self.hex_table.blockSignals(True)
        self.hex_table.setRowCount(0)
        pref_op = getattr(self.args, "select_op", "").upper()
        target_row = 0
        mfont = QtGui.QFont(self.assets.mono_font, 9)

        for idx, ent in enumerate(entries):
            r = self.hex_table.rowCount()
            self.hex_table.insertRow(r)
            f = ent.frame
            op_name = f.opcode_name()
            if pref_op and op_name == pref_op and ent.direction == "TX":
                target_row = r

            dir_it = QtWidgets.QTableWidgetItem(ent.direction)
            dir_it.setData(ROLE_DIR_BADGE, ent.direction)

            ts_it = QtWidgets.QTableWidgetItem(ent.timestamp)
            ts_it.setForeground(QtGui.QColor(C_TX_2))

            op_it = QtWidgets.QTableWidgetItem(op_name)
            st_it = QtWidgets.QTableWidgetItem(f.status_name())
            st_it.setForeground(QtGui.QColor(C_OK if f.status == Status.OK else C_RED))

            req_it = QtWidgets.QTableWidgetItem(str(f.req_id))
            len_it = QtWidgets.QTableWidgetItem(str(len(ent.raw)))
            hex_it = QtWidgets.QTableWidgetItem(format_hex_dump(ent.raw, 20))
            hex_it.setForeground(QtGui.QColor(C_TX_2))

            for c_idx, it in enumerate((dir_it, ts_it, op_it, st_it, req_it, len_it, hex_it)):
                it.setFont(mfont)
                self.hex_table.setItem(r, c_idx, it)
        if entries:
            self.hex_table.selectRow(target_row)
            self._hex_dissector.show_entry(entries[target_row])
        self.hex_table.blockSignals(False)

    def _on_hex_selected(self) -> None:
        row = self.hex_table.currentRow()
        if 0 <= row < len(self._packet_entries):
            self._hex_dissector.show_entry(self._packet_entries[row])

    def closeEvent(self, e: QtGui.QCloseEvent) -> None:
        if self.client and self.client.connected:
            try:
                self.client.logout()
            except OSError:
                pass
            self.client.close()
        super().closeEvent(e)


def main() -> None:
    parser = argparse.ArgumentParser(description="GUI КПК Зоны «Электроника-07» (ZPDA v1 / PySide6)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9191)
    parser.add_argument("--callsign", default="")
    parser.add_argument("--faction", type=int, default=1)
    parser.add_argument("--x", type=int, default=465)
    parser.add_argument("--y", type=int, default=540)
    parser.add_argument("--auto-connect", action="store_true")
    parser.add_argument("--tab", default="map")
    parser.add_argument("--auto-preview", action="store_true")
    parser.add_argument("--center-y", type=int, default=-1)
    parser.add_argument("--zoom", type=float, default=1.0)
    parser.add_argument("--select-op", default="")
    parser.add_argument("--slot", choices=("", "left", "right"), default="")
    parser.add_argument("--rect", default="", help="Прямоугольник окна x,y,w,h")
    parser.add_argument("--compact", action="store_true", help="Компактный режим для сетки 2x2")
    args = parser.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    assets = AssetStore()
    win = StalkerPDAWindow(args, assets)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
