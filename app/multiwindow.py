"""Геометрия мультиокон на сфере вокруг пользователя.

Панели висят на внутренней стороне сферы радиусом 2.1 м: позиция задаётся
азимутом и углом места, плоскость панели касательна к сфере, а нормаль
смотрит в центр — то есть на пользователя. Поэтому панель можно увести
в любой бок, вверх или вниз, и она всегда будет развёрнута к тебе.
"""

import math

SPHERE_RADIUS = 2.1
PANEL_MIN_SCALE = 0.4
PANEL_MAX_SCALE = 4.0
PANEL_STEP_DEG = 10.0

# Быстрые позиции: середина, бока и полюса сферы.
SNAP_ANGLES = {
    "left": (-90.0, 0.0),
    "right": (90.0, 0.0),
    "top": (0.0, 90.0),
    "bottom": (0.0, -90.0),
    "center": (0.0, 0.0),
}

# Куда кладутся новые панели: по кругу, чтобы сразу были видны.
# Дальше панель можно увести в любой бок, вверх или вниз — вся сфера.
DEFAULT_ANGLES = [
    (0.0, 0.0), (25.0, 0.0), (-25.0, 0.0), (0.0, 15.0), (0.0, -15.0),
]


def panel_size(aspect, height=0.55, max_width=0.9):
    """Базовый размер панели (ширина, высота) под пропорции окна."""
    aspect = max(0.15, min(5.0, aspect))
    width = height * aspect
    if width > max_width:
        width = max_width
        height = width / aspect
    return width, height


def clamp_scale(scale):
    return max(PANEL_MIN_SCALE, min(PANEL_MAX_SCALE, scale))


def clamp_angles(azimuth, elevation):
    """Азимут сворачивается в (-180, 180], угол места зажат в [-90, 90]."""
    az = (azimuth + 180.0) % 360.0 - 180.0
    el = max(-90.0, min(90.0, elevation))
    return az, el


def sphere_position(azimuth, elevation, radius=SPHERE_RADIUS):
    """Мировая точка на сфере: вперёд — -Z, вверх — +Y."""
    az = math.radians(azimuth)
    el = math.radians(elevation)
    cos_el = math.cos(el)
    return (radius * math.sin(az) * cos_el,
            radius * math.sin(el),
            -radius * math.cos(az) * cos_el)


def sphere_axes(azimuth, elevation):
    """Локальные оси панели (right, up, normal) в мировых координатах.

    normal смотрит из панели в центр сферы, up — вдоль меридиана к полюсу,
    right — ортогонально им. На экваторе это привычные вправо/вверх/на меня.
    """
    az = math.radians(azimuth)
    el = math.radians(elevation)
    sin_az, cos_az = math.sin(az), math.cos(az)
    sin_el, cos_el = math.sin(el), math.cos(el)
    right = (cos_az, 0.0, sin_az)
    up = (-sin_az * sin_el, cos_el, cos_az * sin_el)
    normal = (-sin_az * cos_el, -sin_el, cos_az * cos_el)
    return right, up, normal


def ray_panel_uv(ndc_x, ndc_y, f_x, f_y, cam_to_world, pos, axes, width, height):
    """UV точки, где луч взгляда пересекает плоскость панели.

    ndc_x/ndc_y — координаты мыши в NDC, f_x/f_y — диагональ проекции,
    cam_to_world — поворот камера→мир (3x3), axes — (right, up, normal).
    Возвращает (u, v) в [0, 1] или None, если луч прошёл мимо панели.
    """
    right, up, normal = axes
    if width <= 0.0 or height <= 0.0:
        return None
    dir_cam = (ndc_x / f_x, ndc_y / f_y, -1.0)
    d = tuple(
        cam_to_world[i][0] * dir_cam[0]
        + cam_to_world[i][1] * dir_cam[1]
        + cam_to_world[i][2] * dir_cam[2]
        for i in range(3)
    )
    denom = normal[0] * d[0] + normal[1] * d[1] + normal[2] * d[2]
    if abs(denom) < 1e-9:
        return None
    t = (pos[0] * normal[0] + pos[1] * normal[1] + pos[2] * normal[2]) / denom
    if t <= 0.0:
        return None
    rel = (t * d[0] - pos[0], t * d[1] - pos[1], t * d[2] - pos[2])
    u = 0.5 + (rel[0] * right[0] + rel[1] * right[1] + rel[2] * right[2]) / width
    v = 0.5 - (rel[0] * up[0] + rel[1] * up[1] + rel[2] * up[2]) / height
    if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
        return u, v
    return None
