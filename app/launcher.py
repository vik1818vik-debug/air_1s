"""Лаунчер: конфиг apps.json, поиск приложений и плитки с иконками.

Пользовательские приложения хранятся в apps.json в корне проекта:
    {"apps": [{"name": "Steam", "target": "C:\\...\\steam.exe"}],
     "hidden": ["C:\\...\\не нужный ярлык.lnk"],
     "settings": {"scan_start_menu": false, "max_tiles": 15}}

По умолчанию автопоиск ярлыков из меню «Пуск» выключен: показываются только
приложения, добавленные вручную. Включить можно в меню «Настройки» на плитках.
"""

import glob
import json
import math
import os
from dataclasses import dataclass
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

try:
    from .winicon import get_icon
except ImportError:  # запуск как скрипта из папки app/
    from winicon import get_icon

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "apps.json")

# Стартовый набор — записывается в apps.json при первом запуске.
# Остальное пользователь добавляет сам через плитку «Добавить».
CURATED = [
    ("Проводник", r"C:\Windows\explorer.exe"),
]

DEFAULT_SETTINGS = {
    "scan_start_menu": False,   # подтягивать ярлыки из меню «Пуск»
    "max_tiles": 15,            # максимум плиток приложений
    # рамка блюра по краям дисплея
    "soft_edges": True,
    "edge_width": 0.0275,       # толщина краевой полосы, 1–5% экрана
    "blur_radius": 0.014,       # максимальный блюр у кромки
    "corner_radius": 0.10,      # скругление углов кадра
    "blur_mode": "dark",        # dark (затемнение) | ice (лёд) | color (цвет)
    "frame_color": "#7fd4ff",   # цвет рамки для режима color
    # инерция HUD
    "hud_lag_tau": 0.18,        # время догона, с (меньше — быстрее)
    "hud_lag_max": 0.12,        # максимальное отставание, доля NDC
}

MAX_TILE_CHOICES = (8, 12, 15, 20)

# толщина полосы плавно меняется в этих пределах (доля экрана)
EDGE_WIDTH_MIN, EDGE_WIDTH_MAX = 0.01, 0.05
EDGE_WIDTH_STEP = 0.0025
BLUR_RADIUS_MIN, BLUR_RADIUS_MAX = 0.002, 0.04
BLUR_RADIUS_STEP = 0.001
CORNER_RADIUS_MIN, CORNER_RADIUS_MAX = 0.02, 0.25
CORNER_RADIUS_STEP = 0.01

BLUR_MODES = ("dark", "ice", "color")
BLUR_MODE_LABELS = {"dark": "Затемнение", "ice": "Лёд", "color": "Цвет"}

FRAME_COLORS = [
    ("Голубой", "#7fd4ff"),
    ("Белый", "#ffffff"),
    ("Зелёный", "#7dffb0"),
    ("Красный", "#ff6b6b"),
    ("Оранжевый", "#ffb35c"),
    ("Фиолетовый", "#b48cff"),
]

SKIP_WORDS = (
    "uninstall", "readme", "read me", "help", "documentation", "website",
    "release notes", "license", "changelog", "support", "manual",
)


@dataclass
class App:
    name: str
    target: str
    icon: Optional[Image.Image] = None


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _normalize_settings(raw):
    raw = raw if isinstance(raw, dict) else {}
    scan = raw.get("scan_start_menu", DEFAULT_SETTINGS["scan_start_menu"])
    soft = raw.get("soft_edges", DEFAULT_SETTINGS["soft_edges"])
    try:
        max_tiles = int(raw.get("max_tiles", DEFAULT_SETTINGS["max_tiles"]))
    except (TypeError, ValueError):
        max_tiles = DEFAULT_SETTINGS["max_tiles"]
    max_tiles = max(MAX_TILE_CHOICES[0], min(MAX_TILE_CHOICES[-1], max_tiles))

    def number(key, low, high):
        try:
            value = float(raw.get(key, DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            value = DEFAULT_SETTINGS[key]
        return max(low, min(high, value))

    mode = str(raw.get("blur_mode", DEFAULT_SETTINGS["blur_mode"])).lower()
    if mode not in BLUR_MODES:
        mode = DEFAULT_SETTINGS["blur_mode"]

    color = str(raw.get("frame_color", DEFAULT_SETTINGS["frame_color"])).lower()
    known = {value for _name, value in FRAME_COLORS}
    if color not in known:
        color = DEFAULT_SETTINGS["frame_color"]

    return {
        "scan_start_menu": bool(scan),
        "max_tiles": max_tiles,
        "soft_edges": bool(soft),
        "edge_width": number("edge_width", EDGE_WIDTH_MIN, EDGE_WIDTH_MAX),
        "blur_radius": number("blur_radius", BLUR_RADIUS_MIN, BLUR_RADIUS_MAX),
        "corner_radius": number("corner_radius", CORNER_RADIUS_MIN, CORNER_RADIUS_MAX),
        "blur_mode": mode,
        "frame_color": color,
        "hud_lag_tau": max(0.04, min(2.00, number("hud_lag_tau", 0.04, 2.00))),
        "hud_lag_max": max(0.02, min(1.00, number("hud_lag_max", 0.02, 1.00))),
    }


def hex_to_rgb(value, default=(1.0, 1.0, 1.0)):
    """'#rrggbb' -> (r, g, b) в 0..1."""
    try:
        text = str(value).lstrip("#")
        if len(text) != 6:
            return default
        return (int(text[0:2], 16) / 255.0,
                int(text[2:4], 16) / 255.0,
                int(text[4:6], 16) / 255.0)
    except (TypeError, ValueError):
        return default


def ensure_config():
    if os.path.exists(CONFIG_PATH):
        # миграция старых конфигов: добавляем блок настроек
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                data = {"apps": data}
            if isinstance(data, dict) and "settings" not in data:
                data["settings"] = dict(DEFAULT_SETTINGS)
                save_config(data)
        except Exception:
            pass
        return
    cfg = {
        "apps": [{"name": n, "target": t} for n, t in CURATED],
        "hidden": [],
        "settings": dict(DEFAULT_SETTINGS),
    }
    save_config(cfg)


def load_config():
    """Читает apps.json и нормализует записи."""
    ensure_config()
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print("apps.json:", e)
        data = {}

    if isinstance(data, list):  # допускаем просто список
        data = {"apps": data}

    apps = data.get("apps") or []
    hidden = data.get("hidden") or []
    norm = []
    for it in apps:
        if isinstance(it, str):
            target = it
            name = os.path.splitext(os.path.basename(it))[0]
            icon = None
        elif isinstance(it, dict):
            target = it.get("target") or ""
            name = it.get("name") or os.path.splitext(os.path.basename(target))[0]
            icon = it.get("icon")
        else:
            continue
        if not target:
            continue
        entry = {"name": name, "target": target}
        if icon:
            entry["icon"] = icon
        norm.append(entry)

    return {
        "apps": norm,
        "hidden": [h for h in hidden if isinstance(h, str)],
        "settings": _normalize_settings(data.get("settings")),
    }


def _icon_for(entry):
    icon_path = entry.get("icon")
    if icon_path and os.path.exists(icon_path):
        try:
            return Image.open(icon_path).convert("RGBA")
        except Exception:
            pass
    target = entry["target"]
    if os.path.exists(target):
        return get_icon(target)
    return None


def load_custom():
    return [App(e["name"], e["target"], _icon_for(e)) for e in load_config()["apps"]]


def remove_app(target):
    """Убирает приложение из конфига или скрывает найденный ярлык."""
    cfg = load_config()
    before = len(cfg["apps"])
    cfg["apps"] = [e for e in cfg["apps"] if e["target"] != target]
    removed = len(cfg["apps"]) != before
    if not removed and target not in cfg["hidden"]:
        cfg["hidden"].append(target)
    save_config(cfg)
    return removed


def _start_menu_dirs():
    dirs = []
    pd = os.environ.get("ProgramData")
    ad = os.environ.get("APPDATA")
    if pd:
        dirs.append(os.path.join(pd, r"Microsoft\Windows\Start Menu\Programs"))
    if ad:
        dirs.append(os.path.join(ad, r"Microsoft\Windows\Start Menu\Programs"))
    return [d for d in dirs if os.path.isdir(d)]


def _scan_shortcuts(limit=80):
    found = []
    seen = set()
    for d in _start_menu_dirs():
        for lnk in glob.glob(os.path.join(d, "**", "*.lnk"), recursive=True):
            name = os.path.splitext(os.path.basename(lnk))[0].strip()
            low = name.lower()
            if not name or low in seen:
                continue
            if any(w in low for w in SKIP_WORDS):
                continue
            seen.add(low)
            found.append((name, lnk))
            if len(found) >= limit:
                return found
    return found


def discover_apps(max_apps=None):
    """Приложения из apps.json (+ меню «Пуск», если включено в настройках)."""
    cfg = load_config()
    settings = cfg["settings"]
    limit = int(max_apps or settings["max_tiles"])
    limit = max(1, min(limit, settings["max_tiles"]))
    hidden = {h.lower() for h in cfg["hidden"]}
    apps = []
    seen = set()

    for e in cfg["apps"]:
        if len(apps) >= limit:
            break
        low = e["target"].lower()
        if low in seen:
            continue
        seen.add(low)
        apps.append(App(e["name"], e["target"], _icon_for(e)))

    if settings["scan_start_menu"]:
        for name, lnk in _scan_shortcuts(limit=limit * 3):
            if len(apps) >= limit:
                break
            low = lnk.lower()
            if low in hidden or low in seen:
                continue
            if any(name.lower() == a.name.lower() for a in apps):
                continue
            seen.add(low)
            apps.append(App(name, lnk, get_icon(lnk)))

    return apps


def _font(size):
    for name in ("segoeui.ttf", "arial.ttf", "tahoma.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(text, font, max_width, draw):
    words = text.split()
    lines, cur = [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if draw.textlength(test, font=font) <= max_width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:2]


def build_tile(app: App, size=256):
    """Рисует плитку приложения: иконка + название. Возвращает PIL.Image RGBA."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # фон
    d.rounded_rectangle([2, 2, size - 3, size - 3], radius=28,
                        fill=(34, 39, 52, 235), outline=(78, 92, 120, 255), width=2)
    # лёгкий блик сверху
    d.rounded_rectangle([2, 2, size - 3, size // 2], radius=28,
                        fill=(48, 56, 74, 90))

    # иконка
    icon_size = 128
    if app.icon is not None:
        ic = app.icon.convert("RGBA").resize((icon_size, icon_size), Image.LANCZOS)
        img.alpha_composite(ic, ((size - icon_size) // 2, 30))
    else:
        # заглушка: круг с инициалами
        initials = "".join(w[0] for w in app.name.split()[:2]).upper() or "?"
        d.ellipse([size // 2 - 64, 30, size // 2 + 64, 30 + icon_size],
                  fill=(70, 90, 140, 255))
        f = _font(64)
        bb = d.textbbox((0, 0), initials, font=f)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        d.text(((size - tw) / 2 - bb[0], 30 + (icon_size - th) / 2 - bb[1]),
               initials, font=f, fill=(255, 255, 255, 255))

    # название
    f = _font(24)
    lines = _wrap(app.name, f, size - 24, d)
    y = 176
    for line in lines:
        tw = d.textlength(line, font=f)
        d.text(((size - tw) / 2, y), line, font=f, fill=(225, 232, 245, 255))
        y += 30

    return img


def build_add_tile(size=256):
    """Серая плитка с плюсом — добавление приложения."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, size - 3, size - 3], radius=28,
                        fill=(38, 42, 54, 210), outline=(95, 105, 130, 255), width=2)

    cy = 92
    arm, thick = 44, 12
    d.rounded_rectangle([size // 2 - arm, cy - thick // 2,
                         size // 2 + arm, cy + thick // 2],
                        radius=6, fill=(175, 188, 212, 255))
    d.rounded_rectangle([size // 2 - thick // 2, cy - arm,
                         size // 2 + thick // 2, cy + arm],
                        radius=6, fill=(175, 188, 212, 255))

    f = _font(24)
    label = "Добавить"
    tw = d.textlength(label, font=f)
    d.text(((size - tw) / 2, 196), label, font=f, fill=(200, 210, 230, 255))
    return img


def build_window_tile(title, detail="", size=(512, 96)):
    """Пункт списка окон: заголовок окна и подпись (exe / статус)."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size[0] - 2, size[1] - 2], radius=14,
                        fill=(30, 36, 50, 240), outline=(80, 98, 136, 255), width=2)

    max_w = size[0] - 36
    f = _font(30)

    def fit(text, font):
        t = text
        while t and d.textlength(t, font=font) > max_w:
            t = t[:-1]
        return (t.rstrip()[:-1] + "…") if t != text else text

    d.text((16, 12), fit(title, f), font=f, fill=(232, 238, 250, 255))
    if detail:
        f2 = _font(18)
        d.text((16, 56), fit(detail, f2), font=f2, fill=(150, 165, 195, 255))
    return img


def build_hint_tile(text, size=(1200, 64)):
    """Полупрозрачная полоса-подсказка с горячими клавишами."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size[0] - 2, size[1] - 2], radius=18,
                        fill=(16, 19, 26, 220), outline=(62, 74, 98, 220), width=1)
    f = _font(24)
    tw = d.textlength(text, font=f)
    d.text(((size[0] - tw) / 2, (size[1] - 28) / 2), text, font=f,
           fill=(190, 200, 220, 255))
    return img


def build_settings_tile(size=256):
    """Плитка с шестерёнкой — вход в меню настроек."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, size - 3, size - 3], radius=28,
                        fill=(38, 42, 54, 210), outline=(95, 105, 130, 255), width=2)

    cx, cy = size // 2, 88
    color = (175, 188, 212, 255)
    teeth, r_out, r_in = 8, 58, 40
    for k in range(teeth):
        angle = 2 * math.pi * k / teeth
        half = math.pi / teeth * 0.55
        points = []
        for ang, rad in ((angle - half, r_in - 2), (angle - half, r_out),
                         (angle + half, r_out), (angle + half, r_in - 2)):
            points.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        d.polygon(points, fill=color)
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in], fill=color)
    d.ellipse([cx - 20, cy - 20, cx + 20, cy + 20], fill=(38, 42, 54, 255))

    f = _font(24)
    label = "Настройки"
    tw = d.textlength(label, font=f)
    d.text(((size - tw) / 2, 196), label, font=f, fill=(200, 210, 230, 255))
    return img


def build_setting_row(label, value, size=(640, 96)):
    """Строка меню настроек: подпись слева, значение справа."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size[0] - 2, size[1] - 2], radius=18,
                        fill=(30, 36, 50, 240), outline=(80, 98, 136, 255), width=2)
    f = _font(28)
    f2 = _font(26)
    d.text((22, (size[1] - 34) / 2), label, font=f, fill=(232, 238, 250, 255))
    tw = d.textlength(value, font=f2)
    d.text((size[0] - tw - 22, (size[1] - 30) / 2), value, font=f2,
           fill=(150, 215, 255, 255))
    return img


def build_text_tile(label, size=(512, 112), danger=False):
    """Прямоугольная кнопка с текстом для контекстного меню."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill = (58, 30, 36, 245) if danger else (32, 37, 49, 245)
    outline = (170, 70, 80, 255) if danger else (85, 98, 128, 255)
    d.rounded_rectangle([1, 1, size[0] - 2, size[1] - 2], radius=16,
                        fill=fill, outline=outline, width=2)
    f = _font(42)
    tw = d.textlength(label, font=f)
    d.text(((size[0] - tw) / 2, (size[1] - 42) / 2 - 3), label, font=f,
           fill=(235, 240, 250, 255))
    return img


def build_hud_clock(time_text, date_text, size=(460, 150)):
    """Часы и дата для HUD: тёмная скруглённая плашка."""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size[0] - 2, size[1] - 2], radius=26,
                        fill=(12, 15, 24, 220), outline=(70, 92, 124, 220),
                        width=2)
    ft = _font(76)
    fd = _font(24)
    d.text((24, 4), time_text, font=ft, fill=(245, 248, 255, 255))
    d.text((26, 106), date_text, font=fd, fill=(165, 190, 218, 255))
    return img


def build_hud_icon(icon, letter, size=96):
    """Иконка открытого окна в HUD (или буква, если иконки нет)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size - 2, size - 2], radius=20,
                        fill=(18, 22, 32, 220), outline=(70, 90, 120, 200),
                        width=2)
    if icon is not None:
        pad = 14
        ic = icon.convert("RGBA").resize((size - pad * 2, size - pad * 2),
                                         Image.LANCZOS)
        img.alpha_composite(ic, (pad, pad))
    else:
        f = _font(44)
        tw = d.textlength(letter, font=f)
        d.text(((size - tw) / 2, (size - 46) / 2), letter, font=f,
               fill=(190, 215, 245, 255))
    return img
