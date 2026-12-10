"""Курсор мыши для зеркала рабочего стола.

mss (GDI BitBlt) не захватывает системный курсор, поэтому рисуем его сами:
берём позицию через GetCursorPos и накладываем стрелку на кадр.
"""

import ctypes
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw

user32 = ctypes.windll.user32


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL

# классическая стрелка (координаты в «единицах», масштабируются)
ARROW = [(0, 0), (0, 20), (5, 15), (9, 24), (13, 22), (9, 14), (16, 14)]


def get_cursor_pos():
    p = POINT()
    if not user32.GetCursorPos(ctypes.byref(p)):
        return None
    return p.x, p.y


def make_cursor_sprite(scale=2, color=(255, 255, 255)):
    """Возвращает RGBA-массив стрелки курсора с чёрной обводкой."""
    pts = [(x * scale, y * scale) for x, y in ARROW]
    w = max(x for x, _ in pts) + 3
    h = max(y for _, y in pts) + 3
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # обводка: тот же полигон, сдвинутый на 1 px во все стороны
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            d.polygon([(x + 1 + dx, y + 1 + dy) for x, y in pts], fill=(0, 0, 0, 255))
    d.polygon([(x + 1, y + 1) for x, y in pts], fill=(*color, 255))
    return np.asarray(img, dtype=np.uint8)


def blend_cursor(frame, pos, sprite, offset=(0, 0)):
    """Накладывает спрайт курсора в кадр RGBA (uint8) на месте pos."""
    if pos is None:
        return
    x = int(pos[0]) - offset[0]
    y = int(pos[1]) - offset[1]
    h, w = frame.shape[:2]
    sh, sw = sprite.shape[:2]

    sx0 = max(0, -x)
    sy0 = max(0, -y)
    dx0 = max(0, x)
    dy0 = max(0, y)
    dx1 = min(w, x + sw)
    dy1 = min(h, y + sh)
    if dx1 <= dx0 or dy1 <= dy0:
        return

    sub = sprite[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    a = sub[:, :, 3:4].astype(np.float32) / 255.0
    region = frame[dy0:dy1, dx0:dx1]
    region[:, :, :3] = (
        sub[:, :, :3].astype(np.float32) * a
        + region[:, :, :3].astype(np.float32) * (1.0 - a)
    ).astype(np.uint8)
    region[:, :, 3] = 255
