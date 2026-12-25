"""Desktop Little Kitten — хионг, серый пушистый котёнок на вашем рабочем столе.

Требуется Python 3.10+.
Установка:  pip install PyQt6 sounddevice numpy
Запуск:     python little_kitten.py
Без реакции на микрофон: python little_kitten.py --no-audio
Порог громкости (RMS, по умолчанию 0.055): переменная окружения KITTEN_MIC_THRESHOLD.
"""

from __future__ import annotations

import configparser
import math
import os
import random
import struct
import sys
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import numpy as np
from PyQt6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

try:
    import sounddevice as sd
except Exception:
    sd = None


APP_NAME = "Desktop Little Kitten"
WIN_W, WIN_H = 840, 680
ORIGIN_X, ORIGIN_Y = 420, 630
SPRITE_NAMES = ("idle", "happy", "walk", "run", "sleep", "play", "mouse", "scared", "groom", "eat")
SPRITE_SIZES = {
    "idle": 480.0, "happy": 480.0, "walk": 415.0, "run": 335.0, "sleep": 360.0,
    "play": 435.0, "mouse": 130.0, "scared": 505.0, "groom": 480.0, "eat": 360.0,
}
MIC_THRESHOLD = float(os.environ.get("KITTEN_MIC_THRESHOLD", "0.055"))
SCARED_DURATION = 2.6
GROOM_DURATION = 2.0
EAT_DURATION = 4.8
PLAY_DURATION = 7.0
CHASE_MAX_TIME = 4.6
CHASE_COOLDOWN = 6.5
CAPTURE_DISTANCE = 86.0
NOTE_PHRASES = [
    "Мяу!",
    "кушать!",
    "Я котик по имени хионг!",
    "Где моя заводная мышка?",
    "Погладь меня курсором!",
]


def resource_path(*parts) -> Path:
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent
    return root.joinpath(*parts)


ASSETS_DIR = resource_path("assets")
SPRITE_DIR = ASSETS_DIR / "sprites"
TRAY_ICON_PATH = ASSETS_DIR / "icon.png"

MOD_DIR_NAME = "LittleKitten_Toys1.0"
MOD_GLOBAL_INI = "mods.ini"
MOD_LOCAL_INI = "mod.ini"


def app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    root = Path(__file__).resolve().parent
    dist = root / "dist"
    return dist if (dist / "Mods").is_dir() else root


def _ini_raw_value(path: Path, keys: set[str]) -> str | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        parser = None
    if parser is not None:
        for section in parser.sections():
            for key, value in parser.items(section):
                if key.strip().lower() in keys:
                    return value.strip()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith((";", "#", "[")):
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            if key.strip().strip('"').lower() in keys:
                return value.strip()
    return None


def _ini_truthy(value: str | None) -> bool:
    return str(value or "").strip().strip('"').lower() in ("1", "true", "yes", "on", "да", "вкл", "enabled")


def toys_mod_enabled() -> bool:
    base = app_base_dir() / "Mods"
    value = _ini_raw_value(base / MOD_GLOBAL_INI, {"toys", "littlekitten_toys1.0", "enabled"})
    if value is None:
        value = _ini_raw_value(base / MOD_DIR_NAME / MOD_LOCAL_INI, {"enabled", "toys"})
    if value is None:
        return True
    return _ini_truthy(value)


MEMES_DIR_NAME = "kittenMemes"


def memes_dir() -> Path:
    return app_base_dir() / "Mods" / MEMES_DIR_NAME


def memes_mod_settings() -> dict:
    """Настройки мода kittenMemes.

    Включение: [mods] Memes=1/0 в Mods/mods.ini, иначе [mod] enabled=1/0 в
    Mods/kittenMemes/mod.ini. Интервалы (в секундах) читаются из mod.ini,
    при отсутствии — значения по умолчанию.
    """
    base = app_base_dir() / "Mods"
    value = _ini_raw_value(base / MOD_GLOBAL_INI, {"memes", "kittenmemes", "littlekitten_memes"})
    if value is None:
        value = _ini_raw_value(base / MEMES_DIR_NAME / MOD_LOCAL_INI, {"enabled", "memes"})
    enabled = True if value is None else _ini_truthy(value)

    def setting(key: str, default: int, low: int, high: int) -> int:
        raw = _ini_raw_value(base / MEMES_DIR_NAME / MOD_LOCAL_INI, {key})
        if raw is None:
            raw = _ini_raw_value(base / MOD_GLOBAL_INI, {key})
        try:
            number = int(round(float(str(raw).strip().replace(",", "."))))
        except (TypeError, ValueError):
            number = default
        return max(low, min(high, number))

    interval_min = setting("interval_min", 90, 10, 3600)
    interval_max = setting("interval_max", 180, 10, 3600)
    if interval_max < interval_min:
        interval_max = interval_min
    return {
        "enabled": enabled,
        "first_delay": setting("first_delay", 30, 2, 3600),
        "interval_min": interval_min,
        "interval_max": interval_max,
        "show_seconds": setting("show_seconds", 14, 3, 300),
    }


class State(str, Enum):
    IDLE = "idle"
    WALK = "walk"
    CHASE = "chase"
    SLEEP = "sleep"
    PLAY = "play"
    SCARED = "scared"
    GROOM = "groom"
    EAT = "eat"


def clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    t = clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def ease_out_cubic(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return 1.0 - (1.0 - t) ** 3


def cubic_point(p0, p1, p2, p3, t: float):
    u = 1.0 - t
    return (
        u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
        u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1],
    )


def cubic_tangent(p0, p1, p2, p3, t: float):
    u = 1.0 - t
    return (
        3 * u * u * (p1[0] - p0[0]) + 6 * u * t * (p2[0] - p1[0]) + 3 * t * t * (p3[0] - p2[0]),
        3 * u * u * (p1[1] - p0[1]) + 6 * u * t * (p2[1] - p1[1]) + 3 * t * t * (p3[1] - p2[1]),
    )


def qcolor(color, alpha: int = 255) -> QColor:
    c = QColor(color)
    c.setAlpha(int(clamp(alpha, 0, 255)))
    return c


def qpen(color, width: float, alpha: int = 255) -> QPen:
    return QPen(
        qcolor(color, alpha),
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


def make_font(px: int, weight=QFont.Weight.DemiBold, family: str = "Segoe UI") -> QFont:
    font = QFont(family)
    font.setPixelSize(px)
    font.setWeight(weight)
    return font


class Art:
    OUTLINE = "#473F3A"
    FUR_TOP = "#C5BEB6"
    FUR_MID = "#A59E96"
    FUR_LOW = "#8A847D"
    FUR_DARK = "#625B55"
    FUR_FAR = "#847E77"
    PAW_TOP = "#D8D1C8"
    PAW_LOW = "#B9B2AA"
    CREAM = "#F0E8DE"
    CREAM_DARK = "#CDBFB1"
    EAR_PINK_TOP = "#F4C0B8"
    EAR_PINK_LOW = "#DA918A"
    NOSE = "#D28C89"
    NOSE_EDGE = "#8B5754"
    MOUTH = "#6B4644"
    IRIS_TOP = "#ADE7F6"
    IRIS_MID = "#63BBDE"
    IRIS_LOW = "#2E7BA2"
    IRIS_EDGE = "#235069"
    PUPIL = "#10212C"
    WHISKER = "#FFF9EF"
    BOW_LIGHT = "#7BD3F3"
    BOW_MID = "#42ADDB"
    BOW_LOW = "#2A86B3"
    BOW_DARK = "#2479A2"
    BOW_EDGE = "#1B5B7C"
    GOLD = "#F4C54F"
    GOLD_DARK = "#9A6B18"
    MOUSE = "#8C9198"
    MOUSE_DARK = "#444950"


class CatArtist:
    @staticmethod
    def ellipse_path(cx: float, cy: float, rx: float, ry: float) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(QPointF(cx, cy), rx, ry)
        return path

    @staticmethod
    def poly_path(points) -> QPainterPath:
        path = QPainterPath()
        path.addPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
        path.closeSubpath()
        return path

    @staticmethod
    def fur_gradient(y0: float, y1: float, top=None, mid=None, low=None) -> QLinearGradient:
        grad = QLinearGradient(0, y0, 0, y1)
        grad.setColorAt(0.0, QColor(top or Art.FUR_TOP))
        grad.setColorAt(0.55, QColor(mid or Art.FUR_MID))
        grad.setColorAt(1.0, QColor(low or Art.FUR_LOW))
        return grad

    @staticmethod
    def tapered(p: QPainter, p0, p1, p2, p3, width: float, color, *, alpha: int = 255, power: float = 0.8, n: int = 16):
        left, right = [], []
        for i in range(n):
            t = i / (n - 1)
            x, y = cubic_point(p0, p1, p2, p3, t)
            tx, ty = cubic_tangent(p0, p1, p2, p3, t)
            length = math.hypot(tx, ty) or 1.0
            nx, ny = -ty / length, tx / length
            w = 0.0 if i == 0 or i == n - 1 else width * 0.5 * (math.sin(math.pi * t) ** power)
            left.append(QPointF(x + nx * w, y + ny * w))
            right.append(QPointF(x - nx * w, y - ny * w))
        path = QPainterPath()
        path.addPolygon(QPolygonF(left + right[::-1]))
        path.closeSubpath()
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(color, alpha))
        p.drawPath(path)
        p.restore()

    @classmethod
    def draw_scene(
        cls,
        p: QPainter,
        origin: QPointF,
        state: State,
        t: float,
        st: float,
        *,
        facing: int = 1,
        look=(0.0, 0.0),
        blink: float = 0.0,
        phase: float = 0.0,
        puff: float = 0.0,
        happy: bool = False,
    ):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        if state == State.SLEEP:
            p.setBrush(QColor(28, 22, 18, 36))
            p.drawEllipse(QPointF(origin.x() + facing * 6, origin.y() + 2), 112, 13)
        elif state == State.SCARED:
            p.setBrush(QColor(28, 22, 18, 44))
            p.drawEllipse(QPointF(origin.x(), origin.y() + 2), 98, 12)
        else:
            p.setBrush(QColor(28, 22, 18, 34))
            p.drawEllipse(QPointF(origin.x() + facing * 4, origin.y() + 2), 94, 12)
        jitter = 0.0
        if state == State.SCARED:
            jitter = math.sin(t * 61.0) * 2.1 * clamp(puff, 0.0, 1.0)
        elif state == State.GROOM:
            jitter = math.sin(t * 17.0) * 0.7 * puff
        p.translate(origin.x() + jitter, origin.y())
        p.scale(facing, 1.0)
        if state == State.SLEEP:
            cls._draw_sleep(p, t)
        elif state == State.SCARED:
            cls._draw_standing(
                p, t=t, st=st, gait="scared", phase=0.0, expression="scared",
                look=(0.0, 0.0), blink=0.0, puff=clamp(puff, 0.0, 1.0), happy=False, lick=False,
            )
        elif state == State.GROOM:
            cls._draw_standing(
                p, t=t, st=st, gait="groom", phase=0.0, expression="groom",
                look=look, blink=blink, puff=clamp(puff, 0.0, 1.0), happy=False,
                lick=math.sin(t * 6.4) > 0.05,
            )
        elif state == State.PLAY:
            cls._draw_standing(
                p, t=t, st=st, gait="play", phase=0.0, expression="play",
                look=(1.0, 0.45), blink=0.0, puff=0.0, happy=False, lick=False,
            )
        elif state == State.CHASE:
            cls._draw_standing(
                p, t=t, st=st, gait="run", phase=phase, expression="play",
                look=look, blink=0.0, puff=0.0, happy=happy, lick=False,
            )
        elif state == State.EAT:
            cls._draw_standing(
                p, t=t, st=st, gait="eat", phase=0.0, expression="eat",
                look=(0.0, 1.0), blink=0.0, puff=0.0, happy=False, lick=False,
            )
        elif state == State.WALK:
            cls._draw_standing(
                p, t=t, st=st, gait="walk", phase=phase, expression="happy" if happy else "normal",
                look=look, blink=blink, puff=0.0, happy=happy, lick=False,
            )
        else:
            cls._draw_standing(
                p, t=t, st=st, gait="stand", phase=0.0, expression="happy" if happy else "normal",
                look=look, blink=blink, puff=0.0, happy=happy, lick=False,
            )
        p.restore()

    @classmethod
    def _draw_standing(
        cls, p: QPainter, *, t: float, st: float, gait: str, phase: float, expression: str,
        look, blink: float, puff: float = 0.0, happy: bool = False, lick: bool = False,
    ):
        cycle = math.sin(t * 2.9)
        if gait == "walk":
            bob = -abs(math.sin(phase)) * 3.2
            lean = math.sin(phase) * 1.0
            amp, lift_h = 13.0, 9.0
            bx, drop = 0.0, 0.0
            tail_mode, tail_phase = "walk", phase
        elif gait == "run":
            bob = -abs(math.sin(phase)) * 5.4
            lean = 2.2
            amp, lift_h = 21.0, 15.0
            bx, drop = 2.5, 0.0
            tail_mode, tail_phase = "run", phase
        elif gait == "play":
            bob = -abs(cycle) * 8.0
            lean = math.sin(t * 2.9) * 1.8 + 1.5
            amp, lift_h = 0.0, 0.0
            bx, drop = 10.0 * max(0.0, cycle), 0.0
            tail_mode, tail_phase = "play", 0.0
        elif gait == "groom":
            bob = math.sin(t * 2.3) * 0.8
            lean = 0.0
            amp, lift_h = 0.0, 0.0
            bx, drop = 0.0, 13.0 * puff
            tail_mode, tail_phase = "calm", 0.0
        elif gait == "eat":
            bob = 1.5 + math.sin(t * 8.5) * 1.0
            lean = -2.0
            amp, lift_h = 0.0, 0.0
            bx, drop = 2.0, 2.0
            tail_mode, tail_phase = "calm", 0.0
        elif gait == "scared":
            bob = 0.0
            lean = -2.0
            amp, lift_h = 0.0, 0.0
            bx, drop = -4.0 * puff, 14.0 * puff
            tail_mode, tail_phase = "puffed", 0.0
        else:
            bob = math.sin(t * 2.2) * 0.8
            lean = 0.0
            amp, lift_h = 0.0, 0.0
            bx, drop = 0.0, 13.0 * puff
            tail_mode, tail_phase = "calm", 0.0

        by = bob + drop
        splay = 8.0 * puff if gait in ("scared", "groom", "stand") else 0.0
        foot = {
            "nh": -46.0 - splay,
            "fh": -70.0 - splay,
            "nf": 38.0 + splay,
            "ff": 18.0 + splay,
        }
        legs = {key: (foot[key], 0.0) for key in foot}
        if amp > 0.0:
            for key, offset in (("nh", 0.0), ("fh", math.pi), ("nf", math.pi), ("ff", 0.0)):
                ph = phase + offset
                legs[key] = (foot[key] + amp * math.sin(ph), max(0.0, math.cos(ph)) * lift_h)
        elif gait == "play":
            bat = t * 5.8
            legs["nf"] = (foot["nf"] + 7.0 * math.sin(bat), max(0.0, math.sin(bat)) * 13.5)
            legs["ff"] = (foot["ff"] + 5.0 * math.sin(bat + math.pi), max(0.0, math.sin(bat + math.pi)) * 10.5)

        p.save()
        p.translate(bx, by)
        cls._draw_tail(p, t, tail_mode, tail_phase, puff)
        cls._draw_back_spikes(p, puff)
        p.restore()

        hip_y = -44.0 + by
        cls._draw_leg(p, (-66.0 + bx, hip_y), legs["fh"][0], legs["fh"][1], near=False, shift=bx)
        cls._draw_leg(p, (18.0 + bx, hip_y), legs["ff"][0], legs["ff"][1], near=False, shift=bx)

        p.save()
        p.translate(bx, by)
        p.rotate(lean)
        cls._draw_body(p, puff)
        p.restore()

        cls._draw_leg(p, (-47.0 + bx, hip_y), legs["nh"][0], legs["nh"][1], near=True, shift=bx)
        if gait != "groom":
            cls._draw_leg(p, (33.0 + bx, hip_y), legs["nf"][0], legs["nf"][1], near=True, shift=bx)

        if gait == "eat":
            cls._draw_bowl(p)

        head_dx = head_dy = head_tilt = 0.0
        if gait == "walk":
            head_tilt = math.sin(phase) * 2.0
        elif gait == "run":
            head_dx, head_dy, head_tilt = 5.0, 1.5, 2.5
        elif gait == "play":
            head_dx = 3.0 * max(0.0, cycle)
            head_dy = 2.0 * abs(cycle)
            head_tilt = 1.5 + 4.5 * math.sin(t * 2.9 + 0.4)
        elif gait == "groom":
            head_tilt = -4.0 + 5.0 * math.sin(t * 3.2)
            head_dy = math.sin(t * 3.2)
        elif gait == "eat":
            head_dx = 4.0
            head_dy = 56.0 + 5.0 * math.sin(t * 8.5)
            head_tilt = 11.0 + 3.0 * math.sin(t * 8.5)
        elif gait == "scared":
            head_dx, head_dy, head_tilt = 2.0, 5.0, -3.0

        flatten = puff if gait in ("scared", "groom") else 0.0
        twitch_l = 1.8 * math.sin(t * 1.9) + 0.8 * math.sin(t * 4.3 + 0.5)
        twitch_r = 1.6 * math.sin(t * 1.7 + 1.2) + 0.7 * math.sin(t * 4.1 + 2.0)
        cls._draw_head(
            p, 66.0 + bx + head_dx, -118.0 + by + head_dy, head_tilt, expression, t, look, blink,
            puff if gait in ("scared", "groom") else 0.0, flatten, twitch_l, twitch_r, lick,
        )
        bow_x = 35.0 + bx
        bow_y = -70.0 + by - 2.0 * puff * flatten
        bow_tilt = lean * 0.7 - 5.0 + 15.0 * puff * flatten
        bow_scale = 0.98 + 0.04 * puff * flatten
        if gait == "eat":
            bow_x, bow_y, bow_tilt, bow_scale = 20.0 + bx, -42.0 + by, -9.0, 0.93
        cls._draw_bowtie(p, bow_x, bow_y, bow_tilt, bow_scale)
        if gait == "groom":
            cls._draw_groom_paw(p, bx, by, t)
        if gait == "play":
            cls._draw_windup_mouse(p, t)

    @classmethod
    def _draw_back_spikes(cls, p: QPainter, puff: float):
        if puff <= 0.015:
            return
        specs = [
            (-76.0, 21.0, -0.45), (-64.0, 28.0, -0.50), (-52.0, 23.0, -0.42),
            (-40.0, 35.0, -0.50), (-28.0, 27.0, -0.38), (-16.0, 41.0, -0.46),
            (-4.0, 31.0, -0.35), (9.0, 37.0, -0.36), (22.0, 26.0, -0.25), (34.0, 21.0, -0.22),
        ]
        for x, length, slant in specs:
            u = clamp((x + 16.0) / 70.0, -0.97, 0.97)
            top = -62.0 - 43.0 * math.sqrt(1.0 - u * u) - 3.5 * puff
            base_y = top + 11.0
            spike_len = length * puff
            tip_x = x + slant * spike_len
            tip_y = top - spike_len
            w = 10.8
            path = QPainterPath()
            path.moveTo(x - w, base_y)
            path.quadTo(x - w * 0.45 + slant * spike_len * 0.25, base_y - spike_len * 0.55, tip_x, tip_y)
            path.quadTo(x + w * 0.55 + slant * spike_len * 0.35, base_y - spike_len * 0.35, x + w, base_y)
            path.closeSubpath()
            grad = QLinearGradient(0, tip_y, 0, base_y)
            grad.setColorAt(0.0, qcolor("#D6CFC7", 255))
            grad.setColorAt(0.55, qcolor("#ACA59D", 255))
            grad.setColorAt(1.0, qcolor("#8D8680", 255))
            p.setPen(qpen(Art.OUTLINE, 2.4))
            p.setBrush(QBrush(grad))
            p.drawPath(path)
            p.setPen(qpen("#EEE8DF", 1.2, 130))
            p.drawLine(QPointF(x, base_y - 5.0), QPointF(lerp(x, tip_x, 0.78), lerp(base_y, tip_y, 0.78)))
            p.setPen(qpen(Art.FUR_DARK, 1.1, 110))
            p.drawLine(QPointF(x + 3.5, base_y - 4.0), QPointF(lerp(x + 3.5, tip_x + 2.0, 0.55), lerp(base_y - 4.0, tip_y, 0.55)))

    @classmethod
    def _draw_tail(cls, p: QPainter, t: float, mode: str, phase: float, puff: float):
        if mode == "puffed":
            jitter = math.sin(t * 48.0) * 2.0 * puff
            pts = ((-71.0, -71.0), (-112.0, -75.0), (-134.0, -126.0 + jitter), (-105.0 + jitter, -178.0))
            thick = 20.0 + 15.0 * clamp(puff, 0.0, 1.0)
        else:
            speed = {"calm": 2.1, "walk": 5.0, "run": 8.5, "play": 10.5}.get(mode, 2.1)
            sway = math.sin(t * speed + phase * 0.35)
            sway2 = math.sin(t * speed * 0.5 + 1.0)
            pts = (
                (-71.0, -71.0),
                (-108.0 + 4.0 * sway, -72.0 + 5.0 * sway2),
                (-150.0 + 7.0 * sway, -116.0 + 8.0 * sway2),
                (-118.0 + 20.0 * sway, -168.0 + 7.0 * sway2),
            )
            thick = 19.5

        if puff > 0.02:
            for i in range(13):
                u = 0.16 + 0.78 * i / 12.0
                x, y = cubic_point(*pts, u)
                tx, ty = cubic_tangent(*pts, u)
                length = math.hypot(tx, ty) or 1.0
                nx, ny = -ty / length, tx / length
                side = 1.0 if i % 2 == 0 else -1.0
                spike_len = (13.0 + 2.5 * (i % 3)) * puff
                half = thick * 0.34
                b1 = (x + nx * half * side - tx / length * 5.5, y + ny * half * side - ty / length * 5.5)
                b2 = (x + nx * half * side + tx / length * 5.5, y + ny * half * side + ty / length * 5.5)
                tip = (
                    x + nx * (half + spike_len) * side + tx / length * 3.0,
                    y + ny * (half + spike_len) * side + ty / length * 3.0,
                )
                p.setPen(qpen(Art.OUTLINE, 2.2))
                p.setBrush(QBrush(cls.fur_gradient(-190.0, -60.0)))
                p.drawPath(cls.poly_path([b1, tip, b2]))

        path = QPainterPath()
        path.moveTo(*pts[0])
        path.cubicTo(*pts[1], *pts[2], *pts[3])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.OUTLINE, thick + 4.6))
        p.drawPath(path)
        p.setPen(QPen(QBrush(cls.fur_gradient(-190.0, -60.0)), thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        for u in (0.33, 0.54, 0.75):
            x, y = cubic_point(*pts, u)
            tx, ty = cubic_tangent(*pts, u)
            length = math.hypot(tx, ty) or 1.0
            nx, ny = -ty / length, tx / length
            half = thick * 0.36
            band_pen = QPen(qcolor(Art.FUR_DARK, 195), clamp(thick * 0.26, 4.4, 8.4), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
            p.setPen(band_pen)
            p.drawLine(QPointF(x - nx * half, y - ny * half), QPointF(x + nx * half, y + ny * half))
        tip_a = cubic_point(*pts, 0.915)
        tip_b = cubic_point(*pts, 0.985)
        p.setPen(QPen(qcolor(Art.FUR_DARK, 215), max(7.0, thick - 5.0), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(*tip_a), QPointF(*tip_b))

    @classmethod
    def _draw_leg(cls, p: QPainter, hip, foot_x: float, lift: float, *, near: bool = True, shift: float = 0.0, width: float = 10.2):
        hx, hy = hip
        fx, fy = foot_x + shift + 2.5, -lift - 5.0
        p0, p1, p2, p3 = (hx, hy), (hx + (fx - hx) * 0.15, hy + (fy - hy) * 0.48), (fx - (fx - hx) * 0.10, fy - 7.0), (fx, fy)
        path = QPainterPath()
        path.moveTo(*p0)
        path.cubicTo(*p1, *p2, *p3)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.OUTLINE, width + 4.2))
        p.drawPath(path)
        leg_color = Art.FUR_MID if near else Art.FUR_FAR
        p.setPen(qpen(leg_color, width))
        p.drawPath(path)
        for u in (0.34, 0.64):
            x, y = cubic_point(p0, p1, p2, p3, u)
            tx, ty = cubic_tangent(p0, p1, p2, p3, u)
            length = math.hypot(tx, ty) or 1.0
            nx, ny = -ty / length, tx / length
            half = width * 0.43
            p.setPen(QPen(qcolor(Art.FUR_DARK, 170 if near else 130), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawLine(QPointF(x - nx * half, y - ny * half), QPointF(x + nx * half, y + ny * half))
        p.save()
        p.translate(fx, fy)
        rx, ry = (11.4, 6.9) if near else (10.2, 6.2)
        grad = QLinearGradient(0, -ry, 0, ry)
        grad.setColorAt(0.0, QColor(Art.PAW_TOP if near else "#C2BBB3"))
        grad.setColorAt(1.0, QColor(Art.PAW_LOW if near else "#A39D96"))
        p.setPen(qpen(Art.OUTLINE, 2.3))
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(0, 0), rx, ry)
        p.setPen(qpen(Art.OUTLINE, 1.5, 200))
        p.drawLine(QPointF(3.6, -1.8), QPointF(4.0, 3.4))
        p.drawLine(QPointF(7.0, -2.2), QPointF(7.2, 2.2))
        p.restore()

    @classmethod
    def _body_path(cls, puff: float) -> QPainterPath:
        path = cls.ellipse_path(-16.0, -62.0, 70.0, 43.0)
        p = clamp(puff, 0.0, 1.0)
        tufts = [
            [(-78.0, -78.0), (-97.0 - 4.0 * p, -82.0 - 4.0 * p), (-78.0, -64.0)],
            [(-82.0, -62.0), (-96.0 - 4.0 * p, -52.0), (-74.0, -48.0)],
            [(-54.0, -94.0), (-61.0 - 4.0 * p, -111.0 - 4.0 * p), (-40.0, -98.0)],
            [(-40.0, -24.0), (-45.0 - 2.0 * p, -10.0 - 4.0 * p), (-24.0, -20.0)],
            [(-10.0, -19.0), (-12.0 - 2.0 * p, -6.0 - 4.0 * p), (8.0, -24.0)],
            [(24.0, -30.0), (26.0 + 2.0 * p, -17.0 - 4.0 * p), (38.0, -42.0)],
        ]
        for pts in tufts:
            path = path.united(cls.poly_path(pts))
        return path

    @classmethod
    def _draw_body(cls, p: QPainter, puff: float):
        p.save()
        p.translate(-16.0, -58.0)
        p.scale(1.0 + 0.035 * puff, 1.0 + 0.075 * puff)
        p.translate(16.0, 58.0)
        body = cls._body_path(puff)
        grad = cls.fur_gradient(-112.0, -8.0)
        p.setPen(qpen(Art.OUTLINE, 2.7))
        p.setBrush(QBrush(grad))
        p.drawPath(body)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 26))
        p.drawEllipse(QPointF(-20.0, -85.0), 52.0, 14.0)
        stripes = [
            ((-64.0, -91.0), (-66.0, -81.0), (-62.0, -72.0), (-52.0, -61.0), 9.0),
            ((-42.0, -103.0), (-44.0, -90.0), (-38.0, -78.0), (-28.0, -64.0), 10.5),
            ((-18.0, -108.0), (-18.0, -93.0), (-11.0, -79.0), (0.0, -64.0), 10.5),
            ((6.0, -104.0), (7.0, -93.0), (13.0, -83.0), (20.0, -73.0), 8.5),
        ]
        for p0, p1, p2, p3, width in stripes:
            cls.tapered(p, p0, p1, p2, p3, width, Art.FUR_DARK, alpha=185, power=0.75)
        cls.tapered(p, (-80.0, -77.0), (-79.0, -70.0), (-74.0, -64.0), (-66.0, -58.0), 6.5, Art.FUR_DARK, alpha=160)
        chest = QPainterPath()
        chest.moveTo(22.0, -78.0)
        chest.cubicTo(38.0, -73.0, 46.0, -57.0, 41.0, -42.0)
        chest.cubicTo(37.0, -35.0, 29.0, -33.0, 26.0, -40.0)
        chest.cubicTo(29.0, -50.0, 26.0, -60.0, 18.0, -68.0)
        chest.closeSubpath()
        p.setPen(qpen(Art.CREAM_DARK, 1.3, 140))
        p.setBrush(QColor(Art.CREAM))
        p.drawPath(chest)
        p.setPen(qpen(Art.CREAM_DARK, 1.4, 170))
        for x0, y0, x1, y1, x2, y2 in ((31.0, -58.0, 34.0, -50.0, 31.0, -43.0), (25.0, -66.0, 29.0, -58.0, 27.0, -51.0)):
            path = QPainterPath()
            path.moveTo(x0, y0)
            path.quadTo(x1, y1, x2, y2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.restore()

    @classmethod
    def _head_path(cls, puff: float) -> QPainterPath:
        path = cls.ellipse_path(0.0, 0.0, 54.0, 50.0)
        p = clamp(puff, 0.0, 1.0)
        for s in (-1.0, 1.0):
            tufts = [
                [(s * 51.0, -14.0), (s * (64.0 + 3.0 * p), -9.0 - 3.0 * p), (s * 47.0, -3.0)],
                [(s * 51.0, 0.0), (s * (66.0 + 4.0 * p), 2.0 * p), (s * 46.0, 12.0)],
                [(s * 46.0, 14.0), (s * (59.0 + 4.0 * p), 22.0 + 4.0 * p), (s * 38.0, 29.0)],
                [(s * 36.0, 29.0), (s * (45.0 + 3.0 * p), 40.0 + 4.0 * p), (s * 24.0, 40.0)],
            ]
            for pts in tufts:
                path = path.united(cls.poly_path(pts))
        return path

    @classmethod
    def _draw_crown_spikes(cls, p: QPainter, puff: float):
        for x, length, slant in ((-22.0, 28.0, -0.55), (-7.0, 38.0, -0.38), (9.0, 42.0, -0.22), (24.0, 32.0, -0.12)):
            spike_len = length * puff
            tip_x = x + slant * spike_len
            tip_y = -42.0 - spike_len
            path = QPainterPath()
            path.moveTo(x - 8.0, -40.0)
            path.quadTo(x - 4.0 + slant * spike_len * 0.5, -40.0 - spike_len * 0.55, tip_x, tip_y)
            path.quadTo(x + 5.0 + slant * spike_len * 0.6, -40.0 - spike_len * 0.35, x + 8.0, -40.0)
            path.closeSubpath()
            grad = QLinearGradient(0, tip_y, 0, -40.0)
            grad.setColorAt(0.0, QColor("#D8D1C9"))
            grad.setColorAt(0.6, QColor("#AFA8A0"))
            grad.setColorAt(1.0, QColor("#918A83"))
            p.setPen(qpen(Art.OUTLINE, 2.3))
            p.setBrush(QBrush(grad))
            p.drawPath(path)
            p.setPen(qpen("#F0EAE1", 1.2, 135))
            p.drawLine(QPointF(x, -44.0), QPointF(lerp(x, tip_x, 0.76), lerp(-44.0, tip_y, 0.76)))

    @classmethod
    def _draw_ear(cls, p: QPainter, side: int, twitch: float, flatten: float):
        p.save()
        p.translate(side * 38.0, -30.0)
        p.rotate(side * (twitch + 44.0 * flatten))
        p.translate(-side * 38.0, 30.0)

        def mx(x: float) -> float:
            return x * side

        outer = QPainterPath()
        outer.moveTo(mx(13.0), -35.0)
        outer.cubicTo(mx(21.0), -54.0, mx(33.0), -76.0, mx(43.0), -86.0)
        outer.cubicTo(mx(49.0), -72.0, mx(54.0), -48.0, mx(52.0), -18.0)
        outer.closeSubpath()
        grad = QLinearGradient(0, -86.0, 0, -20.0)
        grad.setColorAt(0.0, QColor("#C8C1B9"))
        grad.setColorAt(1.0, QColor("#928B84"))
        p.setPen(qpen(Art.OUTLINE, 2.6))
        p.setBrush(QBrush(grad))
        p.drawPath(outer)
        inner = QPainterPath()
        inner.moveTo(mx(24.0), -36.0)
        inner.cubicTo(mx(29.0), -51.0, mx(36.0), -65.0, mx(41.0), -73.0)
        inner.cubicTo(mx(45.0), -62.0, mx(48.0), -47.0, mx(47.0), -30.0)
        inner.closeSubpath()
        igrad = QLinearGradient(0, -73.0, 0, -30.0)
        igrad.setColorAt(0.0, QColor(Art.EAR_PINK_TOP))
        igrad.setColorAt(1.0, QColor(Art.EAR_PINK_LOW))
        p.setPen(qpen("#8B5A55", 1.4, 190))
        p.setBrush(QBrush(igrad))
        p.drawPath(inner)
        p.setPen(qpen(Art.WHISKER, 1.25, 195))
        p.drawLine(QPointF(mx(32.0), -35.0), QPointF(mx(36.0), -53.0))
        p.drawLine(QPointF(mx(38.0), -32.0), QPointF(mx(39.0), -48.0))
        p.drawLine(QPointF(mx(44.0), -30.0), QPointF(mx(43.0), -43.0))
        p.restore()

    @staticmethod
    def _draw_star(p: QPainter, cx: float, cy: float, outer: float, color: QColor):
        path = QPainterPath()
        for i in range(8):
            angle = i * math.pi / 4.0 - math.pi / 2.0
            r = outer if i % 2 == 0 else outer * 0.32
            x, y = cx + math.cos(angle) * r, cy + math.sin(angle) * r
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        path.closeSubpath()
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPath(path)
        p.restore()

    @classmethod
    def _draw_closed_eye(cls, p: QPainter, x: float, y: float, kind: str):
        path = QPainterPath()
        if kind == "happy":
            path.moveTo(x - 9.0, y + 2.0)
            path.quadTo(x, y - 8.5, x + 9.0, y + 2.0)
        elif kind == "sleep":
            path.moveTo(x - 9.0, y - 1.0)
            path.quadTo(x, y + 7.0, x + 9.0, y - 1.0)
        else:
            path.moveTo(x - 9.0, y)
            path.quadTo(x, y + 4.5, x + 9.0, y)
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.OUTLINE, 3.1))
        p.drawPath(path)
        outer = -1.0 if x < 2.0 else 1.0
        base_y = y + (2.0 if kind == "happy" else (-1.0 if kind == "sleep" else 0.0))
        p.setPen(qpen(Art.OUTLINE, 1.8))
        p.drawLine(QPointF(x + outer * 8.6, base_y - 0.5), QPointF(x + outer * 12.0, base_y - 3.0))
        p.restore()

    @classmethod
    def _draw_eye(cls, p: QPainter, x: float, y: float, expression: str, blink: float, look, is_left: bool):
        if expression == "sleep":
            cls._draw_closed_eye(p, x, y, "sleep")
            return
        if expression in ("happy", "groom", "eat"):
            cls._draw_closed_eye(p, x, y, "happy")
            return
        if expression == "scared":
            p.save()
            p.translate(x, y)
            rx, ry = 19.2, 20.8
            p.setPen(qpen(Art.OUTLINE, 2.8))
            p.setBrush(QColor("#FFFDF8"))
            p.drawEllipse(QPointF(0, 0), rx, ry)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(35, 50, 65, 26))
            p.drawEllipse(QPointF(0, -ry + 5.5), rx - 2.8, 5.0)
            ix = -1.2 if is_left else 1.2
            iy = 0.8
            igrad = QLinearGradient(0, iy - 8.0, 0, iy + 8.0)
            igrad.setColorAt(0.0, QColor(Art.IRIS_TOP))
            igrad.setColorAt(0.55, QColor(Art.IRIS_MID))
            igrad.setColorAt(1.0, QColor(Art.IRIS_LOW))
            p.setPen(qpen(Art.IRIS_EDGE, 1.4))
            p.setBrush(QBrush(igrad))
            p.drawEllipse(QPointF(ix, iy), 7.2, 8.2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(Art.PUPIL))
            p.drawEllipse(QPointF(ix, iy), 2.7, 3.7)
            p.setBrush(QColor(255, 255, 255, 245))
            p.drawEllipse(QPointF(ix - 2.4, iy - 3.0), 1.7, 2.0)
            p.setBrush(QColor(255, 255, 255, 200))
            p.drawEllipse(QPointF(ix + 2.6, iy + 2.5), 0.9, 1.0)
            p.restore()
            brow = QPainterPath()
            if is_left:
                brow.moveTo(x - 12.0, y - 26.0)
                brow.quadTo(x - 2.0, y - 32.0, x + 11.0, y - 35.0)
            else:
                brow.moveTo(x - 11.0, y - 35.0)
                brow.quadTo(x + 2.0, y - 32.0, x + 12.0, y - 26.0)
            p.save()
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(qpen(Art.OUTLINE, 3.0))
            p.drawPath(brow)
            p.restore()
            return
        if expression == "normal" and blink > 0.82:
            cls._draw_closed_eye(p, x, y, "blink")
            return
        open_amount = 1.0 - 0.94 * clamp(blink, 0.0, 1.0)
        p.save()
        p.translate(x, y)
        p.scale(1.0, max(0.08, open_amount))
        p.setPen(qpen(Art.OUTLINE, 2.5))
        p.setBrush(QColor("#FDFBF6"))
        p.drawEllipse(QPointF(0, 0), 14.8, 16.6)
        igrad = QLinearGradient(0, -15.5, 0, 16.0)
        igrad.setColorAt(0.0, QColor(Art.IRIS_TOP))
        igrad.setColorAt(0.5, QColor(Art.IRIS_MID))
        igrad.setColorAt(1.0, QColor(Art.IRIS_LOW))
        p.setPen(qpen(Art.IRIS_EDGE, 1.3))
        p.setBrush(QBrush(igrad))
        p.drawEllipse(QPointF(0, 0.6), 13.0, 14.9)
        px = clamp(look[0], -1.0, 1.0) * 2.3
        py = clamp(look[1], -1.0, 1.0) * 1.7
        prx, pry = (8.2, 12.0) if expression == "play" else (6.3, 10.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(Art.PUPIL))
        p.drawEllipse(QPointF(px, py + 0.5), prx, pry)
        p.setBrush(QColor(181, 235, 250, 120))
        p.drawEllipse(QPointF(px, py + 6.4), prx * 0.62, 2.6)
        p.setBrush(QColor(255, 255, 255, 242))
        hl = 4.3 if expression == "normal" else 4.9
        p.drawEllipse(QPointF(px - 4.6, py - 5.2), hl, hl + 0.5)
        p.setBrush(QColor(255, 255, 255, 212))
        p.drawEllipse(QPointF(px + 4.9, py + 5.0), 2.2, 2.4)
        p.restore()
        if expression == "play":
            cls._draw_star(p, x + 6.5, y - 9.5, 4.2, QColor(255, 255, 255, 235))

    @classmethod
    def _draw_mouth(cls, p: QPainter, expression: str, t: float, lick: bool):
        if expression == "scared":
            p.setPen(qpen(Art.MOUTH, 1.8))
            p.setBrush(QColor("#6B3A3F"))
            p.drawEllipse(QPointF(2.5, 28.2), 4.6, 4.9)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(qpen("#F29AA1", 1.6))
            p.drawArc(QRectF(-0.8, 28.3, 6.6, 5.2), 200 * 16, 140 * 16)
            return
        if expression in ("happy", "play"):
            path = QPainterPath()
            path.moveTo(-6.5, 25.2)
            path.quadTo(2.5, 23.0, 11.5, 25.2)
            path.cubicTo(11.0, 31.5, 7.8, 35.2, 2.5, 35.2)
            path.cubicTo(-2.8, 35.2, -6.0, 31.5, -6.5, 25.2)
            path.closeSubpath()
            p.setPen(qpen(Art.MOUTH, 1.9))
            p.setBrush(QColor("#6B3A3F"))
            p.drawPath(path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#EF959D"))
            p.drawEllipse(QPointF(2.5, 32.8), 4.2, 2.5)
            return
        p.setPen(qpen(Art.MOUTH, 1.9))
        p.setBrush(Qt.BrushStyle.NoBrush)
        left = QPainterPath()
        left.moveTo(2.0, 24.0)
        left.quadTo(-2.5, 29.5, -10.0, 25.2)
        right = QPainterPath()
        right.moveTo(2.0, 24.0)
        right.quadTo(7.5, 29.5, 15.0, 25.2)
        p.drawPath(left)
        p.drawPath(right)
        if expression == "groom" and lick:
            p.setPen(qpen("#9B5A5F", 1.4))
            p.setBrush(QColor("#F29AA2"))
            tongue = QPainterPath()
            tongue.moveTo(-1.0, 26.0)
            tongue.cubicTo(1.0, 29.0, 3.5, 32.5, 1.8, 35.0)
            tongue.cubicTo(-0.5, 36.0, -2.0, 32.5, -2.5, 27.5)
            tongue.closeSubpath()
            p.drawPath(tongue)

    @classmethod
    def _draw_whiskers(cls, p: QPainter, t: float, puff: float):
        spread = 1.0 + 0.22 * puff
        for side in (-1.0, 1.0):
            roots = [(side * 17.0, 18.5), (side * 18.0, 22.5), (side * 16.0, 26.0)]
            ends = [(side * 74.0, 8.0), (side * 80.0, 23.0), (side * 72.0, 40.0)]
            for i, (root, end) in enumerate(zip(roots, ends)):
                ex = root[0] + (end[0] - root[0]) * spread + side * 2.0 * puff
                ey = 22.5 + (end[1] - 22.5) * spread + math.sin(t * 1.6 + i * 1.3 + side) * 1.2
                mx = root[0] + (ex - root[0]) * 0.55
                my = root[1] + (ey - root[1]) * 0.55 - (5.0 if i == 0 else (-3.0 if i == 2 else 1.0))
                path = QPainterPath()
                path.moveTo(*root)
                path.quadTo(mx, my, ex, ey)
                p.save()
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(qpen(Art.WHISKER, 1.45, 222))
                p.drawPath(path)
                p.restore()
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(92, 72, 66, 125))
            for dx, dy in ((12.0, 19.0), (17.0, 22.3), (13.0, 25.5)):
                p.drawEllipse(QPointF(side * dx, dy), 1.0, 1.0)
            p.restore()

    @classmethod
    def _draw_head(
        cls, p: QPainter, cx: float, cy: float, tilt: float, expression: str, t: float, look, blink: float,
        puff: float, flatten: float, twitch_l: float, twitch_r: float, lick: bool,
    ):
        p.save()
        p.translate(cx, cy)
        p.rotate(tilt)
        if puff > 0.02:
            cls._draw_crown_spikes(p, puff)
        cls._draw_ear(p, -1, twitch_l, flatten)
        cls._draw_ear(p, 1, twitch_r, flatten)
        head = cls._head_path(puff)
        p.setPen(qpen(Art.OUTLINE, 2.7))
        p.setBrush(QBrush(cls.fur_gradient(-54.0, 52.0)))
        p.drawPath(head)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 22))
        p.drawEllipse(QPointF(-2.0, -31.0), 24.0, 11.0)
        stripes = [
            ((0.0, -51.0), (0.0, -44.0), (0.0, -34.0), (0.0, -27.0), 9.0),
            ((-19.0, -48.0), (-17.0, -42.0), (-15.0, -35.0), (-12.0, -28.0), 7.0),
            ((19.0, -48.0), (17.0, -42.0), (15.0, -35.0), (12.0, -28.0), 7.0),
            ((-35.0, -42.0), (-32.0, -38.0), (-28.0, -33.0), (-23.0, -29.0), 5.5),
            ((35.0, -42.0), (32.0, -38.0), (28.0, -33.0), (23.0, -29.0), 5.5),
            ((-52.0, -13.0), (-45.0, -14.0), (-38.0, -14.0), (-30.0, -11.0), 6.0),
            ((52.0, -13.0), (45.0, -14.0), (38.0, -14.0), (30.0, -11.0), 6.0),
        ]
        for p0, p1, p2, p3, width in stripes:
            cls.tapered(p, p0, p1, p2, p3, width, Art.FUR_DARK, alpha=185, power=0.75)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(Art.CREAM))
        p.drawEllipse(QPointF(-5.0, 22.5), 16.5, 12.6)
        p.drawEllipse(QPointF(10.0, 22.5), 16.5, 12.6)
        p.drawEllipse(QPointF(2.5, 31.0), 12.0, 8.0)
        nose = QPainterPath()
        nose.moveTo(-4.6, 10.2)
        nose.quadTo(2.0, 8.2, 8.7, 10.2)
        nose.quadTo(8.7, 13.2, 5.3, 16.4)
        nose.quadTo(2.0, 19.7, 0.3, 16.4)
        nose.quadTo(-3.6, 13.2, -4.6, 10.2)
        nose.closeSubpath()
        p.setPen(qpen(Art.NOSE_EDGE, 1.5))
        p.setBrush(QColor(Art.NOSE))
        p.drawPath(nose)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 115))
        p.drawEllipse(QPointF(-0.2, 11.3), 2.0, 1.1)
        p.setPen(qpen(Art.MOUTH, 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(2.0, 19.2), QPointF(2.0, 24.0))
        p.setPen(Qt.PenStyle.NoPen)
        cls._draw_mouth(p, expression, t, lick)
        cls._draw_whiskers(p, t, puff)
        eye_l, eye_r = (-18.0, -2.0), (21.0, -2.0)
        if expression == "scared":
            eye_l, eye_r = (-19.0, -2.0), (23.0, -2.0)
        cls._draw_eye(p, eye_l[0], eye_l[1], expression, blink, look, True)
        cls._draw_eye(p, eye_r[0], eye_r[1], expression, blink, look, False)
        if expression in ("happy", "groom", "play", "eat"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(240, 130, 146, 58))
            p.drawEllipse(QPointF(-34.0, 15.0), 8.5, 4.5)
            p.drawEllipse(QPointF(38.0, 15.0), 8.5, 4.5)
        p.restore()

    @classmethod
    def _draw_bowtie(cls, p: QPainter, x: float, y: float, tilt: float = 0.0, scale: float = 1.0):
        p.save()
        p.translate(x, y)
        p.rotate(tilt)
        p.scale(scale, scale)
        wing = QPainterPath()
        wing.moveTo(-3.0, -6.0)
        wing.cubicTo(-8.0, -11.0, -18.0, -15.0, -25.0, -12.0)
        wing.cubicTo(-29.0, -9.0, -29.0, 9.0, -25.0, 12.0)
        wing.cubicTo(-18.0, 15.0, -8.0, 11.0, -3.0, 6.0)
        wing.closeSubpath()
        dots = [(-9.0, -8.0, 2.1), (-18.0, -9.0, 2.0), (-24.0, -3.0, 1.8), (-13.0, 0.0, 2.2), (-22.0, 4.0, 1.9), (-8.0, 8.0, 2.0), (-18.0, 8.0, 2.1), (-26.0, 9.0, 1.4)]
        for side in (-1.0, 1.0):
            p.save()
            p.scale(side, 1.0)
            grad = QLinearGradient(0, -14.0, 0, 14.0)
            grad.setColorAt(0.0, QColor(Art.BOW_LIGHT))
            grad.setColorAt(0.45, QColor(Art.BOW_MID))
            grad.setColorAt(1.0, QColor(Art.BOW_LOW))
            p.setPen(qpen(Art.BOW_EDGE, 2.1))
            p.setBrush(QBrush(grad))
            p.drawPath(wing)
            p.save()
            p.setClipPath(wing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 238))
            for dx, dy, r in dots:
                p.drawEllipse(QPointF(dx, dy), r, r)
            fold_grad = QLinearGradient(-27.0, 0.0, -3.0, 0.0)
            fold_grad.setColorAt(0.0, QColor(10, 60, 90, 0))
            fold_grad.setColorAt(1.0, QColor(10, 60, 90, 72))
            p.setBrush(QBrush(fold_grad))
            p.drawPath(wing)
            p.restore()
            fold = QPainterPath()
            fold.moveTo(-4.0, -5.0)
            fold.quadTo(-9.0, 0.0, -4.0, 5.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(qpen(Art.BOW_DARK, 1.6, 200))
            p.drawPath(fold)
            p.restore()
        kgrad = QLinearGradient(0, -10.0, 0, 10.0)
        kgrad.setColorAt(0.0, QColor("#3F9FCB"))
        kgrad.setColorAt(1.0, QColor("#2479A2"))
        p.setPen(qpen(Art.BOW_EDGE, 2.1))
        p.setBrush(QBrush(kgrad))
        p.drawRoundedRect(QRectF(-6.5, -10.0, 13.0, 20.0), 5.0, 5.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawEllipse(QPointF(0.0, 1.6), 1.9, 1.9)
        p.setBrush(QColor(255, 255, 255, 85))
        p.drawEllipse(QPointF(-2.0, -4.2), 1.8, 2.8)
        p.restore()

    @classmethod
    def _draw_bowl(cls, p: QPainter):
        cx, rim = 86.0, -24.0
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(30, 24, 20, 36))
        p.drawEllipse(QPointF(cx, 1.0), 37.0, 8.0)
        body = QPainterPath()
        body.moveTo(cx - 31.0, rim)
        body.cubicTo(cx - 29.0, rim + 17.0, cx - 20.0, 2.0, cx - 8.0, 3.0)
        body.lineTo(cx + 8.0, 3.0)
        body.cubicTo(cx + 20.0, 2.0, cx + 29.0, rim + 17.0, cx + 31.0, rim)
        body.closeSubpath()
        grad = QLinearGradient(0, rim, 0, 4.0)
        grad.setColorAt(0.0, QColor("#FFF9F0"))
        grad.setColorAt(0.7, QColor("#EADFD0"))
        grad.setColorAt(1.0, QColor("#CFC2B1"))
        p.setPen(qpen(Art.OUTLINE, 2.4))
        p.setBrush(QBrush(grad))
        p.drawPath(body)
        p.save()
        p.setClipPath(body)
        band = QLinearGradient(cx - 30.0, 0.0, cx + 30.0, 0.0)
        band.setColorAt(0.0, QColor("#74C9E7"))
        band.setColorAt(0.5, QColor("#41ACDA"))
        band.setColorAt(1.0, QColor("#2C8BB7"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(band))
        p.drawRect(QRectF(cx - 36.0, rim + 6.5, 72.0, 12.0))
        p.setBrush(QColor(255, 255, 255, 228))
        band_y = rim + 12.6
        p.drawEllipse(QPointF(cx, band_y + 1.8), 4.2, 3.1)
        for dx, dy in ((-5.2, -0.8), (-2.0, -2.9), (2.0, -2.9), (5.2, -0.8)):
            p.drawEllipse(QPointF(cx + dx, band_y + dy), 1.4, 1.7)
        p.restore()
        p.setPen(qpen(Art.OUTLINE, 2.4))
        p.setBrush(QColor("#C1E8F3"))
        p.drawEllipse(QPointF(cx, rim), 31.0, 9.0)
        p.setPen(qpen(Art.OUTLINE, 1.7))
        p.setBrush(QColor("#8B5A37"))
        p.drawEllipse(QPointF(cx, rim), 26.2, 6.4)
        p.setPen(Qt.PenStyle.NoPen)
        kibble = [(-16.0, -1.0, "#B67C45", 4.0), (-8.0, -3.2, "#9A6537", 4.3), (-1.0, -1.6, "#A9703E", 4.2), (7.0, -3.4, "#B98048", 4.0), (15.0, -0.8, "#986234", 4.1), (10.0, 2.5, "#AD7440", 3.5), (-13.0, 2.4, "#A66D3B", 3.7)]
        for dx, dy, col, r in kibble:
            p.setBrush(QColor(col))
            p.drawEllipse(QPointF(cx + dx, rim + dy), r, r * 0.8)
            p.setBrush(QColor(255, 220, 170, 78))
            p.drawEllipse(QPointF(cx + dx - 1.0, rim + dy - 1.2), r * 0.38, r * 0.26)
        p.restore()

    @classmethod
    def _draw_groom_paw(cls, p: QPainter, bx: float, by: float, t: float):
        cyc = (math.sin(t * 3.6) + 1.0) * 0.5
        target = (44.0 + 10.0 * cyc, -154.0 + 25.0 * cyc + by)
        shoulder = (26.0 + bx, -56.0 + by)
        p0 = shoulder
        p3 = target
        p1 = (shoulder[0] + 22.0, shoulder[1] - 24.0)
        p2 = (target[0] - 22.0, target[1] + 20.0)
        path = QPainterPath()
        path.moveTo(*p0)
        path.cubicTo(*p1, *p2, *p3)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.OUTLINE, 15.0))
        p.drawPath(path)
        p.setPen(qpen(Art.FUR_MID, 10.5))
        p.drawPath(path)
        p.save()
        p.translate(*target)
        p.rotate(-25.0 + 30.0 * cyc)
        grad = QLinearGradient(0, -9.0, 0, 9.0)
        grad.setColorAt(0.0, QColor(Art.PAW_TOP))
        grad.setColorAt(1.0, QColor(Art.PAW_LOW))
        p.setPen(qpen(Art.OUTLINE, 2.3))
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(0, 0), 11.6, 8.8)
        p.setPen(qpen(Art.OUTLINE, 1.5, 200))
        p.drawLine(QPointF(-1.0, -5.0), QPointF(-1.6, 1.0))
        p.drawLine(QPointF(2.6, -5.4), QPointF(2.2, 1.2))
        p.drawLine(QPointF(-4.6, -4.2), QPointF(-5.0, 0.8))
        p.restore()
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#FFFFFF", 1.8, 150))
        arc = QPainterPath()
        arc.moveTo(target[0] - 16.0, target[1] - 14.0)
        arc.quadTo(target[0] - 8.0, target[1] - 22.0, target[0] + 3.0, target[1] - 20.0)
        p.drawPath(arc)
        p.restore()

    @classmethod
    def _draw_windup_mouse(cls, p: QPainter, t: float):
        mx = 162.0 + 25.0 * math.sin(t * 3.1) + 9.0 * math.sin(t * 7.3 + 0.6)
        hop = max(0.0, math.sin(t * 5.2 + 0.3)) * 11.0
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(28, 22, 18, 38))
        p.drawEllipse(QPointF(mx, -1.0), 25.0 - 3.0 * hop / 11.0, 5.2)
        p.restore()
        p.save()
        p.translate(mx, -hop)
        p.rotate(6.0 * math.sin(t * 5.2 + 0.8))
        tail = QPainterPath()
        tail.moveTo(-20.0, -12.0)
        tail.cubicTo(-34.0, -15.0, -40.0, -3.0, -30.0, 0.0)
        tail.cubicTo(-23.0, 2.0, -21.0, -7.0, -27.0, -8.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.MOUSE_DARK, 2.6))
        p.drawPath(tail)
        body = QPainterPath()
        body.moveTo(-21.0, -12.0)
        body.cubicTo(-21.0, -25.0, -2.0, -27.0, 10.0, -21.0)
        body.cubicTo(20.0, -18.0, 26.0, -14.0, 31.0, -11.0)
        body.cubicTo(26.0, -8.0, 20.0, -6.0, 10.0, -5.0)
        body.cubicTo(-2.0, -3.0, -21.0, -3.0, -21.0, -12.0)
        body.closeSubpath()
        grad = QLinearGradient(0, -26.0, 0, -2.0)
        grad.setColorAt(0.0, QColor("#B8BDC4"))
        grad.setColorAt(0.55, QColor(Art.MOUSE))
        grad.setColorAt(1.0, QColor("#6E737A"))
        p.setPen(qpen(Art.MOUSE_DARK, 2.2))
        p.setBrush(QBrush(grad))
        p.drawPath(body)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(225, 229, 234, 70))
        p.drawEllipse(QPointF(-4.0, -11.0), 13.0, 4.5)
        p.setPen(qpen(Art.MOUSE_DARK, 2.0))
        p.setBrush(QColor("#969CA3"))
        p.drawEllipse(QPointF(-7.0, -23.0), 8.2, 8.2)
        p.setBrush(QColor("#E6A7A5"))
        p.drawEllipse(QPointF(-6.5, -22.5), 4.8, 4.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1E2228"))
        p.drawEllipse(QPointF(11.0, -16.0), 2.2, 2.5)
        p.setBrush(QColor(255, 255, 255, 232))
        p.drawEllipse(QPointF(10.2, -16.8), 0.8, 0.8)
        p.setBrush(QColor("#E6959B"))
        p.drawEllipse(QPointF(30.5, -11.0), 2.1, 1.8)
        p.setPen(qpen("#EDE8DE", 1.1, 200))
        p.drawLine(QPointF(25.0, -11.5), QPointF(41.0, -16.0))
        p.drawLine(QPointF(26.0, -10.0), QPointF(43.0, -8.0))
        p.save()
        p.translate(-2.0, -23.0)
        p.rotate(t * 8.5)
        key_grad = QLinearGradient(-12.0, -20.0, 12.0, 2.0)
        key_grad.setColorAt(0.0, QColor("#FFE08A"))
        key_grad.setColorAt(0.5, QColor(Art.GOLD))
        key_grad.setColorAt(1.0, QColor("#C9922E"))
        p.setPen(qpen(Art.GOLD_DARK, 1.9))
        p.setBrush(QBrush(key_grad))
        p.drawRoundedRect(QRectF(-2.8, -16.5, 5.6, 18.0), 2.4, 2.4)
        p.drawEllipse(QPointF(-7.4, -20.5), 6.0, 5.2)
        p.drawEllipse(QPointF(7.4, -20.5), 6.0, 5.2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#9A6B18"))
        p.drawEllipse(QPointF(-7.4, -20.5), 2.2, 1.9)
        p.drawEllipse(QPointF(7.4, -20.5), 2.2, 1.9)
        p.setBrush(QColor(255, 255, 255, 110))
        p.drawEllipse(QPointF(-9.5, -22.5), 1.7, 1.2)
        p.restore()
        p.restore()

    @classmethod
    def _draw_sleep(cls, p: QPainter, t: float):
        breath = math.sin(t * 1.7)
        p.save()
        p.translate(-12.0, -2.0)
        p.scale(1.0, 1.0 + 0.028 * breath)
        p.translate(12.0, 2.0)
        body = cls.ellipse_path(-12.0, -43.0, 88.0, 38.0)
        for pts in (
            [(-94.0, -45.0), (-106.0, -43.0), (-88.0, -33.0)],
            [(-63.0, -75.0), (-70.0, -90.0), (-51.0, -77.0)],
            [(-22.0, -79.0), (-26.0, -92.0), (-8.0, -80.0)],
            [(16.0, -72.0), (18.0, -84.0), (32.0, -68.0)],
        ):
            body = body.united(cls.poly_path(pts))
        p.setPen(qpen(Art.OUTLINE, 2.7))
        p.setBrush(QBrush(cls.fur_gradient(-92.0, -2.0)))
        p.drawPath(body)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 24))
        p.drawEllipse(QPointF(-22.0, -66.0), 50.0, 11.0)
        for p0, p1, p2, p3, width in (
            ((-76.0, -65.0), (-80.0, -54.0), (-76.0, -40.0), (-66.0, -28.0), 10.0),
            ((-54.0, -74.0), (-56.0, -60.0), (-50.0, -44.0), (-38.0, -30.0), 11.0),
            ((-30.0, -78.0), (-30.0, -62.0), (-22.0, -45.0), (-10.0, -30.0), 11.0),
            ((-6.0, -76.0), (-6.0, -62.0), (0.0, -46.0), (8.0, -35.0), 9.0),
            ((16.0, -70.0), (16.0, -60.0), (20.0, -50.0), (26.0, -42.0), 8.0),
        ):
            cls.tapered(p, p0, p1, p2, p3, width, Art.FUR_DARK, alpha=185, power=0.75)
        p.restore()

        pts = (
            (-92.0, -48.0 + 1.5 * breath),
            (-106.0 + 2.0 * breath, -8.0),
            (-36.0, 9.0 + breath),
            (42.0 + 2.0 * breath, 1.0),
        )
        thick = 23.0
        path = QPainterPath()
        path.moveTo(*pts[0])
        path.cubicTo(*pts[1], *pts[2], *pts[3])
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen(Art.OUTLINE, thick + 4.6))
        p.drawPath(path)
        p.setPen(QPen(QBrush(cls.fur_gradient(-110.0, 20.0)), thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        for u in (0.26, 0.50, 0.74):
            x, y = cubic_point(*pts, u)
            tx, ty = cubic_tangent(*pts, u)
            length = math.hypot(tx, ty) or 1.0
            nx, ny = -ty / length, tx / length
            half = thick * 0.37
            p.setPen(QPen(qcolor(Art.FUR_DARK, 195), 6.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            p.drawLine(QPointF(x - nx * half, y - ny * half), QPointF(x + nx * half, y + ny * half))
        tip_a = cubic_point(*pts, 0.92)
        tip_b = cubic_point(*pts, 0.988)
        p.setPen(QPen(qcolor(Art.FUR_DARK, 215), thick - 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(*tip_a), QPointF(*tip_b))

        for cx, cy, rx, ry, rot in ((42.0, -7.0, 13.0, 8.0, -8.0), (66.0, -6.0, 12.0, 7.5, 8.0)):
            p.save()
            p.translate(cx, cy)
            p.rotate(rot)
            grad = QLinearGradient(0, -ry, 0, ry)
            grad.setColorAt(0.0, QColor(Art.PAW_TOP))
            grad.setColorAt(1.0, QColor(Art.PAW_LOW))
            p.setPen(qpen(Art.OUTLINE, 2.3))
            p.setBrush(QBrush(grad))
            p.drawEllipse(QPointF(0, 0), rx, ry)
            p.setPen(qpen(Art.OUTLINE, 1.5, 200))
            p.drawLine(QPointF(1.0, -4.0), QPointF(1.6, 1.8))
            p.drawLine(QPointF(5.0, -3.8), QPointF(5.4, 1.4))
            p.restore()

        cls._draw_bowtie(p, 6.0, -43.0 + 0.8 * breath, -20.0, 0.94)
        cls._draw_head(
            p, 56.0 + 1.2 * breath, -57.0 + 1.4 * breath, 16.0 + 1.5 * breath, "sleep", t,
            (0.0, 0.0), 1.0, 0.0, 0.0, math.sin(t * 1.1 + 0.4), math.sin(t * 1.0 + 1.8), False,
        )

@dataclass(slots=True)
class Heart:
    x: float
    y: float
    vx: float
    vy: float
    size: float
    age: float
    life: float
    color: str
    phase: float
    spin: float


def paint_heart(p: QPainter, cx: float, cy: float, size: float, angle: float, color: str, alpha: float):
    if alpha <= 0.01 or size <= 0.2:
        return
    s = size * 0.5
    p.save()
    p.translate(cx, cy)
    p.rotate(angle)
    path = QPainterPath()
    path.moveTo(0.0, 0.95 * s)
    path.cubicTo(-0.25 * s, 0.65 * s, -1.05 * s, 0.25 * s, -1.05 * s, -0.3 * s)
    path.cubicTo(-1.05 * s, -0.82 * s, -0.45 * s, -1.02 * s, 0.0, -0.45 * s)
    path.cubicTo(0.45 * s, -1.02 * s, 1.05 * s, -0.82 * s, 1.05 * s, -0.3 * s)
    path.cubicTo(1.05 * s, 0.25 * s, 0.25 * s, 0.65 * s, 0.0, 0.95 * s)
    path.closeSubpath()
    p.setPen(qpen("#B83E61", max(1.2, size * 0.085), int(235 * alpha)))
    p.setBrush(qcolor(color, int(245 * alpha)))
    p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, int(115 * alpha)))
    p.drawEllipse(QPointF(-0.46 * s, -0.52 * s), 0.24 * s, 0.14 * s)
    p.restore()


def paint_paw(p: QPainter, x: float, y: float, scale: float, color: QColor):
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(x, y + 2.0 * scale), 7.0 * scale, 5.5 * scale)
    for dx, dy, rx, ry in ((-8.0, -4.0, 2.8, 3.5), (-3.0, -8.0, 3.0, 3.8), (3.0, -8.0, 3.0, 3.8), (8.0, -4.0, 2.8, 3.5)):
        p.drawEllipse(QPointF(x + dx * scale, y + dy * scale), rx * scale, ry * scale)
    p.restore()


def make_app_icon() -> QIcon:
    if TRAY_ICON_PATH.exists():
        source = QPixmap(str(TRAY_ICON_PATH))
        if not source.isNull():
            icon = QIcon()
            for size in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(
                    source.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
            return icon
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    bg = QLinearGradient(0, 0, 0, 64)
    bg.setColorAt(0.0, QColor("#E8F7FE"))
    bg.setColorAt(1.0, QColor("#BCE3F4"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(bg))
    p.drawRoundedRect(QRectF(2, 2, 60, 60), 17, 17)
    outline = qpen(Art.OUTLINE, 2.4)
    for side in (-1.0, 1.0):
        ear = QPainterPath()
        ear.moveTo(32.0 + side * 5.0, 27.0)
        ear.lineTo(32.0 + side * 20.0, 9.0)
        ear.lineTo(32.0 + side * 24.0, 30.0)
        ear.closeSubpath()
        p.setPen(outline)
        p.setBrush(QColor("#958E87"))
        p.drawPath(ear)
        inner = QPainterPath()
        inner.moveTo(32.0 + side * 10.5, 24.5)
        inner.lineTo(32.0 + side * 18.5, 14.0)
        inner.lineTo(32.0 + side * 20.5, 26.5)
        inner.closeSubpath()
        p.setBrush(QColor("#E7A29B"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(inner)
    head_grad = QLinearGradient(0, 10, 0, 48)
    head_grad.setColorAt(0.0, QColor(Art.FUR_TOP))
    head_grad.setColorAt(1.0, QColor("#8F8881"))
    p.setPen(outline)
    p.setBrush(QBrush(head_grad))
    p.drawEllipse(QPointF(32.0, 29.0), 22.5, 19.5)
    p.setPen(qpen("#625B55", 2.2, 190))
    p.drawLine(QPointF(32.0, 12.5), QPointF(32.0, 20.5))
    p.drawLine(QPointF(26.0, 14.0), QPointF(27.2, 20.0))
    p.drawLine(QPointF(38.0, 14.0), QPointF(36.8, 20.0))
    for ex in (23.5, 40.5):
        p.setPen(qpen(Art.IRIS_EDGE, 2.0))
        p.setBrush(QColor("#5FB8DA"))
        p.drawEllipse(QPointF(ex, 29.0), 4.8, 5.4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(Art.PUPIL))
        p.drawEllipse(QPointF(ex + (0.6 if ex < 32 else -0.6), 29.0), 2.2, 3.2)
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawEllipse(QPointF(ex - 1.3, 27.4), 1.25, 1.4)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(Art.NOSE))
    nose = QPainterPath()
    nose.moveTo(29.0, 33.5)
    nose.lineTo(35.0, 33.5)
    nose.lineTo(32.0, 36.8)
    nose.closeSubpath()
    p.drawPath(nose)
    p.setPen(qpen(Art.MOUTH, 1.3))
    p.setBrush(Qt.BrushStyle.NoBrush)
    mouth = QPainterPath()
    mouth.moveTo(32.0, 36.8)
    mouth.quadTo(29.5, 39.5, 27.0, 37.8)
    mouth.moveTo(32.0, 36.8)
    mouth.quadTo(34.5, 39.5, 37.0, 37.8)
    p.drawPath(mouth)
    p.setPen(qpen(Art.BOW_EDGE, 1.8))
    p.setBrush(QColor("#47B2DE"))
    left_wing = QPainterPath()
    left_wing.moveTo(31.0, 53.0)
    left_wing.lineTo(14.5, 47.0)
    left_wing.quadTo(12.0, 53.0, 14.5, 59.0)
    left_wing.closeSubpath()
    p.drawPath(left_wing)
    right_wing = QPainterPath()
    right_wing.moveTo(33.0, 53.0)
    right_wing.lineTo(49.5, 47.0)
    right_wing.quadTo(52.0, 53.0, 49.5, 59.0)
    right_wing.closeSubpath()
    p.drawPath(right_wing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 240))
    for dx, dy in ((21.0, 52.0), (25.0, 56.5), (43.0, 52.0), (39.0, 56.5)):
        p.drawEllipse(QPointF(dx, dy), 1.6, 1.6)
    p.setPen(qpen(Art.BOW_EDGE, 1.8))
    p.setBrush(QColor("#2B89B6"))
    p.drawRoundedRect(QRectF(28.5, 47.0, 7.0, 12.0), 3.0, 3.0)
    p.end()
    return QIcon(pix)


class PurrPlayer:
    def __init__(self):
        self._last_play = 0.0
        self._winsound = None
        self._path = self._ensure_wav()
        if sys.platform == "win32":
            try:
                import winsound
                self._winsound = winsound
            except Exception:
                self._winsound = None

    @staticmethod
    def _synthesize(path: Path):
        sr, dur = 22050, 2.1
        n = int(sr * dur)
        rng = random.Random(19)
        samples = []
        low = 0.0
        for i in range(n):
            t = i / sr
            pulse = (0.5 + 0.5 * math.sin(2.0 * math.pi * 23.0 * t - 0.5)) ** 1.5
            breath = 0.55 + 0.45 * math.sin(2.0 * math.pi * 0.9 * t + 0.6)
            vib = 1.0 + 0.018 * math.sin(2.0 * math.pi * 4.3 * t)
            carrier = (
                0.58 * math.sin(2.0 * math.pi * 53.0 * t * vib)
                + 0.24 * math.sin(2.0 * math.pi * 79.5 * t * vib + 0.4)
                + 0.16 * math.sin(2.0 * math.pi * 106.0 * t * vib + 1.1)
            )
            low += 0.10 * (rng.uniform(-1.0, 1.0) - low)
            value = (pulse * breath) * (0.56 * carrier + 0.22 * low) + 0.10 * (1.0 - pulse) * low
            fade = min(1.0, t / 0.2, (dur - t) / 0.35)
            samples.append(int(clamp(value * fade * 1.0, -1.0, 1.0) * 32767))
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(sr)
            wav.writeframes(struct.pack("<%dh" % n, *samples))

    def _ensure_wav(self):
        path = Path(tempfile.gettempdir()) / "desktop-little-kitten-purr-v3.wav"
        try:
            if not path.exists() or path.stat().st_size < 60000:
                self._synthesize(path)
            return path
        except Exception:
            return None

    def play(self):
        now = time.perf_counter()
        if now - self._last_play < 0.7:
            return
        self._last_play = now
        if self._path is None or self._winsound is None:
            return
        try:
            self._winsound.PlaySound(
                str(self._path),
                self._winsound.SND_FILENAME | self._winsound.SND_ASYNC | self._winsound.SND_NODEFAULT,
            )
        except Exception:
            pass

    def stop(self):
        if self._winsound is not None:
            try:
                self._winsound.PlaySound(None, self._winsound.SND_PURGE)
            except Exception:
                pass


class MicListener(QObject):
    loud_detected = pyqtSignal(float)
    error_occurred = pyqtSignal(str)

    def __init__(self, threshold: float = MIC_THRESHOLD, parent=None):
        super().__init__(parent)
        self.threshold = float(threshold)
        self.enabled = False
        self.last_error = ""
        self._stream = None
        self._lock = threading.Lock()
        self._above_blocks = 0
        self._last_trigger = 0.0
        self._level = 0.0

    @property
    def level(self) -> float:
        with self._lock:
            return self._level

    def start(self) -> bool:
        return self.set_enabled(True)

    def stop(self):
        self.set_enabled(False)

    def set_enabled(self, enabled: bool) -> bool:
        if not enabled:
            self.enabled = False
            self._close_stream()
            with self._lock:
                self._above_blocks = 0
                self._level = 0.0
            return True
        if self._stream is not None and self.enabled:
            return True
        try:
            stream = self._open_stream()
        except Exception as exc:
            self.enabled = False
            self._stream = None
            self.last_error = f"Не удалось открыть микрофон: {exc}"
            self.error_occurred.emit(self.last_error)
            return False
        self._stream = stream
        self.enabled = True
        self.last_error = ""
        with self._lock:
            self._above_blocks = 0
            self._level = 0.0
            self._last_trigger = 0.0
        return True

    def _open_stream(self):
        if sd is None:
            raise RuntimeError("библиотека sounddevice не установлена (pip install sounddevice numpy)")
        try:
            devices = sd.query_devices()
            inputs = [index for index, dev in enumerate(devices) if dev.get("max_input_channels", 0) > 0]
        except Exception as exc:
            raise RuntimeError(str(exc)) from exc
        if not inputs:
            raise RuntimeError("микрофон не найден в системе")
        try:
            default_in = sd.default.device[0]
        except Exception:
            default_in = None
        ordered = []
        if default_in in inputs:
            ordered.append(default_in)
        for index in inputs:
            if index not in ordered:
                ordered.append(index)
        variants = []
        for dev in ordered[:4]:
            for samplerate in (44100, 48000, 32000, 16000):
                variants.append((samplerate, dev))
        variants.extend([(44100, None), (48000, None)])
        last_exc = None
        for samplerate, dev in variants:
            kwargs = dict(samplerate=samplerate, channels=1, dtype="float32", blocksize=1024, callback=self._callback)
            if dev is not None:
                kwargs["device"] = dev
            stream = None
            try:
                stream = sd.InputStream(**kwargs)
                stream.start()
                return stream
            except Exception as exc:
                last_exc = exc
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        raise RuntimeError(str(last_exc))

    def _close_stream(self):
        stream = self._stream
        self._stream = None
        if stream is None:
            return
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    def _callback(self, indata, frames, time_info, status):
        try:
            block = indata[:, 0] if getattr(indata, "ndim", 1) > 1 else indata
        except Exception:
            return
        self._process_block(block)

    def _process_block(self, block, now: float | None = None):
        now = time.perf_counter() if now is None else now
        try:
            arr = np.asarray(block, dtype=np.float64)
            if arr.ndim > 1:
                arr = arr[:, 0]
            rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0
        except Exception:
            return
        trigger = False
        with self._lock:
            self._level = max(rms, self._level * 0.80)
            if self.enabled and rms >= self.threshold:
                self._above_blocks += 1
                if self._above_blocks >= 2 and now - self._last_trigger >= 3.0:
                    trigger = True
                    self._last_trigger = now
                    self._above_blocks = 0
            else:
                self._above_blocks = 0
        if trigger:
            self.loud_detected.emit(rms)


class NoteWindow(QWidget):
    closed = pyqtSignal(object)
    NOTE_W, NOTE_H = 344, 148
    CARD = QRectF(20.0, 14.0, 304.0, 100.0)

    def __init__(self, phrase: str, avail, side: str, y: int, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowIcon(make_app_icon())
        self.setFixedSize(self.NOTE_W, self.NOTE_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.phrase = phrase
        self.avail = avail
        self.side = side
        self.shown_x = float(avail.left() - 8 if side == "left" else avail.right() - self.NOTE_W + 8)
        self.hidden_x = float(avail.left() - self.NOTE_W - 10 if side == "left" else avail.right() + 10)
        self.y = int(clamp(y, avail.top() + 8, avail.bottom() - self.NOTE_H - 8))
        self.age = 0.0
        self.hold = 6.6
        self.closing = False
        self.close_t = 0.0
        self.slide = 0.0
        self._last = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.move(round(self.hidden_x), self.y)
        self._timer.start()

    def _tick(self):
        now = time.perf_counter()
        dt = clamp(now - self._last, 0.0, 0.05)
        self._last = now
        self.age += dt
        if self.closing:
            self.close_t += dt
            u = clamp(self.close_t / 0.42, 0.0, 1.0)
            self.slide = 1.0 - smoothstep(0.0, 1.0, u)
            if u >= 1.0:
                self._finish()
                return
        else:
            self.slide = ease_out_cubic(clamp(self.age / 0.55, 0.0, 1.0))
            if self.age >= 0.55 + self.hold:
                self.closing = True
                self.close_t = 0.0
        self.move(round(lerp(self.hidden_x, self.shown_x, self.slide)), self.y)
        self.update()

    def dismiss(self):
        if not self.closing:
            self.closing = True
            self.close_t = 0.0

    def _finish(self):
        self._timer.stop()
        self.closed.emit(self)
        self.close()

    def close_immediately(self):
        self._timer.stop()
        self.close()

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self.dismiss()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rot = -1.8 if self.side == "left" else 1.8
        p.translate(self.NOTE_W / 2.0, self.NOTE_H / 2.0)
        p.rotate(rot)
        p.translate(-self.NOTE_W / 2.0, -self.NOTE_H / 2.0)
        card = self.CARD
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(25, 20, 16, 58))
        p.drawRoundedRect(card.translated(0.0, 4.0), 12.0, 12.0)
        paper = QLinearGradient(0.0, card.top(), 0.0, card.bottom())
        paper.setColorAt(0.0, QColor("#FFFAEC"))
        paper.setColorAt(1.0, QColor("#F6E9D1"))
        p.setPen(qpen("#D5C19E", 1.8))
        p.setBrush(QBrush(paper))
        p.drawRoundedRect(card, 12.0, 12.0)
        clip = QPainterPath()
        clip.addRoundedRect(card, 12.0, 12.0)
        p.save()
        p.setClipPath(clip)
        p.setPen(qpen("#E2D2B4", 1.0, 170))
        for yy in (card.top() + 36.0, card.top() + 60.0, card.top() + 84.0):
            p.drawLine(QPointF(card.left() + 14.0, yy), QPointF(card.right() - 14.0, yy))
        p.restore()
        p.save()
        p.translate(self.NOTE_W / 2.0, card.top() + 2.0)
        p.rotate(-3.0 if self.side == "left" else 3.0)
        tape = QRectF(-34.0, -8.0, 68.0, 16.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(88, 184, 221, 235))
        p.drawRoundedRect(tape, 2.0, 2.0)
        p.save()
        tape_clip = QPainterPath()
        tape_clip.addRoundedRect(tape, 2.0, 2.0)
        p.setClipPath(tape_clip)
        p.setBrush(QColor(255, 255, 255, 235))
        for dx, dy, r in ((-27.0, -2.0, 2.5), (-15.0, 3.5, 2.2), (-3.0, -3.5, 2.6), (9.0, 2.5, 2.2), (21.0, -2.5, 2.5), (29.0, 4.0, 1.8)):
            p.drawEllipse(QPointF(dx, dy), r, r)
        p.restore()
        p.restore()
        paint_paw(p, card.right() - 24.0, card.bottom() - 18.0, 0.62, QColor(125, 100, 80, 115))
        font = make_font(20, QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor("#493A31"))
        p.drawText(card.adjusted(16.0, 12.0, -16.0, -12.0), int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self.phrase)
        p.end()


class NoteManager(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.rng = random.Random()
        self.current: NoteWindow | None = None
        self.last_phrase: str | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._auto_note)
        self._schedule_next()

    def _schedule_next(self):
        self._timer.start(self.rng.randint(60, 120) * 1000)

    def _auto_note(self):
        self.show_note(force=False)
        self._schedule_next()

    def _pick_phrase(self) -> str:
        choices = [phrase for phrase in NOTE_PHRASES if phrase != self.last_phrase] or list(NOTE_PHRASES)
        self.last_phrase = self.rng.choice(choices)
        return self.last_phrase

    def _new_geometry(self):
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        side = self.rng.choice(("left", "right"))
        low = avail.top() + 70
        high = avail.bottom() - NoteWindow.NOTE_H - 70
        y = self.rng.randint(int(low), int(max(low, high)))
        return avail, side, y

    def show_note(self, force: bool = False):
        if self.current is not None and self.current.isVisible():
            if not force:
                return
            self.current.dismiss()
            QTimer.singleShot(460, self._spawn_note)
            return
        self._spawn_note()

    def _spawn_note(self):
        if self.current is not None and self.current.isVisible():
            self.current.dismiss()
        avail, side, y = self._new_geometry()
        phrase = self._pick_phrase()
        note = NoteWindow(phrase, avail, side, y)
        note.closed.connect(self._on_note_closed)
        self.current = note
        note.show()

    def _on_note_closed(self, note):
        if note is self.current:
            self.current = None

    def close_all(self):
        self._timer.stop()
        if self.current is not None:
            self.current.close_immediately()
            self.current = None


class KittenWindow(QWidget):
    purr_requested = pyqtSignal()
    context_menu_requested = pyqtSignal(QPoint)
    toys_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(WIN_W, WIN_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWindowIcon(make_app_icon())
        self.setToolTip("Хионг. Нажмите, чтобы погладить и услышать мурчание.")

        self._sprites: dict[str, QPixmap] = {}
        self._sprite_aspect: dict[str, float] = {}
        self._sprite_cache: dict[tuple[str, int], QPixmap] = {}
        self._load_sprites()
        self.happy_started_at = -10.0
        self._click_fx: tuple[float, float, float] | None = None

        self.toy: str | None = None
        self.ball: dict | None = None
        self.stick: dict | None = None
        self.bed: dict | None = None
        self.toy_bounds: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self.chase_kind = "cursor"
        self.toy_target = QPointF(0.0, 0.0)
        self.toy_resume_at = -1.0
        self.toy_chase_pause_until = 0.0
        self.sleep_on_bed = False
        self.wake_shake_until = -1.0
        self.overlay = None
        self.dock = None
        self.toys_enabled = True
        self._overlay_was_active = False

        self.rng = random.Random()
        self.t = 0.0
        self.state_time = 0.0
        self.phase = 0.0
        self.state = State.IDLE
        self.facing = 1
        primary = QApplication.primaryScreen().availableGeometry()
        self.cx = float(primary.center().x() + 250)
        self.cy = float(primary.bottom() - 30.0)
        self.target = QPointF(self.cx, self.cy)

        self.blink = 0.0
        self._next_blink = self.rng.uniform(1.2, 3.6)
        self._blink_start = -10.0
        self.happy_until = -1.0
        self.welcome_until = -1.0
        self._groom_start_puff = 1.0

        self.hearts: list[Heart] = []
        self.heart_schedule: list[tuple[float, int]] = []

        self._walks_since_rest = 0
        self._plays_since_sleep = 0
        self._rest_cycle = self.rng.randint(2, 3)
        self.next_action = State.WALK
        self.next_action_at = 0.0
        self._sleep_wake_at = 0.0

        self.chase_cooldown_until = 0.0
        self.no_chase_until = self.t + 2.0
        self.cursor_accum = 0.0
        self.cursor_quiet = 1.0
        self.last_cursor = QCursor.pos()
        self.last_trigger_source = ""

        self._last_clock = time.perf_counter()
        self._clamp_feet_to(primary)
        self._set_state(State.IDLE)
        self._reset_rest_cycle()
        self._schedule_idle_action(delay_bonus=0.8)
        self._move_window()

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _load_sprites(self):
        missing = []
        for name in SPRITE_NAMES:
            pix = QPixmap(str(SPRITE_DIR / f"{name}.png"))
            if pix.isNull():
                missing.append(name)
                continue
            self._sprites[name] = pix
            self._sprite_aspect[name] = pix.width() / float(pix.height())
        if missing:
            raise RuntimeError(f"Не найдены спрайты котёнка: {', '.join(missing)} (папка {SPRITE_DIR})")

    def _screen_for(self, point: QPointF):
        screen = QApplication.screenAt(QPoint(int(point.x()), int(point.y()))) or QApplication.primaryScreen()
        return screen.availableGeometry()

    @staticmethod
    def _feet_bounds(avail):
        left = float(avail.left()) + 360.0
        right = float(avail.right()) - 360.0
        top = float(avail.top()) + 600.0
        bottom = float(avail.bottom()) - 24.0
        if right < left:
            left = right = (avail.left() + avail.right()) / 2.0
        if bottom < top:
            top = bottom = (avail.top() + avail.bottom()) / 2.0
        return left, right, top, bottom

    def _clamp_feet_point(self, x: float, y: float, avail=None):
        if avail is None:
            avail = self._screen_for(QPointF(x, y))
        left, right, top, bottom = self._feet_bounds(avail)
        return clamp(x, left, right), clamp(y, top, bottom), avail

    def _clamp_feet_to(self, avail=None):
        if avail is None:
            avail = self._screen_for(QPointF(self.cx, self.cy))
        self.cx, self.cy, avail = self._clamp_feet_point(self.cx, self.cy, avail)
        return avail

    def _move_window(self):
        self.move(int(round(self.cx - ORIGIN_X)), int(round(self.cy - ORIGIN_Y)))

    def _set_state(self, state: State):
        self.state = state
        self.state_time = 0.0
        if state in (State.WALK, State.CHASE):
            self.phase = 0.0
        if state in (State.IDLE, State.WALK):
            self.blink = 0.0
            self._next_blink = self.t + self.rng.uniform(1.4, 3.8)

    def _reset_rest_cycle(self):
        self._walks_since_rest = 0
        self._plays_since_sleep = 0
        self._rest_cycle = self.rng.randint(2, 3)

    def _schedule_idle_action(self, delay_bonus: float = 0.0, force_walk: bool = False, minimum_delay: float = 0.0):
        if force_walk:
            self.next_action = State.WALK
            delay = self.rng.uniform(3.2, 5.4) + delay_bonus
        elif self._walks_since_rest >= self._rest_cycle:
            self._walks_since_rest = 0
            self._rest_cycle = self.rng.randint(2, 3)
            if self._plays_since_sleep == 0:
                self.next_action = State.PLAY
                self._plays_since_sleep = 1
                delay = self.rng.uniform(2.8, 4.8) + delay_bonus
            else:
                self.next_action = State.SLEEP
                delay = self.rng.uniform(4.5, 7.5) + delay_bonus
        else:
            self.next_action = State.WALK
            self._walks_since_rest += 1
            delay = self.rng.uniform(2.4, 5.0) + delay_bonus
        self.next_action_at = self.t + max(delay, minimum_delay)

    def _enter_idle(self, *, after_chase: bool = False, wake: bool = False, delay_bonus: float = 0.0):
        self._set_state(State.IDLE)
        if wake:
            self._reset_rest_cycle()
        if after_chase:
            self._schedule_idle_action(force_walk=True, delay_bonus=1.0 + delay_bonus)
        else:
            self._schedule_idle_action(delay_bonus=delay_bonus)

    def _start_walk(self):
        self._set_state(State.WALK)
        avail = self._screen_for(QPointF(self.cx, self.cy))
        screens = QApplication.screens()
        if len(screens) > 1 and self.rng.random() < 0.3:
            avail = self.rng.choice(screens).availableGeometry()
        left, right, top, bottom = self._feet_bounds(avail)
        tx, ty = self.cx, self.cy
        for _ in range(12):
            tx = self.rng.uniform(left, right)
            ty = self.rng.uniform(top, bottom)
            if math.hypot(tx - self.cx, ty - self.cy) >= 150.0:
                break
        self.target = QPointF(tx, ty)
        if abs(tx - self.cx) > 4.0:
            self.facing = 1 if tx > self.cx else -1
        self.phase = 0.0

    def _start_play(self):
        avail = self._clamp_feet_to()
        room_right = self.cx + 420.0 <= avail.right()
        room_left = self.cx - 420.0 >= avail.left()
        if room_right and room_left:
            self.facing = self.rng.choice((1, -1))
        elif room_right:
            self.facing = 1
        elif room_left:
            self.facing = -1
        self._set_state(State.PLAY)

    def _start_sleep(self):
        self.sleep_on_bed = False
        self._set_state(State.SLEEP)
        self._sleep_wake_at = self.t + self.rng.uniform(22.0, 34.0)

    def _start_chase(self):
        if self.toy is not None:
            return
        self.chase_kind = "cursor"
        self._set_state(State.CHASE)
        cur = QCursor.pos()
        self.target = QPointF(cur.x(), cur.y() + 60.0)
        self.cursor_accum = 0.0
        self.heart_schedule.clear()

    def _tick(self):
        now = time.perf_counter()
        dt = clamp(now - self._last_clock, 0.0, 0.08)
        self._last_clock = now
        if dt <= 0.0:
            return
        self.t += dt
        self.state_time += dt
        self._update_toys(dt)
        self._update_cursor(dt)
        self._update_state(dt)
        self._update_blink()
        self._update_hearts(dt)
        if self._click_fx is not None and self.t - self._click_fx[2] > 0.46:
            self._click_fx = None
        overlay_needed = self.toy is not None or self.stick is not None or self.ball is not None or self.bed is not None
        if self.overlay is not None and (overlay_needed or self._overlay_was_active):
            self.overlay.update()
        self._overlay_was_active = overlay_needed
        self._move_window()
        self.update()

    def _update_cursor(self, dt: float):
        cur = QCursor.pos()
        dx = cur.x() - self.last_cursor.x()
        dy = cur.y() - self.last_cursor.y()
        moved = math.hypot(dx, dy)
        if moved > 1.2:
            self.cursor_accum += moved
            self.cursor_quiet = 0.0
            self.last_cursor = cur
        else:
            self.cursor_quiet += dt
            if self.cursor_quiet > 0.45:
                self.cursor_accum = max(0.0, self.cursor_accum - 120.0 * dt)

        if self.state == State.SLEEP:
            if self.sleep_on_bed:
                return
            head_x = self.cx + 20.0
            head_y = self.cy - 230.0
            if moved > 3.0 and math.hypot(cur.x() - head_x, cur.y() - head_y) < 220.0:
                self._enter_idle(wake=True, delay_bonus=0.4)
                self.no_chase_until = self.t + 0.9
                self.cursor_accum = 0.0
            return

        if self.toy is not None:
            return
        if self.state not in (State.IDLE, State.WALK):
            return
        if self.t < self.chase_cooldown_until or self.t < self.no_chase_until:
            return
        if self.cursor_quiet >= 0.2 or self.cursor_accum < 130.0:
            return
        target_x, target_y, _ = self._clamp_feet_point(cur.x(), cur.y() + 60.0)
        dist = math.hypot(target_x - self.cx, target_y - self.cy)
        if 165.0 <= dist <= 1600.0:
            if self.state == State.WALK:
                self._walks_since_rest = max(0, self._walks_since_rest - 1)
            self._start_chase()

    def _toy_area(self):
        screen = QApplication.screenAt(QPoint(int(self.cx), int(self.cy - 150))) or QApplication.primaryScreen()
        a = screen.availableGeometry()
        return float(a.left()), float(a.top()), float(a.right()), float(a.bottom())

    def toggle_toy(self, name: str):
        if not getattr(self, "toys_enabled", True):
            return
        if name not in ("ball", "stick", "bed", "laser"):
            return
        if self.toy == name:
            self._stop_toy(notify=True)
            return
        self._stop_toy(notify=False)
        self.toy = name
        self.chase_kind = "cursor"
        self.toy_resume_at = 0.0
        self.toy_chase_pause_until = 0.0
        self.welcome_until = -1.0
        self.toy_bounds = self._toy_area()
        if name == "ball":
            self._spawn_ball()
        elif name == "stick":
            self._throw_stick()
        elif name == "bed":
            self._place_bed()
        self._begin_toy_activity()
        self.toys_changed.emit()
        if self.overlay is not None:
            self.overlay.update()

    def _stop_toy(self, *, notify: bool = True):
        cur = self.toy
        if cur is None:
            return
        old_kind = self.chase_kind
        self.toy = None
        self.chase_kind = "cursor"
        self.toy_resume_at = 0.0
        if cur == "ball":
            self.ball = None
            if self.state == State.CHASE and old_kind == "ball":
                self._enter_idle(wake=True, delay_bonus=0.3)
        elif cur == "laser":
            if self.state == State.CHASE and old_kind == "laser":
                self.happy_started_at = self.t
                self.happy_until = self.t + 1.0
                self._enter_idle(after_chase=True, delay_bonus=0.2)
        elif cur == "stick":
            if self.stick is not None and self.stick.get("phase") in ("flying", "landed", "carried"):
                self.stick = None
            if self.state == State.CHASE and old_kind in ("stick_fetch", "stick_return"):
                self._enter_idle(wake=True, delay_bonus=0.4)
        elif cur == "bed":
            self.bed = None
            if self.state == State.SLEEP and self.sleep_on_bed:
                self.sleep_on_bed = False
                self.wake_shake_until = self.t + 2.0
                self._enter_idle(wake=True, delay_bonus=0.4)
            elif self.state == State.CHASE and old_kind == "bed":
                self._enter_idle(wake=True, delay_bonus=0.4)
        if notify:
            self.toys_changed.emit()
            if self.overlay is not None:
                self.overlay.update()

    def _begin_toy_activity(self):
        if self.toy is None:
            return
        if self.state in (State.IDLE, State.WALK, State.CHASE, State.PLAY):
            if self.state != State.IDLE:
                self.happy_until = -1.0
                self._set_state(State.IDLE)
                self._schedule_idle_action(delay_bonus=0.2)
            self._start_toy_action_if_possible()
        elif self.state == State.SLEEP:
            self._enter_idle(wake=True, delay_bonus=0.2)
            self._start_toy_action_if_possible()

    def _start_toy_action_if_possible(self) -> bool:
        if self.toy is None or self.state not in (State.IDLE, State.WALK):
            return False
        if self.t < self.toy_resume_at:
            return False
        if self.toy == "laser":
            self._start_toy_chase("laser")
            return True
        if self.toy == "ball":
            if self.ball is not None and self.t >= self.toy_chase_pause_until:
                self._start_toy_chase("ball")
                return True
            return False
        if self.toy == "stick":
            s = self.stick
            if s is None:
                return False
            if s["phase"] == "landed":
                self._start_toy_chase("stick_fetch")
                return True
            if s["phase"] == "carried":
                self._start_toy_chase("stick_return")
                return True
            return False
        if self.toy == "bed":
            if self.bed is not None and not self.sleep_on_bed:
                self._start_toy_chase("bed")
                return True
        return False

    def _start_toy_chase(self, kind: str):
        self.chase_kind = kind
        self._set_state(State.CHASE)
        self.phase = 0.0
        if kind == "ball" and self.ball is not None:
            self.toy_target = QPointF(self.ball["x"], self.ball["y"])
        elif kind == "bed" and self.bed is not None:
            self.toy_target = QPointF(self.bed["foot_x"], self.bed["foot_y"])
        elif kind == "stick_fetch" and self.stick is not None:
            self.toy_target = QPointF(self.stick["x"], self.stick["land_y"])
        elif kind == "stick_return" and self.stick is not None:
            self.toy_target = QPointF(self.stick["return_x"], self.stick["return_y"])
        self.cursor_accum = 0.0

    def _spawn_ball(self):
        left, top, right, bottom = self.toy_bounds
        r = 24.0
        x = clamp(self.cx - self.facing * 110.0, left + 110.0 + r, right - 110.0 - r)
        y = clamp(self.cy - 300.0, top + 150.0, max(top + 150.0, bottom - 180.0))
        direction = 1.0 if self.cx < (left + right) / 2.0 else -1.0
        self.ball = {
            "x": x, "y": y,
            "vx": direction * self.rng.uniform(230.0, 310.0),
            "vy": -self.rng.uniform(140.0, 240.0),
            "r": r, "angle": 0.0,
        }

    def _throw_stick(self):
        left, top, right, bottom = self.toy_bounds
        floor_y = bottom - 28.0
        x0 = clamp(self.cx + self.facing * 80.0, left + 80.0, right - 80.0)
        y0 = clamp(self.cy - 190.0, top + 300.0, max(top + 300.0, floor_y - 130.0))
        land_x = clamp(self.cx, left + 210.0, right - 210.0)
        wanted = min(360.0, (right - left) * 0.35)
        for _ in range(18):
            tx = self.rng.uniform(left + 170.0, right - 170.0)
            if abs(tx - self.cx) >= wanted:
                land_x = tx
                break
        else:
            land_x = clamp(self.cx + (320.0 if self.cx < (left + right) / 2.0 else -320.0), left + 170.0, right - 170.0)
        dist = math.hypot(land_x - x0, floor_y - y0)
        flight = clamp(0.95 + dist / 2400.0, 0.95, 1.35)
        g = 1150.0
        vx = (land_x - x0) / flight
        vy = (floor_y - y0 - 0.5 * g * flight * flight) / flight
        cur = QCursor.pos()
        rx, ry, _ = self._clamp_feet_point(cur.x(), cur.y() + 60.0)
        if math.hypot(rx - land_x, ry - floor_y) < 300.0:
            rx, ry, _ = self._clamp_feet_point(self.cx, self.cy)
        self.stick = {
            "phase": "flying", "x": x0, "y": y0, "vx": vx, "vy": vy,
            "land_y": floor_y, "angle": -20.0, "spin": self.rng.uniform(-310.0, 310.0),
            "return_x": rx, "return_y": ry, "fade": 0.0, "flight": flight,
        }

    def _place_bed(self):
        left, top, right, bottom = self.toy_bounds
        bx = clamp(self.cx + self.facing * 90.0, left + 210.0, max(left + 210.0, right - 210.0))
        by = bottom - 26.0
        self.bed = {"cx": bx, "base_y": by, "foot_x": bx, "foot_y": by - 24.0}

    def _update_toys(self, dt: float):
        if self.ball is not None:
            b = self.ball
            r = b["r"]
            left, top, right, bottom = self.toy_bounds
            b["vy"] += 1500.0 * dt
            b["x"] += b["vx"] * dt
            b["y"] += b["vy"] * dt
            floor = bottom - 28.0 - r
            min_x = left + 34.0 + r
            max_x = right - 34.0 - r
            if b["x"] < min_x:
                b["x"] = min_x
                b["vx"] = abs(b["vx"]) * 0.86
            elif b["x"] > max_x:
                b["x"] = max_x
                b["vx"] = -abs(b["vx"]) * 0.86
            min_y = top + 46.0 + r
            if b["y"] < min_y:
                b["y"] = min_y
                b["vy"] = abs(b["vy"]) * 0.82
            if b["y"] >= floor:
                b["y"] = floor
                if b["vy"] > 150.0:
                    b["vy"] = -b["vy"] * 0.72
                elif b["vy"] > 0.0:
                    b["vy"] = 0.0
                b["vx"] *= max(0.0, 1.0 - 0.9 * dt)
            b["angle"] = (b["angle"] + b["vx"] * dt / max(r, 1.0) * 28.0) % 360.0
            if abs(b["vx"]) < 24.0 and abs(b["vy"]) < 24.0:
                b["vx"] = (1.0 if self.rng.random() < 0.5 else -1.0) * self.rng.uniform(170.0, 240.0)
                b["vy"] = -self.rng.uniform(400.0, 500.0)

        if self.stick is not None:
            s = self.stick
            phase = s.get("phase")
            if phase == "flying":
                s["vy"] += 1150.0 * dt
                s["x"] += s["vx"] * dt
                s["y"] += s["vy"] * dt
                s["angle"] += s["spin"] * dt
                if s["y"] >= s["land_y"] and s["vy"] > 0.0:
                    s["y"] = s["land_y"]
                    s["angle"] = 0.0
                    s["phase"] = "landed"
                    if self.toy == "stick" and self.state in (State.IDLE, State.WALK, State.CHASE) and self.t >= self.toy_resume_at:
                        if self.state == State.IDLE:
                            self._start_toy_action_if_possible()
            elif phase == "returned":
                s["fade"] = s.get("fade", 0.0) + dt
                if s["fade"] >= 1.1:
                    self.stick = None

    @staticmethod
    def paint_ball(p: QPainter, x: float, y: float, r: float, angle: float = 0.0, alpha: float = 1.0):
        if alpha <= 0.01:
            return
        p.save()
        p.setOpacity(clamp(alpha, 0.0, 1.0))
        p.translate(x, y)
        p.rotate(angle)
        grad = QRadialGradient(-r * 0.36, -r * 0.42, r * 1.6)
        grad.setColorAt(0.0, QColor("#FFBCC8"))
        grad.setColorAt(0.38, QColor("#FF7892"))
        grad.setColorAt(1.0, QColor("#D53E62"))
        p.setPen(qpen("#7C2638", max(2.2, r * 0.115)))
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(0.0, 0.0), r, r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#B53352", max(1.4, r * 0.07), 120))
        seam = QPainterPath()
        seam.moveTo(-r * 0.78, -r * 0.12)
        seam.cubicTo(-r * 0.28, r * 0.20, r * 0.28, r * 0.20, r * 0.78, -r * 0.12)
        p.drawPath(seam)
        seam2 = QPainterPath()
        seam2.moveTo(-r * 0.16, -r * 0.85)
        seam2.cubicTo(r * 0.30, -r * 0.30, r * 0.30, r * 0.30, -r * 0.16, r * 0.85)
        p.drawPath(seam2)
        paint_paw(p, 0.0, r * 0.10, r * 0.036, QColor(255, 250, 244, 225))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 150))
        p.drawEllipse(QPointF(-r * 0.38, -r * 0.44), r * 0.23, r * 0.12)
        p.restore()

    @staticmethod
    def paint_stick(p: QPainter, x: float, y: float, length: float = 100.0, angle: float = 0.0, alpha: float = 1.0, leaf: bool = True):
        if alpha <= 0.01:
            return
        p.save()
        p.setOpacity(clamp(alpha, 0.0, 1.0))
        p.translate(x, y)
        p.rotate(angle)
        L = length
        p.setBrush(Qt.BrushStyle.NoBrush)
        main = QPainterPath()
        main.moveTo(-L * 0.5, 0.02 * L)
        main.quadTo(0.0, -0.09 * L, L * 0.5, 0.01 * L)
        p.setPen(qpen("#4A2B16", max(3.0, L * 0.115) + 3.4))
        p.drawPath(main)
        p.setPen(qpen("#C58A52", max(2.0, L * 0.11)))
        p.drawPath(main)
        p.setPen(qpen("#EBC08D", max(1.2, L * 0.03), 195))
        p.drawLine(QPointF(-L * 0.33, -L * 0.018), QPointF(L * 0.20, -L * 0.036))
        branch1 = QPainterPath()
        branch1.moveTo(L * 0.12, -L * 0.03)
        branch1.quadTo(L * 0.22, -L * 0.12, L * 0.30, -L * 0.24)
        branch2 = QPainterPath()
        branch2.moveTo(-L * 0.16, -L * 0.015)
        branch2.quadTo(-L * 0.24, -L * 0.08, -L * 0.31, -L * 0.16)
        for branch in (branch1, branch2):
            p.setPen(qpen("#4A2B16", max(2.6, L * 0.085) + 3.2))
            p.drawPath(branch)
            p.setPen(qpen("#C58A52", max(1.8, L * 0.085)))
            p.drawPath(branch)
        if leaf:
            p.save()
            p.translate(L * 0.31, -L * 0.25)
            p.rotate(-28.0)
            p.setPen(qpen("#2F6B44", max(1.6, L * 0.03)))
            p.setBrush(QColor("#76C47A"))
            p.drawEllipse(QPointF(L * 0.06, 0.0), L * 0.12, L * 0.06)
            p.setPen(qpen("#2F6B44", max(1.1, L * 0.02), 170))
            p.drawLine(QPointF(-L * 0.03, 0.0), QPointF(L * 0.14, 0.0))
            p.restore()
        p.restore()

    @staticmethod
    def paint_bed(p: QPainter, cx: float, base_y: float, scale: float = 1.0, alpha: float = 1.0):
        if alpha <= 0.01:
            return
        p.save()
        p.setOpacity(clamp(alpha, 0.0, 1.0))
        p.translate(cx, base_y)
        p.scale(scale, scale)
        outer_grad = QLinearGradient(0.0, -84.0, 0.0, 16.0)
        outer_grad.setColorAt(0.0, QColor("#FFF6E7"))
        outer_grad.setColorAt(0.65, QColor("#F2E1C7"))
        outer_grad.setColorAt(1.0, QColor("#DDC3A0"))
        p.setPen(qpen("#3F3733", 3.4))
        p.setBrush(QBrush(outer_grad))
        p.drawEllipse(QPointF(0.0, -34.0), 150.0, 50.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#D2B792", 2.0, 190))
        p.drawEllipse(QPointF(0.0, -34.0), 137.0, 42.0)
        inner = QPainterPath()
        inner.addEllipse(QPointF(0.0, -42.0), 121.0, 34.0)
        inner_grad = QLinearGradient(0.0, -76.0, 0.0, -10.0)
        inner_grad.setColorAt(0.0, QColor("#8AD8F1"))
        inner_grad.setColorAt(1.0, QColor("#3C9BC9"))
        p.setPen(qpen("#235C77", 2.8))
        p.setBrush(QBrush(inner_grad))
        p.drawPath(inner)
        p.save()
        p.setClipPath(inner)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 195))
        for dx, dy, rr in ((-84, -50, 4.2), (-48, -30, 3.4), (-12, -58, 4.0), (28, -36, 3.4), (66, -56, 4.2), (90, -36, 3.0), (-64, -24, 2.8), (54, -24, 3.0)):
            p.drawEllipse(QPointF(dx, dy), rr, rr)
        p.restore()
        paint_paw(p, 0.0, -38.0, 0.9, QColor(255, 250, 242, 210))
        front = QPainterPath()
        front.moveTo(-150.0, -34.0)
        front.cubicTo(-150.0, 6.0, -90.0, 20.0, 0.0, 20.0)
        front.cubicTo(90.0, 20.0, 150.0, 6.0, 150.0, -34.0)
        front.cubicTo(102.0, -6.0, 58.0, 0.0, 0.0, 0.0)
        front.cubicTo(-58.0, 0.0, -102.0, -6.0, -150.0, -34.0)
        front.closeSubpath()
        front_grad = QLinearGradient(0.0, -28.0, 0.0, 20.0)
        front_grad.setColorAt(0.0, QColor("#61BCE0"))
        front_grad.setColorAt(1.0, QColor("#2F86B1"))
        p.setPen(qpen("#3F3733", 3.2))
        p.setBrush(QBrush(front_grad))
        p.drawPath(front)
        pipe = QPainterPath()
        pipe.moveTo(-132.0, -22.0)
        pipe.cubicTo(-104.0, -3.0, -54.0, 5.0, 0.0, 5.0)
        pipe.cubicTo(54.0, 5.0, 104.0, -3.0, 132.0, -22.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#D6F2FB", 3.2, 210))
        p.drawPath(pipe)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 205))
        for dx, dy, rr in ((-64.0, 11.0, 3.1), (-18.0, 14.0, 3.4), (34.0, 12.5, 3.3), (80.0, 5.0, 2.9)):
            p.drawEllipse(QPointF(dx, dy), rr, rr)
        p.restore()

    @staticmethod
    def paint_laser(p: QPainter, x: float, y: float, t: float = 0.0, scale: float = 1.0, alpha: float = 1.0):
        if alpha <= 0.01:
            return
        p.save()
        p.setOpacity(clamp(alpha, 0.0, 1.0))
        p.translate(x, y)
        p.scale(scale, scale)
        glow = QRadialGradient(0.0, 0.0, 30.0)
        glow.setColorAt(0.0, QColor(255, 90, 90, 185))
        glow.setColorAt(0.45, QColor(255, 50, 50, 80))
        glow.setColorAt(1.0, QColor(255, 50, 50, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(0.0, 0.0), 30.0, 30.0)
        pulse = 0.5 + 0.5 * math.sin(t * 7.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#FF8A8A", 2.2, int(120 + 90 * pulse)))
        for k in range(4):
            ang = k * math.pi / 2.0 + math.pi / 4.0
            r0, r1 = 12.5 + 3.0 * pulse, 21.0 + 5.0 * pulse
            p.drawLine(QPointF(math.cos(ang) * r0, math.sin(ang) * r0), QPointF(math.cos(ang) * r1, math.sin(ang) * r1))
        p.setPen(qpen("#B3202E", 2.2))
        p.setBrush(QColor("#FF4B4B"))
        p.drawEllipse(QPointF(0.0, 0.0), 6.8, 6.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 246, 235, 242))
        p.drawEllipse(QPointF(-2.0, -2.1), 2.1, 2.1)
        p.restore()

    def draw_toys(self, p: QPainter):
        if self.bed is not None:
            self._draw_shadow(p, self.bed["cx"], self.bed["base_y"] + 4.0, 168.0, 22.0, 0.95)
            self.paint_bed(p, self.bed["cx"], self.bed["base_y"], 1.0, 1.0)
        if self.ball is not None:
            b = self.ball
            floor_center = self.toy_bounds[3] - 28.0 - b["r"]
            if b["y"] < floor_center - 1.0:
                h = clamp((floor_center - b["y"]) / 320.0, 0.0, 1.0)
                self._draw_shadow(p, b["x"], floor_center + b["r"] + 4.0, b["r"] * (1.0 - 0.22 * h), 8.0, 0.55 * (1.0 - 0.45 * h))
            self.paint_ball(p, b["x"], b["y"], b["r"], b["angle"], 1.0)
        if self.stick is not None and self.stick.get("phase") in ("flying", "landed", "returned"):
            s = self.stick
            if s["phase"] == "flying":
                h = clamp((s["land_y"] - s["y"]) / 280.0, 0.0, 1.0)
                self._draw_shadow(p, s["x"], s["land_y"] + 2.0, 44.0 * (1.0 - 0.25 * h), 7.0, 0.45 * (1.0 - 0.5 * h))
                self.paint_stick(p, s["x"], s["y"], 104.0, s["angle"], 1.0)
            elif s["phase"] == "landed":
                self._draw_shadow(p, s["x"], s["y"] + 2.0, 44.0, 7.0, 0.42)
                self.paint_stick(p, s["x"], s["y"] - 12.0, 104.0, 0.0, 1.0)
            elif s["phase"] == "returned":
                fade = clamp(1.0 - s.get("fade", 0.0) / 1.1, 0.0, 1.0)
                if fade > 0.01:
                    self._draw_shadow(p, s["x"], s["y"] + 2.0, 44.0, 7.0, 0.36 * fade)
                    self.paint_stick(p, s["x"], s["y"] - 12.0, 104.0, 0.0, fade)
        if self.toy == "laser":
            cur = QCursor.pos()
            self.paint_laser(p, float(cur.x()), float(cur.y()), self.t, 0.9, 1.0)

    def _update_state(self, dt: float):
        st = self.state_time
        if self.state == State.IDLE:
            if self.toy is not None:
                self._start_toy_action_if_possible()
                return
            if self.t >= self.next_action_at:
                if self.next_action == State.WALK:
                    self._start_walk()
                elif self.next_action == State.PLAY:
                    self._start_play()
                elif self.next_action == State.SLEEP:
                    self._start_sleep()
            return

        if self.state == State.WALK:
            dx = self.target.x() - self.cx
            dy = self.target.y() - self.cy
            dist = math.hypot(dx, dy)
            speed = 74.0
            if dist <= max(3.0, speed * dt):
                self.cx, self.cy = self.target.x(), self.target.y()
                self._enter_idle()
                return
            self.cx += dx / dist * speed * dt
            self.cy += dy / dist * speed * dt
            self.phase += dt * 10.0
            if abs(dx) > 4.0:
                self.facing = 1 if dx > 0 else -1
            if st >= 10.0:
                self._enter_idle()
            return

        if self.state == State.CHASE:
            kind = self.chase_kind
            if kind == "laser" and self.toy == "laser":
                cur = QCursor.pos()
                tx, ty, _ = self._clamp_feet_point(cur.x(), cur.y() + 60.0)
                self.toy_target = QPointF(tx, ty)
                self.target = self.toy_target
                dx = tx - self.cx
                dy = ty - self.cy
                dist = math.hypot(dx, dy)
                if abs(dx) > 6.0:
                    self.facing = 1 if dx > 0 else -1
                self.phase += dt * 17.0
                if dist > CAPTURE_DISTANCE:
                    speed = 265.0 + 85.0 * min(1.0, st / 0.35)
                    step = min(dist, speed * dt)
                    self.cx += dx / dist * step
                    self.cy += dy / dist * step
                elif dist > 1.0:
                    lunge = 0.5 + 0.5 * math.sin(self.t * 8.0)
                    step = min(dist, 85.0 * (0.25 + 0.75 * lunge) * dt)
                    self.cx += dx / dist * step
                    self.cy += dy / dist * step
                return

            if kind == "ball" and self.toy == "ball" and self.ball is not None:
                b = self.ball
                tx, ty, _ = self._clamp_feet_point(b["x"], b["y"] + 44.0)
                self.toy_target = QPointF(tx, ty)
                self.target = self.toy_target
                dx = tx - self.cx
                dy = ty - self.cy
                dist = math.hypot(dx, dy)
                if abs(dx) > 6.0:
                    self.facing = 1 if dx > 0 else -1
                if dist <= 100.0:
                    direction = 1.0 if abs(b["x"] - self.cx) > 8.0 else float(self.facing or 1)
                    if b["x"] - self.cx < 0:
                        direction = -abs(direction)
                    else:
                        direction = abs(direction)
                    b["vx"] = direction * self.rng.uniform(250.0, 330.0)
                    b["vy"] = -self.rng.uniform(360.0, 470.0)
                    self.happy_started_at = self.t
                    self.happy_until = self.t + 1.0
                    self.toy_chase_pause_until = self.t + self.rng.uniform(1.3, 2.0)
                    self._spawn_hearts(2)
                    self._enter_idle(wake=False, delay_bonus=0.2)
                    return
                speed = 245.0 + 75.0 * min(1.0, st / 0.35)
                step = min(dist, speed * dt)
                self.cx += dx / dist * step
                self.cy += dy / dist * step
                self.phase += dt * 17.0
                if st > 12.0:
                    self._enter_idle(wake=False, delay_bonus=0.2)
                return

            if kind == "bed" and self.toy == "bed" and self.bed is not None:
                tx, ty = self.bed["foot_x"], self.bed["foot_y"]
                dx = tx - self.cx
                dy = ty - self.cy
                dist = math.hypot(dx, dy)
                if abs(dx) > 6.0:
                    self.facing = 1 if dx > 0 else -1
                speed = 205.0
                if dist <= max(3.0, speed * dt):
                    self.cx, self.cy = tx, ty
                    self.sleep_on_bed = True
                    self.happy_until = -1.0
                    self._set_state(State.SLEEP)
                    self._sleep_wake_at = self.t + 10 ** 9
                    return
                self.cx += dx / dist * speed * dt
                self.cy += dy / dist * speed * dt
                self.phase += dt * 15.0
                return

            if kind == "stick_fetch" and self.toy == "stick" and self.stick is not None:
                s = self.stick
                tx, ty, _ = self._clamp_feet_point(s["x"], s["land_y"])
                self.toy_target = QPointF(tx, ty)
                self.target = self.toy_target
                dx = tx - self.cx
                dy = ty - self.cy
                dist = math.hypot(dx, dy)
                if abs(dx) > 6.0:
                    self.facing = 1 if dx > 0 else -1
                if dist <= 94.0:
                    s["phase"] = "carried"
                    s["angle"] = 0.0
                    self._set_state(State.CHASE)
                    self.chase_kind = "stick_return"
                    self.toy_target = QPointF(s["return_x"], s["return_y"])
                    self.phase = 0.0
                    return
                speed = 255.0
                step = min(dist, speed * dt)
                self.cx += dx / dist * step
                self.cy += dy / dist * step
                self.phase += dt * 16.0
                return

            if kind == "stick_return" and self.toy == "stick" and self.stick is not None:
                s = self.stick
                tx, ty = self.toy_target.x(), self.toy_target.y()
                dx = tx - self.cx
                dy = ty - self.cy
                dist = math.hypot(dx, dy)
                if abs(dx) > 6.0:
                    self.facing = 1 if dx > 0 else -1
                speed = 240.0
                if dist <= max(3.0, speed * dt) or dist <= 60.0:
                    self.cx, self.cy = tx, ty
                    s["phase"] = "returned"
                    s["x"], s["y"] = tx, ty
                    s["fade"] = 0.0
                    s["angle"] = 0.0
                    self.toy = None
                    self.chase_kind = "cursor"
                    self.sleep_on_bed = False
                    self.happy_started_at = self.t
                    self.happy_until = self.t + 1.6
                    self._spawn_hearts(4)
                    self.heart_schedule.append((self.t + 0.28, 3))
                    self._enter_idle(wake=True, delay_bonus=0.5)
                    self.toys_changed.emit()
                    return
                step = min(dist, speed * dt)
                self.cx += dx / dist * step
                self.cy += dy / dist * step
                self.phase += dt * 16.0
                return

            if kind != "cursor" or self.toy is not None:
                self.chase_kind = "cursor"
                self._enter_idle(wake=False, delay_bonus=0.2)
                return

            cur = QCursor.pos()
            tx, ty, _ = self._clamp_feet_point(cur.x(), cur.y() + 60.0)
            self.target = QPointF(tx, ty)
            dx = tx - self.cx
            dy = ty - self.cy
            dist = math.hypot(dx, dy)
            if abs(dx) > 6.0:
                self.facing = 1 if dx > 0 else -1
            if dist <= CAPTURE_DISTANCE or st >= CHASE_MAX_TIME:
                self.chase_cooldown_until = self.t + CHASE_COOLDOWN
                self.no_chase_until = self.t + 1.2
                self.cursor_accum = 0.0
                self.happy_started_at = self.t
                self.happy_until = self.t + 1.0
                self._spawn_hearts(3)
                self._enter_idle(after_chase=True)
                return
            speed = 260.0 + 100.0 * min(1.0, st / 0.35)
            step = min(dist, speed * dt)
            self.cx += dx / dist * step
            self.cy += dy / dist * step
            self.phase += dt * 17.0
            return

        if self.state == State.SLEEP:
            if self.toy == "bed" and self.sleep_on_bed:
                return
            if self.t >= self._sleep_wake_at:
                self._enter_idle(wake=True)
            return

        if self.state == State.PLAY:
            if st >= PLAY_DURATION:
                self.happy_started_at = self.t
                self.happy_until = self.t + 0.5
                self._enter_idle(delay_bonus=0.6)
            return

        if self.state == State.SCARED:
            if st >= SCARED_DURATION:
                self._groom_start_puff = 1.0
                self._set_state(State.GROOM)
                self.purr_requested.emit()
            return

        if self.state == State.GROOM:
            if st >= GROOM_DURATION:
                self.happy_started_at = self.t
                self.happy_until = self.t + 0.8
                self._enter_idle(wake=True, delay_bonus=0.4)
            return

        if self.state == State.EAT:
            if st >= EAT_DURATION:
                self.happy_started_at = self.t
                self.happy_until = self.t + 1.2
                self._spawn_hearts(4)
                self.heart_schedule.append((self.t + 0.3, 3))
                self._enter_idle(wake=True, delay_bonus=0.6)

    def _update_blink(self):
        if self.state in (State.SLEEP, State.SCARED, State.PLAY, State.CHASE, State.GROOM):
            self.blink = 0.0
            return
        if self.t < self.happy_until:
            self.blink = 0.0
            return
        dur = 0.19
        elapsed = self.t - self._blink_start
        if 0.0 <= elapsed <= dur:
            self.blink = math.sin(math.pi * elapsed / dur)
        else:
            self.blink = 0.0
        if self.t >= self._next_blink:
            self._blink_start = self.t
            self._next_blink = self.t + self.rng.uniform(2.2, 5.6)

    def _current_puff(self) -> float:
        if self.state == State.SCARED:
            return smoothstep(0.0, 0.14, self.state_time)
        if self.state == State.GROOM:
            return clamp(self._groom_start_puff * (1.0 - smoothstep(0.0, 1.0, self.state_time / GROOM_DURATION)), 0.0, 1.0)
        return 0.0

    def _is_happy(self) -> bool:
        return self.t < self.happy_until and self.state in (State.IDLE, State.WALK, State.CHASE)

    def _look_vector(self):
        cur = QCursor.pos()
        fx = self.cx + self.facing * 72.0
        fy = self.cy - 112.0
        return (
            clamp((cur.x() - fx) * self.facing / 230.0, -1.0, 1.0),
            clamp((cur.y() - fy) / 170.0, -1.0, 1.0),
        )

    def welcome(self):
        self.happy_started_at = self.t
        self.happy_until = self.t + 2.5
        self.welcome_until = self.t + 1.9
        self.next_action_at = max(self.next_action_at, self.t + 3.0)
        self._spawn_hearts(4)
        self.heart_schedule.extend([(self.t + 0.28, 3), (self.t + 0.58, 2)])

    def _heart_anchor(self) -> tuple[float, float]:
        if self.state == State.EAT:
            return ORIGIN_X, ORIGIN_Y - 372.0
        if self.state == State.SCARED:
            return ORIGIN_X, ORIGIN_Y - 405.0
        if self.state == State.PLAY:
            return ORIGIN_X - self.facing * 70.0, ORIGIN_Y - 378.0
        if self.state == State.SLEEP:
            return ORIGIN_X + 20.0, ORIGIN_Y - 260.0
        return ORIGIN_X, ORIGIN_Y - 365.0

    def _spawn_hearts(self, count: int, spread: float = 1.0):
        colors = ["#FF6F91", "#FF8FA9", "#FF527D", "#F7A6C1", "#FF7899"]
        ax, ay = self._heart_anchor()
        for _ in range(count):
            x = ax + self.rng.uniform(-58.0, 58.0) + self.facing * 8.0
            y = ay + self.rng.uniform(-34.0, 34.0)
            self.hearts.append(
                Heart(
                    x=x,
                    y=y,
                    vx=self.rng.uniform(-30.0, 30.0) * spread,
                    vy=self.rng.uniform(-84.0, -46.0) * spread,
                    size=self.rng.uniform(18.0, 34.0),
                    age=0.0,
                    life=self.rng.uniform(1.2, 1.9),
                    color=self.rng.choice(colors),
                    phase=self.rng.uniform(0.0, math.tau),
                    spin=self.rng.uniform(-26.0, 26.0),
                )
            )
        if len(self.hearts) > 90:
            self.hearts = self.hearts[-90:]
        if len(self.heart_schedule) > 24:
            self.heart_schedule = self.heart_schedule[-24:]

    def _update_hearts(self, dt: float):
        if self.heart_schedule:
            due = [item for item in self.heart_schedule if item[0] <= self.t]
            self.heart_schedule = [item for item in self.heart_schedule if item[0] > self.t]
            for _, count in due:
                self._spawn_hearts(count, spread=0.9)
        alive: list[Heart] = []
        for heart in self.hearts:
            heart.age += dt
            if heart.age >= heart.life:
                continue
            heart.x += (heart.vx + math.sin(heart.age * 5.5 + heart.phase) * 26.0) * dt
            heart.y += heart.vy * dt
            heart.vx *= max(0.0, 1.0 - 0.65 * dt)
            heart.vy = heart.vy * max(0.0, 1.0 - 0.30 * dt) - 8.0 * dt
            alive.append(heart)
        self.hearts = alive

    def on_click(self):
        self.happy_started_at = self.t
        self.happy_until = max(self.happy_until, self.t + 1.5)
        self._spawn_hearts(7)
        self.heart_schedule.extend([(self.t + 0.22, 4), (self.t + 0.46, 3)])
        if self.state == State.SLEEP:
            if not self.sleep_on_bed:
                self._enter_idle(wake=True, delay_bonus=1.2)
        elif self.state == State.SCARED:
            self._groom_start_puff = 1.0
            self._set_state(State.GROOM)
        elif self.state == State.IDLE:
            self.next_action_at = max(self.next_action_at, self.t + 2.2)
            if self.toy is not None:
                self.toy_resume_at = max(self.toy_resume_at, self.t + 1.3)
        self.purr_requested.emit()

    def trigger_scare(self, source: str = "mic"):
        if self.state == State.SCARED:
            return
        self.last_trigger_source = source
        self.sleep_on_bed = False
        self.wake_shake_until = -1.0
        self._set_state(State.SCARED)

    def feed(self):
        avail = self._clamp_feet_to()
        if self.cx + 160.0 <= avail.right():
            self.facing = 1
        elif self.cx - 160.0 >= avail.left():
            self.facing = -1
        self.sleep_on_bed = False
        self.wake_shake_until = -1.0
        self.happy_started_at = self.t
        self.happy_until = self.t + EAT_DURATION + 1.3
        self.welcome_until = -1.0
        self._set_state(State.EAT)
        self._spawn_hearts(3)

    def _hit_test(self, pos: QPointF) -> bool:
        state = self.state
        if state == State.SCARED:
            name, height = "scared", SPRITE_SIZES["scared"]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.48, height * self._sprite_aspect[name] * 0.45, height * 0.5
        elif state == State.SLEEP:
            name, height = "sleep", SPRITE_SIZES["sleep"]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.46, height * self._sprite_aspect[name] * 0.46, height * 0.48
        elif state == State.PLAY:
            name, height = "play", SPRITE_SIZES["play"]
            cx = ORIGIN_X - self.facing * 70.0
            cy, rx, ry = ORIGIN_Y - height * 0.46, height * self._sprite_aspect[name] * 0.45, height * 0.5
        elif state == State.EAT:
            name, height = "eat", SPRITE_SIZES["eat"]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.48, height * self._sprite_aspect[name] * 0.46, height * 0.5
        elif state == State.CHASE:
            name, height = "run", SPRITE_SIZES["run"]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.47, height * self._sprite_aspect[name] * 0.44, height * 0.52
        elif state == State.WALK:
            name, height = "walk", SPRITE_SIZES["walk"]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.47, height * self._sprite_aspect[name] * 0.42, height * 0.5
        else:
            name = "happy" if self._is_happy() else "idle"
            height = SPRITE_SIZES[name]
            cx = ORIGIN_X
            cy, rx, ry = ORIGIN_Y - height * 0.48, height * self._sprite_aspect[name] * 0.47, height * 0.5
        return ((pos.x() - cx) / rx) ** 2 + ((pos.y() - cy) / ry) ** 2 <= 1.0

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._hit_test(event.position()):
            pos = event.position()
            self._click_fx = (pos.x(), pos.y(), self.t)
            self.on_click()
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        self.context_menu_requested.emit(event.globalPos())
        event.accept()

    def enterEvent(self, event):
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)

    def ensure_topmost(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_bool
            flags = 0x0001 | 0x0002 | 0x0010 | 0x0040
            user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, flags)
        except Exception:
            pass

    def stop(self):
        self._timer.stop()

    def closeEvent(self, event):
        self._timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self._draw_kitten(p)
        self._draw_click_ripple(p)
        self._draw_hearts(p)
        self._draw_mood_overlay(p)
        p.end()

    def _sprite_pix(self, name: str, height: float) -> QPixmap:
        key = (name, max(8, int(round(height))))
        pix = self._sprite_cache.get(key)
        if pix is None:
            source = self._sprites[name]
            w = max(1, int(round(key[1] * self._sprite_aspect[name])))
            pix = source.scaled(w, key[1], Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._sprite_cache[key] = pix
        return pix

    def _draw_shadow(self, p: QPainter, cx: float, cy: float, rx: float, ry: float, alpha: float):
        if alpha <= 0.01:
            return
        p.save()
        p.translate(cx, cy)
        p.scale(1.0, ry / max(1.0, rx))
        grad = QRadialGradient(0.0, 0.0, rx)
        grad.setColorAt(0.0, QColor(22, 25, 35, int(76 * alpha)))
        grad.setColorAt(0.55, QColor(22, 25, 35, int(44 * alpha)))
        grad.setColorAt(1.0, QColor(22, 25, 35, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(0.0, 0.0), rx, rx)
        p.restore()

    def _draw_sprite(
        self, p: QPainter, name: str, cx: float, foot_y: float, height: float, *,
        flip: bool = False, sx: float = 1.0, sy: float = 1.0, rot: float = 0.0,
        shadow: bool = True, shadow_y: float | None = None, shadow_alpha: float = 1.0,
        shadow_rx: float | None = None,
    ):
        width = height * self._sprite_aspect[name]
        if shadow:
            rx = shadow_rx if shadow_rx is not None else clamp(width * 0.37, 66.0, 196.0)
            ry = clamp(height * 0.044, 15.0, 26.0)
            cy = foot_y + ry * 0.45 if shadow_y is None else shadow_y
            self._draw_shadow(p, cx + (5.0 if not flip else -5.0), cy, rx, ry, shadow_alpha)
        pix = self._sprite_pix(name, height)
        p.save()
        p.translate(cx, foot_y)
        if abs(rot) > 1e-4:
            pivot = -height * 0.42
            p.translate(0.0, pivot)
            p.rotate(rot)
            p.translate(0.0, -pivot)
        p.scale(-sx if flip else sx, sy)
        p.drawPixmap(QRectF(-width / 2.0, -height, width, height), pix, QRectF(pix.rect()))
        p.restore()

    def _draw_kitten(self, p: QPainter):
        state, st, t, f = self.state, self.state_time, self.t, self.facing
        if state == State.SCARED:
            h = SPRITE_SIZES["scared"]
            decay = 1.0 - 0.55 * smoothstep(1.5, SCARED_DURATION, st)
            jx = math.sin(t * 72.0) * 4.6 * decay
            jy = math.cos(t * 59.0) * 2.2 * decay
            pop = 1.0 + 0.10 * math.exp(-st * 9.0) * math.sin(st * 26.0)
            self._draw_sprite(
                p, "scared", ORIGIN_X + jx, ORIGIN_Y + jy, h,
                sx=pop * (1.0 + 0.018 * math.sin(st * 40.0)),
                sy=pop * (0.975 + 0.016 * math.sin(st * 36.0)),
                rot=1.7 * math.sin(t * 68.0) * decay, shadow_alpha=0.95,
            )
        elif state == State.GROOM:
            h = SPRITE_SIZES["groom"]
            pop = 1.0 + 0.08 * math.exp(-st * 8.0) * math.sin(st * 22.0)
            twist = 1.0 - 0.6 * clamp(st / GROOM_DURATION, 0.0, 1.0)
            self._draw_sprite(
                p, "groom", ORIGIN_X, ORIGIN_Y, h,
                sx=pop, sy=pop, rot=2.0 * math.sin(st * 3.3) * twist,
            )
        elif state == State.EAT:
            h = SPRITE_SIZES["eat"]
            bob = 3.5 * math.sin(t * 12.5)
            self._draw_sprite(
                p, "eat", ORIGIN_X, ORIGIN_Y + bob, h, flip=(f < 0),
                sx=1.0 + 0.008 * math.sin(t * 12.5), sy=1.0 - 0.008 * math.sin(t * 12.5),
                rot=f * 0.9 * math.sin(t * 6.25), shadow_y=ORIGIN_Y + 3.0,
            )
        elif state == State.PLAY:
            cyc = math.sin(t * 3.0)
            pounce = max(0.0, cyc)
            bob = -abs(math.sin(t * 6.0)) * 9.0
            cat_h = SPRITE_SIZES["play"]
            cat_cx = ORIGIN_X - f * 70.0 + f * 34.0 * pounce
            self._draw_sprite(
                p, "play", cat_cx, ORIGIN_Y + bob, cat_h, flip=(f < 0),
                sx=1.0 + 0.02 * math.cos(t * 3.0) * pounce,
                sy=1.0 - 0.025 * math.cos(t * 3.0) * pounce,
                rot=f * 2.3 * math.sin(t * 3.0 + 0.4), shadow_y=ORIGIN_Y + 2.0, shadow_alpha=0.93,
            )
            mouse_h = SPRITE_SIZES["mouse"]
            mx = ORIGIN_X + f * (272.0 + 30.0 * math.sin(t * 3.0 + 0.8) - 22.0 * pounce)
            hop = max(0.0, math.sin(t * 6.0 + 0.5)) * 24.0
            self._draw_sprite(
                p, "mouse", mx, ORIGIN_Y + 8.0 - hop, mouse_h, flip=(f < 0),
                sx=1.0 + 0.03 * math.sin(t * 6.0), sy=1.0 - 0.03 * math.sin(t * 6.0),
                rot=f * 7.0 * math.sin(t * 6.0 + 0.9), shadow_y=ORIGIN_Y + 10.0,
                shadow_alpha=clamp(1.0 - hop / 70.0, 0.35, 1.0), shadow_rx=104.0,
            )
        elif state == State.WALK:
            h = SPRITE_SIZES["walk"]
            ph = self.phase
            bob = -abs(math.sin(ph)) * 8.5
            sway = math.sin(ph * 2.0 + 0.5)
            self._draw_sprite(
                p, "walk", ORIGIN_X, ORIGIN_Y + bob, h, flip=(f > 0),
                sx=1.0 + 0.012 * sway, sy=1.0 - 0.012 * sway, rot=2.4 * math.sin(ph),
                shadow_y=ORIGIN_Y + 2.0, shadow_alpha=clamp(1.0 + bob / 55.0, 0.5, 1.0),
            )
        elif state == State.CHASE:
            h = SPRITE_SIZES["run"]
            ph = self.phase
            bob = -abs(math.sin(ph)) * 16.0
            self._draw_speed_lines(p)
            self._draw_sprite(
                p, "run", ORIGIN_X, ORIGIN_Y + bob, h, flip=(f > 0),
                sx=1.0 + 0.035 * math.sin(ph), sy=1.0 - 0.035 * math.sin(ph),
                rot=3.0 * math.sin(ph * 0.5 + 0.3), shadow_y=ORIGIN_Y + 3.0,
                shadow_alpha=clamp(1.0 + bob / 50.0, 0.45, 1.0),
            )
            if self.chase_kind == "stick_return" and self.stick is not None and self.stick.get("phase") == "carried":
                p.save()
                p.translate(ORIGIN_X + f * 128.0, ORIGIN_Y + bob - 196.0)
                if f < 0:
                    p.scale(-1.0, 1.0)
                self.paint_stick(p, 38.0, 0.0, 98.0, -8.0, 1.0, True)
                p.restore()
        elif state == State.SLEEP:
            h = SPRITE_SIZES["sleep"]
            b = math.sin(t * 1.9)
            self._draw_sprite(
                p, "sleep", ORIGIN_X, ORIGIN_Y - 4.0, h,
                sx=1.0 - 0.010 * b, sy=1.0 + 0.018 * b,
            )
        else:
            s = math.sin(t * 2.1)
            sy = 1.0 + 0.010 * s
            sx = 1.0 - 0.006 * s
            shake = clamp((self.wake_shake_until - t) / 1.4, 0.0, 1.0) if t < self.wake_shake_until else 0.0
            jx = math.sin(t * 58.0) * 3.8 * shake
            rot_extra = math.sin(t * 52.0) * 2.1 * shake
            if self._is_happy():
                h = SPRITE_SIZES["happy"]
                age = max(0.0, t - self.happy_started_at)
                decay = math.exp(-age * 8.0)
                bounce = 1.0 + 0.07 * decay * math.sin(age * 24.0)
                self._draw_sprite(
                    p, "happy", ORIGIN_X + jx, ORIGIN_Y, h, sx=sx * bounce, sy=sy * bounce,
                    rot=rot_extra + 1.5 * decay * math.sin(age * 20.0),
                )
            else:
                h = SPRITE_SIZES["idle"]
                self._draw_sprite(p, "idle", ORIGIN_X + jx, ORIGIN_Y, h, sx=sx, sy=sy, rot=rot_extra + 1.0 * math.sin(t * 1.3))

    def _draw_speed_lines(self, p: QPainter):
        f = self.facing
        off = (self.t * 1.8) % 1.0
        p.save()
        for i in range(4):
            yy = ORIGIN_Y - 188.0 + i * 32.0 + 8.0 * math.sin(i * 1.7)
            dx = 126.0 + i * 22.0 + 64.0 * ((off + i * 0.27) % 1.0)
            x0 = ORIGIN_X - f * dx
            length = 26.0 + 7.0 * ((i * 3) % 3)
            p.setPen(qpen("#3F8DB0" if i % 2 == 0 else "#FFFFFF", 4.2, 105))
            p.drawLine(QPointF(x0, yy), QPointF(x0 - f * length, yy))
        p.restore()

    def _draw_click_ripple(self, p: QPainter):
        if self._click_fx is None:
            return
        x, y, start = self._click_fx
        age = self.t - start
        duration = 0.44
        if age < 0.0 or age > duration:
            return
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for k, delay in enumerate((0.0, 0.09)):
            if age < delay:
                continue
            u = clamp((age - delay) / (duration - delay), 0.0, 1.0)
            r = 10.0 + 52.0 * ease_out_cubic(u)
            a = 1.0 - smoothstep(0.55, 1.0, u)
            p.setPen(qpen("#FFD45C", 5.0 * (1.0 - 0.45 * u), int(235 * a)))
            p.drawEllipse(QPointF(x, y), r, r)
            p.setPen(qpen("#FFFFFF", 2.6 * (1.0 - 0.45 * u), int(205 * a)))
            p.drawEllipse(QPointF(x, y), r * 0.72, r * 0.72)
        p.restore()

    def _bubble_info(self):
        st = self.state_time
        if self.state == State.EAT:
            return "Ням-ням!", clamp(st / 0.18, 0.0, 1.0) * clamp((EAT_DURATION - st) / 0.3, 0.0, 1.0)
        if self.state == State.GROOM and st < 1.8:
            return "Мур-р-р...", clamp(st / 0.15, 0.0, 1.0) * clamp((1.8 - st) / 0.25, 0.0, 1.0)
        if self.state == State.PLAY and st < 1.15:
            return "Мяу!", clamp(st / 0.12, 0.0, 1.0) * clamp((1.15 - st) / 0.22, 0.0, 1.0)
        if self.state == State.CHASE and st < 1.05:
            return "Догоню!", clamp(st / 0.12, 0.0, 1.0) * clamp((1.05 - st) / 0.22, 0.0, 1.0)
        if self.state == State.IDLE and self.t < self.welcome_until:
            return "Мяу!", clamp((self.welcome_until - self.t) / 0.3, 0.0, 1.0)
        if self._is_happy():
            return "Мур-р-р...", clamp((self.happy_until - self.t) / 0.3, 0.0, 1.0)
        return None, 0.0

    def _bubble_geometry(self, text: str):
        if self.state == State.EAT:
            return ORIGIN_X + 112.0, ORIGIN_Y - SPRITE_SIZES["eat"] - 100.0, ORIGIN_X + 64.0
        if self.state == State.PLAY:
            return (
                ORIGIN_X + self.facing * 118.0,
                ORIGIN_Y - SPRITE_SIZES["play"] - 73.0,
                ORIGIN_X + self.facing * 70.0,
            )
        if self.state == State.GROOM:
            return ORIGIN_X + 140.0, ORIGIN_Y - SPRITE_SIZES["groom"] - 80.0, ORIGIN_X + 92.0
        if self.state == State.CHASE:
            return ORIGIN_X - 22.0, ORIGIN_Y - SPRITE_SIZES["run"] - 88.0, ORIGIN_X - 46.0
        return ORIGIN_X + 112.0, ORIGIN_Y - SPRITE_SIZES["idle"] - 70.0, ORIGIN_X + 64.0

    def _draw_bubble(self, p: QPainter, text: str, alpha: float, cx: float, cy: float, tail_x: float) -> QRectF | None:
        if not text or alpha <= 0.01:
            return None
        font = make_font(34, QFont.Weight.DemiBold)
        fm = QFontMetricsF(font)
        width = max(104.0, fm.horizontalAdvance(text) + 52.0)
        height = 70.0
        rect = QRectF(cx - width / 2.0, cy - height / 2.0, width, height)
        tail_x = clamp(tail_x, rect.left() + 24.0, rect.right() - 24.0)
        shape = QPainterPath()
        shape.addRoundedRect(rect, height / 2.0, height / 2.0)
        tail = QPainterPath()
        tail.moveTo(tail_x - 13.0, rect.bottom() - 3.0)
        tail.lineTo(tail_x - 1.5, rect.bottom() + 18.0)
        tail.lineTo(tail_x + 13.0, rect.bottom() - 3.0)
        tail.closeSubpath()
        shape = shape.united(tail)
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(18, 20, 28, int(44 * alpha)))
        p.drawPath(shape.translated(0.0, 4.0))
        p.setPen(qpen("#3F3733", 2.8, int(245 * alpha)))
        p.setBrush(qcolor("#FFF9EE", int(250 * alpha)))
        p.drawPath(shape)
        p.setFont(font)
        p.setPen(qcolor("#3F342E", int(255 * alpha)))
        p.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
        p.restore()
        return rect

    def _draw_purr_waves(self, p: QPainter, x: float, y: float, t: float, alpha: float):
        if alpha <= 0.01:
            return
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for k in range(3):
            phase = (t * 1.7 + k * 0.33) % 1.0
            r = 13.0 + 17.0 * k + 5.0 * math.sin(t * 6.0)
            a = alpha * (0.25 + 0.75 * math.sin(math.pi * clamp(0.25 + phase, 0.0, 1.0)))
            p.setPen(qpen("#46A7D2", 4.2, int(190 * a)))
            arc = QPainterPath()
            arc.moveTo(x, y - r * 0.62)
            arc.quadTo(x + r * 0.56, y, x, y + r * 0.62)
            p.drawPath(arc)
        p.restore()

    def _draw_zzz(self, p: QPainter, x: float, y: float, t: float):
        for i in range(3):
            u = (t * 0.32 + i / 3.0) % 1.0
            alpha = math.sin(math.pi * u)
            px = x + 11.0 + 58.0 * u + 10.0 * math.sin(u * 5.5 + i)
            py = y - 16.0 - 100.0 * u
            font = make_font(int(38 + 18 * u), QFont.Weight.Bold)
            path = QPainterPath()
            path.addText(0.0, 0.0, font, "Z")
            p.save()
            p.translate(px, py)
            p.rotate(-10.0 + 10.0 * math.sin(u * 6.0 + i))
            p.setPen(qpen("#FFFFFF", 7.0, int(248 * alpha)))
            p.setBrush(qcolor("#2F86B9", int(252 * alpha)))
            p.drawPath(path)
            p.restore()

    def _draw_exclaims(self, p: QPainter, x: float, y: float, t: float, age: float):
        pop = smoothstep(0.0, 0.10, age)
        if pop <= 0.01:
            return
        marks = ((0.0, 0.0, 76.0, "#FFB52E", -10.0), (39.0, -35.0, 52.0, "#FF8A3D", 12.0))
        for dx, dy, size, color, rot in marks:
            jig = math.sin(t * 42.0 + dx) * 3.2
            font = QFont("Segoe UI")
            font.setPixelSize(max(8, int(size * (0.58 + 0.42 * pop))))
            font.setWeight(QFont.Weight.Black)
            path = QPainterPath()
            path.addText(0.0, 0.0, font, "!")
            p.save()
            p.translate(x + dx, y + dy + jig)
            p.rotate(rot)
            p.setPen(qpen("#FFFFFF", 7.5, 245))
            p.setBrush(QColor(color))
            p.drawPath(path)
            p.restore()

    def _draw_sound_icon(self, p: QPainter, x: float, y: float, t: float, alpha: float):
        if alpha <= 0.01:
            return
        p.save()
        p.setOpacity(clamp(alpha, 0.0, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for side in (-1.0, 1.0):
            for k in range(3):
                phase = (t * 1.9 + k / 3.0) % 1.0
                radius = 54.0 + 17.0 * k + 8.0 * phase
                a = (1.0 - phase) * (1.0 - 0.18 * k)
                p.setPen(qpen("#3F9FCA", 5.0, int(215 * a)))
                rect = QRectF(x - radius, y - radius, radius * 2.0, radius * 2.0)
                start = (-32.0 if side > 0 else 148.0) * 16.0
                p.drawArc(rect, int(start), int(64.0 * 16.0))
        p.setPen(qpen("#3F3733", 2.8))
        p.setBrush(QColor(255, 249, 238, 246))
        p.drawEllipse(QPointF(x, y), 40.0, 40.0)
        cap_grad = QLinearGradient(x - 12.0, y - 27.0, x + 12.0, y + 8.0)
        cap_grad.setColorAt(0.0, QColor("#7AD0EF"))
        cap_grad.setColorAt(1.0, QColor("#3E9FCB"))
        p.setPen(qpen("#2B6888", 2.4))
        p.setBrush(QBrush(cap_grad))
        p.drawRoundedRect(QRectF(x - 10.5, y - 26.0, 21.0, 33.0), 10.5, 10.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#2F7FA8", 3.8))
        stand = QPainterPath()
        stand.moveTo(x - 20.0, y - 5.0)
        stand.cubicTo(x - 20.0, y + 16.0, x + 20.0, y + 16.0, x + 20.0, y - 5.0)
        p.drawPath(stand)
        p.drawLine(QPointF(x, y + 13.0), QPointF(x, y + 25.0))
        p.drawLine(QPointF(x - 12.0, y + 26.0), QPointF(x + 12.0, y + 26.0))
        p.restore()

    def _draw_mood_overlay(self, p: QPainter):
        st = self.state_time
        if self.state == State.SLEEP:
            self._draw_zzz(p, ORIGIN_X + 126.0, ORIGIN_Y - 266.0, self.t)
        elif self.state == State.SCARED:
            pop = smoothstep(0.0, 0.10, st)
            if pop > 0.01:
                self._draw_exclaims(p, ORIGIN_X + 246.0, 112.0, self.t, st)
            sound_a = smoothstep(0.0, 0.10, st) * clamp((1.0 - st) / 0.35, 0.0, 1.0)
            if sound_a > 0.01:
                self._draw_sound_icon(p, 118.0, 138.0, self.t, sound_a)
        text, alpha = self._bubble_info()
        if text and alpha > 0.01:
            cx, cy, tail_x = self._bubble_geometry(text)
            rect = self._draw_bubble(p, text, alpha, cx, cy, tail_x)
            if rect is not None and text == "Мур-р-р...":
                self._draw_purr_waves(p, rect.right() + 10.0, rect.center().y(), self.t, alpha)

    def _draw_hearts(self, p: QPainter):
        for heart in self.hearts:
            u = heart.age / heart.life
            alpha = 1.0 if u < 0.62 else 1.0 - smoothstep(0.62, 1.0, u)
            pop = ease_out_cubic(clamp(heart.age / 0.22, 0.0, 1.0))
            size = heart.size * (0.5 + 0.5 * pop)
            angle = heart.spin * heart.age * 0.32 + math.sin(heart.age * 4.0 + heart.phase) * 10.0
            paint_heart(p, heart.x, heart.y, size, angle, heart.color, alpha)


class ToyOverlay(QWidget):
    def __init__(self, kitten: KittenWindow):
        super().__init__()
        self._kitten = kitten
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setWindowIcon(make_app_icon())
        self._geom = self._virtual_rect()
        self.setGeometry(self._geom)

    @staticmethod
    def _virtual_rect() -> QRect:
        screens = QApplication.screens()
        if not screens:
            return QRect(0, 0, 1920, 1080)
        rect = QRect(screens[0].geometry())
        for screen in screens[1:]:
            rect = rect.united(screen.geometry())
        return rect

    def paintEvent(self, event):
        if self._kitten.toy is None and self._kitten.ball is None and self._kitten.stick is None and self._kitten.bed is None:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(-self._geom.left(), -self._geom.top())
        self._kitten.draw_toys(p)
        p.end()


class ToyDock(QWidget):
    TOYS = (("ball", "Мяч"), ("stick", "Палка"), ("bed", "Лежанка"), ("laser", "Лазер"))
    CLOSED_W, CLOSED_H = 72, 72
    OPEN_W, OPEN_H = 416, 104
    EDGE = 8.0
    TAB_X, TAB_SIZE = 8.0, 56.0
    PANEL = QRectF(72.0, 6.0, 336.0, 90.0)
    BTN_W, BTN_H, BTN_GAP = 72.0, 74.0, 6.0
    BTN_X0, BTN_Y0 = 86.0, 14.0
    SHOW_DIST = 95.0
    HIDE_DIST = 135.0
    CLOSE_DIST = 34.0
    SHOW_STEP = 0.17
    HIDE_STEP = 0.11

    def __init__(self, kitten: KittenWindow):
        super().__init__()
        self._kitten = kitten
        self._open = False
        self._vis = 0.0
        self._hover = -1
        self._pressed = -1
        self._tab_hover = False
        self._tab_pressed = False
        self._anchor_left = 0
        self._anchor_bottom = 0
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowIcon(make_app_icon())
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip("Кнопка игрушек: подведите курсор к левому нижнему углу и нажмите — откроется список игрушек.")
        self._kitten.toys_changed.connect(self.update)
        self.place()
        self.hide()
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def place(self):
        screen = QApplication.screenAt(QPoint(int(self._kitten.cx), int(self._kitten.cy - 200))) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        self._anchor_left = avail.left() + 10
        self._anchor_bottom = avail.bottom() - 8
        self._apply_geometry()

    def _apply_geometry(self):
        w, h = (self.OPEN_W, self.OPEN_H) if self._open else (self.CLOSED_W, self.CLOSED_H)
        self.setFixedSize(w, h)
        if self._anchor_left or self._anchor_bottom:
            self.move(int(self._anchor_left), int(self._anchor_bottom - h))

    def _tab_rect(self) -> QRectF:
        return QRectF(self.TAB_X, self.height() - self.EDGE - self.TAB_SIZE, self.TAB_SIZE, self.TAB_SIZE)

    def _tab_global_rect(self) -> QRect:
        return QRect(
            int(self._anchor_left + self.TAB_X),
            int(self._anchor_bottom - self.EDGE - self.TAB_SIZE),
            int(self.TAB_SIZE),
            int(self.TAB_SIZE),
        )

    @staticmethod
    def _dist_to_rect(point: QPoint, rect: QRect) -> float:
        dx = max(rect.left() - point.x(), 0, point.x() - rect.right())
        dy = max(rect.top() - point.y(), 0, point.y() - rect.bottom())
        return math.hypot(float(dx), float(dy))

    def _poll(self):
        if not getattr(self._kitten, "toys_enabled", True):
            return
        cur = QCursor.pos()
        tab_r = self._tab_global_rect()
        d_tab = self._dist_to_rect(cur, tab_r)
        if self._open:
            widget_r = QRect(self.x(), self.y(), self.width(), self.height())
            want = self._dist_to_rect(cur, widget_r) <= self.CLOSE_DIST
            if not want:
                self._open = False
                self._hover = -1
                self._pressed = -1
                self._tab_hover = False
                self._apply_geometry()
                self.update()
        else:
            limit = self.SHOW_DIST if self._vis <= 0.01 else self.HIDE_DIST
            want = d_tab <= limit
        target = 1.0 if want else 0.0
        if self._vis < target:
            self._vis = min(target, self._vis + self.SHOW_STEP)
        elif self._vis > target:
            self._vis = max(target, self._vis - self.HIDE_STEP)
        if self._vis > 0.0:
            if not self.isVisible():
                self.show()
                self.raise_()
            self.update()
        elif self.isVisible():
            self.hide()

    def _set_open(self, opened: bool):
        if opened == self._open:
            return
        self._open = opened
        self._hover = -1
        self._pressed = -1
        self._tab_hover = False
        self._apply_geometry()
        if opened:
            self._vis = 1.0
            if not self.isVisible():
                self.show()
                self.raise_()
        self.update()

    def _button_rect(self, index: int) -> QRectF:
        return QRectF(self.BTN_X0 + index * (self.BTN_W + self.BTN_GAP), self.BTN_Y0, self.BTN_W, self.BTN_H)

    def _index_at(self, pos) -> int:
        if not self._open:
            return -1
        for i in range(len(self.TOYS)):
            if self._button_rect(i).contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, event):
        pos = event.position()
        over_tab = self._tab_rect().contains(pos)
        idx = -1 if over_tab else self._index_at(pos)
        changed = over_tab != self._tab_hover or idx != self._hover
        self._tab_hover = over_tab
        self._hover = idx
        if over_tab or idx >= 0:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        if changed:
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._tab_hover or self._hover != -1:
            self._tab_hover = False
            self._hover = -1
            self.update()
        self._pressed = -1
        self._tab_pressed = False
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._tab_rect().contains(pos):
                self._tab_pressed = True
                self.update()
                event.accept()
                return
            idx = self._index_at(pos)
            if idx >= 0:
                self._pressed = idx
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._tab_pressed:
                self._tab_pressed = False
                if self._tab_rect().contains(pos):
                    self._set_open(not self._open)
                self.update()
                event.accept()
                return
            if self._pressed >= 0:
                was = self._pressed
                idx = self._index_at(pos)
                self._pressed = -1
                if idx == was and idx >= 0:
                    self._kitten.toggle_toy(self.TOYS[idx][0])
                    self.update()
                    event.accept()
                    return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if self._vis <= 0.001:
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.setOpacity(clamp(self._vis, 0.0, 1.0))
        if self._open:
            self._paint_list(p)
        self._paint_tab(p, self._tab_rect())
        p.end()

    def _paint_tab(self, p: QPainter, rect: QRectF):
        cx, cy = rect.center().x(), rect.center().y()
        r = rect.width() / 2.0
        p.save()
        if self._tab_hover or self._open:
            p.translate(cx, cy)
            p.scale(1.05, 1.05)
            p.translate(-cx, -cy)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(18, 20, 28, 58))
        p.drawEllipse(QPointF(cx, cy + 2.6), r - 1.5, r - 1.5)
        grad = QLinearGradient(0.0, cy - r, 0.0, cy + r)
        grad.setColorAt(0.0, QColor("#FFFAF0"))
        grad.setColorAt(1.0, QColor("#F4E6D2"))
        p.setPen(qpen("#2B7FA8" if self._open else "#3F3733", 2.8 if self._open else 2.6))
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(cx, cy), r - 1.2, r - 1.2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#FFFFFF", 1.3, 170))
        p.drawEllipse(QPointF(cx, cy), r - 4.2, r - 4.2)
        if self._tab_pressed:
            p.setPen(qpen("#2B7FA8", 2.0))
            p.setBrush(QColor(166, 219, 242, 75))
            p.drawEllipse(QPointF(cx, cy), r - 2.2, r - 2.2)
        p.save()
        p.setClipPath(self._tab_clip_path(cx, cy, r - 3.0))
        bx, by, br = cx - 8.0, cy - 7.0, 5.4
        g = QRadialGradient(bx - br * 0.35, by - br * 0.4, br * 1.5)
        g.setColorAt(0.0, QColor("#FFBCC8"))
        g.setColorAt(0.4, QColor("#FF7892"))
        g.setColorAt(1.0, QColor("#D53E62"))
        p.setPen(qpen("#7C2638", 1.5))
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(bx, by), br, br)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 150))
        p.drawEllipse(QPointF(bx - br * 0.35, by - br * 0.42), br * 0.26, br * 0.14)
        paint_paw(p, bx, by + 0.4, 0.20, QColor(255, 250, 244, 230))
        p.save()
        p.translate(cx + 7.0, cy - 6.0)
        p.rotate(-30.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#4A2B16", 5.2))
        p.drawLine(QPointF(-7.0, 0.3), QPointF(7.0, -0.3))
        p.setPen(qpen("#C58A52", 2.4))
        p.drawLine(QPointF(-7.0, 0.3), QPointF(7.0, -0.3))
        p.setPen(qpen("#2F6B44", 1.1))
        p.setBrush(QColor("#76C47A"))
        p.drawEllipse(QPointF(5.8, -3.0), 3.2, 1.6)
        p.restore()
        ex, ey = cx - 7.0, cy + 8.6
        p.setPen(qpen("#3F3733", 1.5))
        p.setBrush(QColor("#F2E1C7"))
        p.drawEllipse(QPointF(ex, ey), 10.8, 4.3)
        p.setPen(qpen("#235C77", 1.1))
        p.setBrush(QColor("#56B2DA"))
        p.drawEllipse(QPointF(ex, ey - 1.1), 8.2, 2.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 190))
        p.drawEllipse(QPointF(ex - 3.4, ey - 1.5), 0.9, 0.9)
        p.drawEllipse(QPointF(ex + 1.2, ey - 0.9), 0.9, 0.9)
        p.drawEllipse(QPointF(ex + 4.8, ey - 1.7), 0.8, 0.8)
        lx, ly = cx + 8.2, cy + 7.4
        p.save()
        p.translate(lx, ly)
        p.rotate(-35.0)
        p.setPen(qpen("#1E536E", 1.4))
        p.setBrush(QColor("#56B4DB"))
        p.drawRoundedRect(QRectF(-10.5, -3.4, 16.0, 6.8), 3.0, 3.0)
        p.restore()
        p.setPen(qpen("#FF5A5A", 1.8, 200))
        p.drawLine(QPointF(lx + 3.2, ly - 1.5), QPointF(lx + 8.4, ly - 9.6))
        gx, gy = lx + 9.4, ly - 11.0
        glow = QRadialGradient(gx, gy, 7.0)
        glow.setColorAt(0.0, QColor(255, 90, 90, 210))
        glow.setColorAt(0.55, QColor(255, 60, 60, 90))
        glow.setColorAt(1.0, QColor(255, 60, 60, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(gx, gy), 7.0, 7.0)
        p.setPen(qpen("#8E1F2D", 1.3))
        p.setBrush(QColor("#FF4B4B"))
        p.drawEllipse(QPointF(gx, gy), 2.7, 2.7)
        p.restore()
        p.restore()

    @staticmethod
    def _tab_clip_path(cx: float, cy: float, r: float) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(QPointF(cx, cy), r, r)
        return path

    def _paint_list(self, p: QPainter):
        panel = self.PANEL
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(18, 20, 28, 46))
        p.drawRoundedRect(panel.translated(0.0, 4.0), 22.0, 22.0)
        grad = QLinearGradient(0.0, panel.top(), 0.0, panel.bottom())
        grad.setColorAt(0.0, QColor("#FFFAF0"))
        grad.setColorAt(1.0, QColor("#F6E9D5"))
        p.setPen(qpen("#3F3733", 2.8))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(panel, 22.0, 22.0)
        active_name = self._kitten.toy
        label_font = make_font(15, QFont.Weight.DemiBold)
        for i, (name, label) in enumerate(self.TOYS):
            btn = self._button_rect(i)
            active = active_name == name
            hovered = self._hover == i and not active
            pressed = self._pressed == i
            p.save()
            if pressed:
                p.translate(0.0, 1.5)
            if active:
                tile = QLinearGradient(0.0, btn.top(), 0.0, btn.bottom())
                tile.setColorAt(0.0, QColor("#D8F0FB"))
                tile.setColorAt(1.0, QColor("#A6DBF2"))
                p.setPen(qpen("#2B7FA8", 2.4))
                p.setBrush(QBrush(tile))
            elif hovered:
                p.setPen(qpen("#79B8D3", 2.2))
                p.setBrush(QColor(255, 255, 255, 225))
            else:
                p.setPen(qpen("#DCCCB5", 2.0))
                p.setBrush(QColor(255, 253, 248, 160))
            p.drawRoundedRect(btn, 16.0, 16.0)
            cx = btn.center().x()
            icon_y = btn.top() + 26.0
            if name == "ball":
                KittenWindow.paint_ball(p, cx, icon_y + 1.0, 17.5, -18.0, 1.0)
            elif name == "stick":
                KittenWindow.paint_stick(p, cx - 1.0, icon_y + 3.0, 46.0, -26.0, 1.0, True)
            elif name == "bed":
                KittenWindow.paint_bed(p, cx, icon_y + 15.0, 0.16, 1.0)
                p.setFont(make_font(14, QFont.Weight.Bold))
                p.setPen(QColor("#2F86B9"))
                p.drawText(QRectF(cx + 4.0, icon_y - 21.0, 22.0, 16.0), int(Qt.AlignmentFlag.AlignCenter), "Z")
                p.setFont(make_font(10, QFont.Weight.Bold))
                p.setPen(QColor("#64A9CB"))
                p.drawText(QRectF(cx + 15.0, icon_y - 28.0, 18.0, 12.0), int(Qt.AlignmentFlag.AlignCenter), "Z")
            elif name == "laser":
                p.save()
                p.translate(cx - 7.0, icon_y + 8.0)
                p.rotate(-35.0)
                p.setPen(qpen("#1E536E", 2.4))
                p.setBrush(QColor("#56B4DB"))
                p.drawRoundedRect(QRectF(-18.0, -6.0, 30.0, 12.0), 5.0, 5.0)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 95))
                p.drawEllipse(QPointF(-8.0, -2.4), 6.0, 1.8)
                p.setPen(qpen("#7C2638", 1.8))
                p.setBrush(QColor("#FF5A5A"))
                p.drawEllipse(QPointF(13.0, 0.0), 3.4, 3.4)
                p.restore()
                p.setPen(qpen("#FF5A5A", 2.2, 195))
                p.drawLine(QPointF(cx + 5.0, icon_y + 2.0), QPointF(cx + 16.0, icon_y - 10.0))
                glow = QRadialGradient(cx + 19.0, icon_y - 13.0, 11.0)
                glow.setColorAt(0.0, QColor(255, 90, 90, 220))
                glow.setColorAt(0.5, QColor(255, 60, 60, 105))
                glow.setColorAt(1.0, QColor(255, 60, 60, 0))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(glow))
                p.drawEllipse(QPointF(cx + 19.0, icon_y - 13.0), 11.0, 11.0)
                p.setPen(qpen("#8E1F2D", 1.6))
                p.setBrush(QColor("#FF4B4B"))
                p.drawEllipse(QPointF(cx + 19.0, icon_y - 13.0), 3.5, 3.5)
            p.setFont(label_font)
            p.setPen(QColor("#1F5C7A") if active else QColor("#4A3D35"))
            p.drawText(QRectF(btn.left(), btn.bottom() - 25.0, btn.width(), 20.0), int(Qt.AlignmentFlag.AlignCenter), label)
            if active:
                p.setPen(qpen("#FFFFFF", 1.8))
                p.setBrush(QColor("#2F8FBF"))
                p.drawEllipse(QPointF(btn.right() - 11.0, btn.top() + 11.0), 4.2, 4.2)
            p.restore()


class MemeCard(QWidget):
    SHADOW = 12
    PAD_X = 12
    PAD_TOP = 10
    HEADER_H = 26
    GAP = 4
    FOOTER_H = 16
    PAD_BOTTOM = 10
    MAX_IMG_W = 430
    MAX_IMG_H = 250

    def __init__(self):
        super().__init__()
        self._photo: QPixmap | None = None
        self._card_w = 300
        self._card_h = 200
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowIcon(make_app_icon())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Нажми, чтобы убрать мем")
        self.hide()

    def load_meme(self, path: Path) -> bool:
        pix = QPixmap(str(path))
        if pix.isNull():
            return False
        target_w = min(self.MAX_IMG_W, pix.width())
        target_h = min(self.MAX_IMG_H, pix.height())
        scaled = pix.scaled(
            max(1, target_w),
            max(1, target_h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled.isNull():
            return False
        self._photo = scaled
        img_w, img_h = scaled.width(), scaled.height()
        self._card_w = max(300, img_w + 2 * self.PAD_X)
        self._card_h = self.PAD_TOP + self.HEADER_H + self.GAP + img_h + self.FOOTER_H + self.PAD_BOTTOM
        self.setFixedSize(self._card_w + 2 * self.SHADOW, self._card_h + 2 * self.SHADOW)
        self.update()
        return True

    def mouseReleaseEvent(self, event):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self.hide()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if self._photo is None:
            return
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        s = float(self.SHADOW)
        card = QRectF(s, s, float(self._card_w), float(self._card_h))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(18, 20, 28, 48))
        p.drawRoundedRect(card.translated(0.0, 4.0), 24.0, 24.0)
        bg = QLinearGradient(0.0, card.top(), 0.0, card.bottom())
        bg.setColorAt(0.0, QColor("#FFFAF0"))
        bg.setColorAt(1.0, QColor("#F6E9D5"))
        p.setPen(qpen("#3F3733", 2.8))
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(card, 24.0, 24.0)

        header_top = card.top() + self.PAD_TOP
        paint_paw(p, card.left() + self.PAD_X + 10.0, header_top + 12.0, 0.55, QColor("#3C9BC9"))
        p.setFont(make_font(12, QFont.Weight.DemiBold))
        p.setPen(QColor("#23404F"))
        p.drawText(
            QRectF(card.left() + self.PAD_X + 26.0, header_top, card.width() - 2 * self.PAD_X - 52.0, self.HEADER_H),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            "Мем от хионга",
        )
        cx = card.right() - self.PAD_X - 10.0
        cy = header_top + self.HEADER_H / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 170))
        p.drawEllipse(QPointF(cx, cy), 9.0, 9.0)
        p.setPen(qpen("#3F3733", 1.7))
        p.drawLine(QPointF(cx - 3.2, cy - 3.2), QPointF(cx + 3.2, cy + 3.2))
        p.drawLine(QPointF(cx - 3.2, cy + 3.2), QPointF(cx + 3.2, cy - 3.2))

        photo_w = float(self._photo.width())
        photo_h = float(self._photo.height())
        px = card.left() + (card.width() - photo_w) / 2.0
        py = header_top + self.HEADER_H + self.GAP
        photo_rect = QRectF(px, py, photo_w, photo_h)
        clip = QPainterPath()
        clip.addRoundedRect(photo_rect, 14.0, 14.0)
        p.save()
        p.setClipPath(clip)
        p.drawPixmap(int(round(px)), int(round(py)), self._photo)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(qpen("#C9B79D", 1.3))
        p.drawRoundedRect(photo_rect, 14.0, 14.0)

        p.setFont(make_font(10, QFont.Weight.Normal))
        p.setPen(QColor(122, 105, 92))
        p.drawText(
            QRectF(card.left(), photo_rect.bottom(), card.width(), self.FOOTER_H + self.PAD_BOTTOM),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            "Нажми, чтобы убрать",
        )
        p.end()


class MemeManager(QObject):
    IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")

    def __init__(self, kitten: KittenWindow, folder: Path, settings: dict):
        super().__init__(kitten)
        self._kitten = kitten
        self._folder = folder
        self._settings = dict(settings)
        self._memes = self._discover()
        self._last: Path | None = None
        self._started = False
        self._card = MemeCard()
        self._next_timer = QTimer(self)
        self._next_timer.setSingleShot(True)
        self._next_timer.timeout.connect(self._on_next)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_card)
        if self._memes:
            self.start()

    def _discover(self) -> list[Path]:
        try:
            if not self._folder.is_dir():
                return []
            files = [
                p for p in sorted(self._folder.iterdir(), key=lambda x: x.name.lower())
                if p.is_file() and p.suffix.lower() in self.IMAGE_EXTENSIONS and not p.name.startswith(".")
            ]
            return files
        except OSError:
            return []

    @property
    def count(self) -> int:
        return len(self._memes)

    @property
    def is_showing(self) -> bool:
        return self._card.isVisible()

    def start(self):
        if self._started or not self._memes:
            return
        self._started = True
        self._schedule(float(self._settings.get("first_delay", 30)))

    def shutdown(self):
        self._started = False
        self._next_timer.stop()
        self._hide_timer.stop()
        try:
            self._card.hide()
            self._card.close()
        except Exception:
            pass

    def _schedule(self, seconds: float):
        if not self._started:
            return
        self._next_timer.start(max(1000, int(seconds * 1000)))

    def _on_next(self):
        if not self._started:
            return
        self.show_now()
        low = float(self._settings.get("interval_min", 90))
        high = float(self._settings.get("interval_max", 180))
        if high < low:
            high = low
        self._schedule(random.uniform(low, high))

    def _hide_card(self):
        self._card.hide()

    def show_now(self) -> bool:
        if not self._started or not self._memes:
            return False
        candidates = [p for p in self._memes if p != self._last] or list(self._memes)
        random.shuffle(candidates)
        loaded = False
        for path in candidates[: min(len(candidates), 5)]:
            if self._card.load_meme(path):
                self._last = path
                loaded = True
                break
        if not loaded:
            return False
        self._place_card()
        self._card.show()
        self._card.raise_()
        show_ms = max(3000, int(float(self._settings.get("show_seconds", 14)) * 1000))
        self._hide_timer.start(show_ms)
        return True

    def _place_card(self):
        k = self._kitten
        screen = QApplication.screenAt(QPoint(int(k.cx), int(k.cy - 150))) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        cw, ch = self._card.width(), self._card.height()
        center_x = k.x() + k.width() / 2.0
        x = int(center_x - cw / 2.0)
        y = int(k.y() + 40 - ch)
        if y < avail.top() + 8:
            y = avail.top() + 24
        x = max(avail.left() + 8, min(x, avail.right() - cw - 7))
        y = max(avail.top() + 8, min(y, avail.bottom() - ch - 7))
        self._card.move(x, y)


class KittenApp(QObject):
    def __init__(self, app: QApplication, *, audio: bool = True):
        super().__init__()
        self.app = app
        self._quitting = False
        self.toys_enabled = toys_mod_enabled()
        self.memes_settings = memes_mod_settings()
        self.purr = PurrPlayer()
        self.window = KittenWindow()
        self.window.toys_enabled = self.toys_enabled
        self.window.purr_requested.connect(self.purr.play)
        self.window.context_menu_requested.connect(self._show_menu_at)
        self.overlay = None
        if self.toys_enabled:
            self.overlay = ToyOverlay(self.window)
            self.window.overlay = self.overlay
            self.overlay.show()
        self.notes = NoteManager(self)
        self.mic = MicListener()
        self.mic.loud_detected.connect(self._on_loud)
        self.mic.error_occurred.connect(self._on_mic_error)
        self._last_mic_error = ""
        self._build_tray()

        self.window.show()
        self.window.ensure_topmost()
        self.window.welcome()
        self.dock = None
        if self.toys_enabled:
            self.dock = ToyDock(self.window)
            self.window.dock = self.dock

        self.memes = None
        if self.memes_settings.get("enabled"):
            self.memes = MemeManager(self.window, memes_dir(), self.memes_settings)

        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(3500)
        self._topmost_timer.timeout.connect(self.window.ensure_topmost)
        self._topmost_timer.start()

        if audio:
            ok = self.mic.start()
        else:
            ok = False
            self.mic.last_error = "Микрофон отключён параметром --no-audio."
        if not ok:
            self.act_mute.blockSignals(True)
            self.act_mute.setChecked(True)
            self.act_mute.blockSignals(False)
            QTimer.singleShot(700, self._notify_mic_start_failure)
        self._update_tooltip()
        self.app.aboutToQuit.connect(self._cleanup)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(make_app_icon(), self)
        self.tray.setToolTip(APP_NAME)
        self.menu = QMenu()
        self.menu.setStyleSheet(
            "QMenu { background-color: #FFF9F0; border: 1px solid #D9C7AE; padding: 7px;"
            " font-family: 'Segoe UI'; font-size: 10pt; color: #40352F; }"
            "QMenu::item { padding: 8px 30px 8px 14px; border-radius: 7px; }"
            "QMenu::item:selected { background-color: #CDEBF8; color: #23333D; }"
            "QMenu::item:disabled { color: #9B9188; }"
            "QMenu::separator { height: 1px; background: #E8DACA; margin: 5px 8px; }"
            "QMenu::indicator { width: 14px; height: 14px; }"
        )
        self.act_note = QAction("Вызвать записку", self)
        self.act_feed = QAction("Покормить", self)
        self.act_mute = QAction("Выключить микрофон", self)
        self.act_mute.setCheckable(True)
        self.act_quit = QAction("Выход", self)
        self.menu.addAction(self.act_note)
        self.menu.addAction(self.act_feed)
        self.menu.addSeparator()
        self.menu.addAction(self.act_mute)
        self.menu.addSeparator()
        self.menu.addAction(self.act_quit)
        self.act_note.triggered.connect(lambda _checked=False: self.notes.show_note(force=True))
        self.act_feed.triggered.connect(lambda _checked=False: self._on_feed_action())
        self.act_mute.toggled.connect(self._on_mute_toggled)
        self.act_quit.triggered.connect(lambda _checked=False: self.quit())
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _show_menu_at(self, pos: QPoint):
        self.menu.popup(pos)

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._show_menu_at(QCursor.pos())

    def _on_feed_action(self):
        self.window.feed()
        self.window.ensure_topmost()

    def _on_loud(self, level: float):
        if self._quitting or self.act_mute.isChecked():
            return
        self.window.trigger_scare("microphone")

    def _on_mic_error(self, message: str):
        self._last_mic_error = message
        if not self.act_mute.isChecked() and not self._quitting:
            self.act_mute.blockSignals(True)
            self.act_mute.setChecked(True)
            self.act_mute.blockSignals(False)
            self._update_tooltip()

    def _notify_mic_start_failure(self):
        if self.act_mute.isChecked() and not self._quitting:
            self._notify("Микрофон недоступен", self.mic.last_error or "Не удалось открыть микрофон.")

    def _on_mute_toggled(self, checked: bool):
        if self._quitting:
            return
        if checked:
            self.mic.set_enabled(False)
            self._update_tooltip()
            self._notify("Микрофон выключен", "Котёнок больше не пугается громких звуков.")
            return
        ok = self.mic.set_enabled(True)
        if not ok:
            self.act_mute.blockSignals(True)
            self.act_mute.setChecked(True)
            self.act_mute.blockSignals(False)
            self._notify("Микрофон недоступен", self.mic.last_error or "Не удалось открыть микрофон. Снимите галочку ещё раз, чтобы повторить.")
        else:
            self._notify("Микрофон включён", f"Порог громкости {self.mic.threshold:.2f}. Хлопните или скажите слово — хионг испугается.")
        self._update_tooltip()

    def _notify(self, title: str, text: str):
        try:
            if self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
                self.tray.showMessage(APP_NAME, f"{title}. {text}", QSystemTrayIcon.MessageIcon.Information, 4000)
        except Exception:
            pass

    def _update_tooltip(self):
        mic_state = "выключен" if self.act_mute.isChecked() else "включён"
        toys_line = "\nИгрушки — кнопка у левого нижнего угла" if getattr(self, "toys_enabled", False) else ""
        memes = getattr(self, "memes", None)
        memes_line = "\nМемы: появляются сами из папки kittenMemes" if memes is not None and memes.count > 0 else ""
        self.tray.setToolTip(
            f"{APP_NAME} — хионг\n"
            f"Микрофон: {mic_state} (порог {self.mic.threshold:.2f})\n"
            "ЛКМ по котёнку — погладить, ПКМ — меню"
            f"{toys_line}{memes_line}"
        )

    def quit(self, *_args):
        if self._quitting:
            return
        self._quitting = True
        try:
            self._topmost_timer.stop()
        except Exception:
            pass
        self.mic.stop()
        self.notes.close_all()
        if getattr(self, "memes", None) is not None:
            try:
                self.memes.shutdown()
            except Exception:
                pass
        for widget in (getattr(self, "dock", None), getattr(self, "overlay", None)):
            if widget is not None:
                try:
                    widget.close()
                except Exception:
                    pass
        self.window.stop()
        self.window.close()
        self.purr.stop()
        try:
            self.menu.close()
            self.tray.hide()
        except Exception:
            pass
        self.app.quit()

    def _cleanup(self):
        self._quitting = True
        self.mic.stop()
        self.purr.stop()
        if getattr(self, "memes", None) is not None:
            try:
                self.memes.shutdown()
            except Exception:
                pass


def _set_windows_app_id():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MultiTool.DesktopLittleKitten")
    except Exception:
        pass


def main() -> int:
    args = [arg for arg in sys.argv if arg != "--no-audio"]
    audio_enabled = "--no-audio" not in sys.argv[1:]
    _set_windows_app_id()
    app = QApplication(args)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(make_app_icon())
    app.setQuitOnLastWindowClosed(False)
    controller = KittenApp(app, audio=audio_enabled)
    app._kitten_controller = controller
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
