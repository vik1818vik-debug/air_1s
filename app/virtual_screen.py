"""MVP 3DoF: виртуальный экран, привязанный к пространству.

Окно открывается на выбранном мониторе (по умолчанию — второй, т.е. очки).
Мир остаётся на месте, когда ты крутишь головой.

Клавиши:
    Tab       — лаунчер ↔ рабочий стол
    W         — мультиокна: выбрать окно Windows и повесить его в пространстве
    H         — скрыть/показать HUD (часы, дата, иконки окон)
    F9        — интерактив: SendInput (настоящий ввод) / PostMessage
    ← ↑ ↓ →   — выбор приложения (в лаунчере) / окна (в списке окон)
    Enter     — запустить приложение, добавить окно, поднять окно на передний план
    мышь      — навести/кликнуть по плитке (курсор должен быть на экране очков)
    F5        — перечитать apps.json (после добавления приложения)
    Insert    — добавить плитку (диалог выбора приложения)
    Shift+Del — убрать выбранную плитку из apps.json
    Ctrl+Alt+L — лаунчер ↔ рабочий стол (глобально, из любого окна)
    Ctrl+Alt+Q — выход (глобально)
    R         — ре-центровка (текущее направление = вперёд)
    G         — вкл/выкл сетку
    ↑ / ↓     — поднять / опустить экран (в режиме рабочего стола)
    Esc / Q   — выход

Запуск:
    python app\\virtual_screen.py --monitor 1
    python app\\virtual_screen.py --monitor 1 --capture     (трансляция рабочего стола)
    python app\\virtual_screen.py --monitor 1 --start screen (сразу рабочий стол)
    python app\\virtual_screen.py --frames 600              (авто-выход, для теста)
    python app\\virtual_screen.py --fixed-view              (без IMU, проверка раскладки)
"""

import argparse
import ctypes
import datetime
import math
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes

import numpy as np

try:
    import glfw
    import moderngl
except ImportError:
    print("Нужны moderngl и glfw:  pip install moderngl glfw")
    raise

sys.path.insert(0, ".")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rayneo import RayNeoGlasses, MadgwickAHRS, set_display_mode
from launcher import (MAX_TILE_CHOICES, BLUR_MODES, BLUR_MODE_LABELS, FRAME_COLORS,
                      EDGE_WIDTH_MIN, EDGE_WIDTH_MAX, EDGE_WIDTH_STEP,
                      BLUR_RADIUS_MIN, BLUR_RADIUS_MAX, BLUR_RADIUS_STEP,
                      CORNER_RADIUS_MIN, CORNER_RADIUS_MAX, CORNER_RADIUS_STEP,
                      hex_to_rgb, discover_apps, build_tile, build_add_tile,
                      build_text_tile, build_window_tile, build_hint_tile,
                      build_settings_tile, build_setting_row, build_hud_clock,
                      build_hud_icon, remove_app,
                      load_config, save_config)
from wincursor import get_cursor_pos, make_cursor_sprite, blend_cursor
from winicon import get_window_icon
from wincapture import (list_windows, WindowCapture, is_valid_window,
                        set_foreground, window_rect, POINT)
from wininput import (client_origin, focused_window, key_text_char, point_target,
                      post_char, post_key, post_mouse_button, post_mouse_move,
                      post_wheel, send_key_scancode, send_mouse_button,
                      send_mouse_wheel, send_unicode_char, vk_from_scancode)
from multiwindow import (DEFAULT_ANGLES, PANEL_STEP_DEG, SNAP_ANGLES,
                         clamp_angles, clamp_scale, panel_size, ray_panel_uv,
                         sphere_axes, sphere_position)
from hotkey import HotkeyThread, MOD_CONTROL, MOD_ALT
from dialogs import DialogWorker

# --- Win32 для захвата нативного диалога в SBS-сцену ---
_u32 = ctypes.windll.user32
_u32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                                 wintypes.LPARAM), wintypes.LPARAM]
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                          ctypes.POINTER(wintypes.DWORD)]
_u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wintypes.UINT]
_u32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, POINT,
                                        wintypes.UINT]
_u32.ChildWindowFromPointEx.restype = wintypes.HWND
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                              ctypes.c_ssize_t]
_u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_u32.GetForegroundWindow.argtypes = []
_u32.GetForegroundWindow.restype = wintypes.HWND

_k32 = ctypes.windll.kernel32
_k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
_k32.GetDriveTypeW.restype = wintypes.UINT

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
CWP_SKIPINVISIBLE = 0x0001
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A


def find_native_dialog_hwnd():
    """HWND диалога #32770 нашего процесса (файловый диалог Windows)."""
    own_pid = os.getpid()
    found = []

    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != own_pid:
            return True
        cls = ctypes.create_unicode_buffer(64)
        _u32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "#32770":
            found.append(int(hwnd))
        return True

    _u32.EnumWindows(
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback),
        0)
    return found[0] if found else 0


def move_dialog_offscreen(hwnd):
    _u32.SetWindowPos(hwnd, None, -4000, -4000, 0, 0,
                      SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)


def _dialog_child_at(hwnd, screen_x, screen_y):
    target = hwnd
    for _ in range(6):
        p = POINT(int(screen_x), int(screen_y))
        _u32.ScreenToClient(target, ctypes.byref(p))
        child = _u32.ChildWindowFromPointEx(target, p, CWP_SKIPINVISIBLE)
        if not child or int(child) == int(target):
            break
        target = child
    p = POINT(int(screen_x), int(screen_y))
    _u32.ScreenToClient(target, ctypes.byref(p))
    return target, p.x, p.y


def _dialog_screen_point(hwnd, cx, cy):
    p = POINT(int(cx), int(cy))
    _u32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y


def forward_dialog_mouse(hwnd, cx, cy, message, wheel=0):
    sx, sy = _dialog_screen_point(hwnd, cx, cy)
    target, tx, ty = _dialog_child_at(hwnd, sx, sy)
    lparam = ((ty & 0xFFFF) << 16) | (tx & 0xFFFF)
    if message == WM_MOUSEWHEEL:
        wparam = ((int(wheel) & 0xFFFF) << 16)
        lparam = ((sy & 0xFFFF) << 16) | (sx & 0xFFFF)
    elif message == WM_LBUTTONDOWN:
        wparam = 0x0001
    else:
        wparam = 0
    _u32.PostMessageW(target, message, wparam, lparam)



VERT = """
#version 330
uniform mat4 mvp;
in vec3 in_pos;
in vec3 in_col;
out vec3 v_col;
void main() {
    v_col = in_col;
    gl_Position = mvp * vec4(in_pos, 1.0);
}
"""

FRAG = """
#version 330
in vec3 v_col;
out vec4 f_color;
void main() { f_color = vec4(v_col, 1.0); }
"""

QUAD_VERT = """
#version 330
uniform mat4 mvp;
in vec3 in_pos;
in vec2 in_uv;
out vec2 v_uv;
void main() {
    v_uv = in_uv;
    gl_Position = mvp * vec4(in_pos, 1.0);
}
"""

QUAD_FRAG_CHECKER = """
#version 330
in vec2 v_uv;
out vec4 f_color;
void main() {
    vec2 g = floor(v_uv * vec2(16.0, 9.0));
    float c = mod(g.x + g.y, 2.0);
    vec3 base = mix(vec3(0.10, 0.12, 0.16), vec3(0.22, 0.26, 0.34), c);
    float b = step(0.985, max(abs(v_uv.x - 0.5), abs(v_uv.y - 0.5)) * 2.0);
    base = mix(base, vec3(0.1, 0.8, 1.0), b);
    f_color = vec4(base, 1.0);
}
"""

QUAD_FRAG_TEXTURE = """
#version 330
uniform sampler2D tex;
in vec2 v_uv;
out vec4 f_color;
void main() { f_color = texture(tex, v_uv); }
"""

QUAD_FRAG_BGRA = """
#version 330
uniform sampler2D tex;
in vec2 v_uv;
out vec4 f_color;
void main() {
    vec4 c = texture(tex, v_uv);
    f_color = vec4(c.b, c.g, c.r, c.a);
}
"""

POST_VERT = """
#version 330
in vec2 in_pos;
in vec2 in_uv;
out vec2 v_uv;
void main() {
    v_uv = in_uv;
    gl_Position = vec4(in_pos, 0.0, 1.0);
}
"""

POST_FRAG = """
#version 330
uniform sampler2D tex;
uniform float edge;     // толщина краевой полосы (UV)
uniform float radius;   // максимальный радиус размытия у края (UV)
uniform float corner;   // радиус скругления углов кадра (UV)
uniform vec3 tint;      // цвет рамки для режимов «лёд»/«цвет»
uniform int blend;      // 0 — затемнение, 1 — плавно к цвету tint
uniform int stereo;     // 1 — кадр SBS: две половины для глаз
in vec2 v_uv;
out vec4 f_color;

// расстояние до скруглённого прямоугольника кадра:
// 0 на границе, >0 внутри, <0 в срезанных углах
float frame_distance(vec2 uv, float r) {
    vec2 p = abs(uv - 0.5);
    vec2 q = p - (vec2(0.5) - r);
    float sd = length(max(q, vec2(0.0))) + min(max(q.x, q.y), 0.0) - r;
    return -sd;
}

vec3 sample_uv(vec2 uv) {
    return texture(tex, uv).rgb;
}

// локальные координаты половины: x=0 — внешний край, x=1 — шов между глазами
vec3 sample_stereo(vec2 local, bool right) {
    local = clamp(local, vec2(0.0), vec2(1.0));
    vec2 uv = right ? vec2(1.0 - local.x * 0.5, local.y)
                    : vec2(local.x * 0.5, local.y);
    return texture(tex, uv).rgb;
}

void main() {
    bool is_stereo = stereo == 1;
    bool right = is_stereo && v_uv.x >= 0.5;
    vec2 local = v_uv;
    float d;
    if (is_stereo) {
        // у шва не гасим: считаем расстояние только до внешних краёв,
        // скругляя два внешних угла половины
        local = vec2(right ? (1.0 - v_uv.x) * 2.0 : v_uv.x * 2.0, v_uv.y);
        float x = local.x;
        float y = local.y;
        d = min(x, min(y, 1.0 - y));
        float r = corner;
        if (x < r && y < r) {
            d = min(d, r - length(vec2(r - x, r - y)));
        }
        if (x < r && y > 1.0 - r) {
            d = min(d, r - length(vec2(r - x, y - (1.0 - r))));
        }
    } else {
        d = frame_distance(v_uv, corner);
    }

    float t = clamp(d / edge, 0.0, 1.0);
    float ease = t * t * (3.0 - 2.0 * t);
    float r = radius * (1.0 - ease);
    vec3 c;
    if (r < 1e-5) {
        c = is_stereo ? sample_stereo(local, right) : sample_uv(v_uv);
    } else {
        vec2 s = vec2(r, r);
        if (is_stereo) {
            c  = sample_stereo(local, right) * 0.25;
            c += sample_stereo(local + vec2(s.x, 0.0), right) * 0.125;
            c += sample_stereo(local - vec2(s.x, 0.0), right) * 0.125;
            c += sample_stereo(local + vec2(0.0, s.y), right) * 0.125;
            c += sample_stereo(local - vec2(0.0, s.y), right) * 0.125;
            c += sample_stereo(local + s, right) * 0.0625;
            c += sample_stereo(local + vec2(-s.x, s.y), right) * 0.0625;
            c += sample_stereo(local + vec2(s.x, -s.y), right) * 0.0625;
            c += sample_stereo(local - s, right) * 0.0625;
        } else {
            c  = sample_uv(v_uv) * 0.25;
            c += sample_uv(v_uv + vec2(s.x, 0.0)) * 0.125;
            c += sample_uv(v_uv - vec2(s.x, 0.0)) * 0.125;
            c += sample_uv(v_uv + vec2(0.0, s.y)) * 0.125;
            c += sample_uv(v_uv - vec2(0.0, s.y)) * 0.125;
            c += sample_uv(v_uv + s) * 0.0625;
            c += sample_uv(v_uv + vec2(-s.x, s.y)) * 0.0625;
            c += sample_uv(v_uv + vec2(s.x, -s.y)) * 0.0625;
            c += sample_uv(v_uv - s) * 0.0625;
        }
    }
    vec3 result = (blend == 0) ? (c * ease) : mix(c, tint, 1.0 - ease);
    f_color = vec4(result, 1.0);
}
"""


def perspective(fovy_deg, aspect, near, far):
    f = 1.0 / math.tan(math.radians(fovy_deg) / 2.0)
    m = np.zeros((4, 4), dtype="f4")
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = (2 * far * near) / (near - far)
    m[3, 2] = -1.0
    return m


def level_reference(R, P):
    """Опорная ориентация только по рысканию (горизонт), без наклона/крена.

    R: устройство -> мир (Z вверх), P: камера -> устройство.
    Возвращает R0_level: камера -> мир, у которой «вперёд» горизонтально,
    а «вверх» совпадает с мировой вертикалью. Тогда экран висит на уровне
    глаз, даже если в момент ре-центровки ты смотрел вниз.
    """
    Rc = R @ P
    fwd = Rc @ np.array([0.0, 0.0, -1.0])
    up_w = np.array([0.0, 0.0, 1.0])

    fwd_h = fwd - np.dot(fwd, up_w) * up_w
    n = np.linalg.norm(fwd_h)
    if n < 1e-4:
        # смотрим строго вверх/вниз — берём верх камеры как горизонталь
        fwd_h = Rc @ np.array([0.0, 1.0, 0.0])
        fwd_h = fwd_h - np.dot(fwd_h, up_w) * up_w
        n = np.linalg.norm(fwd_h)
        if n < 1e-4:
            fwd_h = np.array([0.0, 1.0, 0.0])
            n = 1.0
    fwd_h = fwd_h / n

    right = np.cross(fwd_h, up_w)
    return np.column_stack([right, up_w, -fwd_h])


class ImuThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.rot = np.eye(3, dtype=float)
        self.yaw_deg = 0.0
        self.rate_hz = 0.0
        self.running = True
        self.error = None
        self.ready = False
        self.calibrating = True
        self.calib_samples = 0
        self.calib_progress = 0.0
        # P: система координат камеры (X вправо, Y вверх, -Z вперёд)
        # выражена в осях устройства. Определяется по гравитации при калибровке.
        self.P = np.eye(3)
        # сглаженный вектор гравитации в осях устройства
        self.gravity = None
        # очередь команд в очки (3D/2D режим панели) — HID пишет только этот поток
        self._cmd_lock = threading.Lock()
        self._commands = []

    def request(self, command, value=0):
        with self._cmd_lock:
            self._commands.append((command, value))

    def _flush_commands(self, glasses):
        with self._cmd_lock:
            commands = self._commands[:]
            self._commands.clear()
        for command, value in commands:
            try:
                glasses.send(command, value)
            except Exception:
                pass

    @staticmethod
    def _frame_from_gravity(g):
        """Строит P (камера -> устройство) по вектору гравитации в покое.

        Акселерометр в покое показывает «вверх» (реакцию на гравитацию),
        значит верх = +g. Вперёд берём -Z устройства (так же трактует оси
        эталонный OpenVR-драйвер), затем ортогонализуем. Так ось рыскания
        всегда совпадает с физическим верхом.
        """
        up = np.asarray(g, dtype=float)
        n = np.linalg.norm(up)
        if n < 1e-3:
            return np.eye(3)
        up = up / n

        fwd = np.array([0.0, 0.0, -1.0])
        fwd -= np.dot(fwd, up) * up
        nf = np.linalg.norm(fwd)
        if nf < 1e-3:
            fwd = np.array([0.0, -1.0, 0.0])
            fwd -= np.dot(fwd, up) * up
            nf = np.linalg.norm(fwd)
            if nf < 1e-3:
                return np.eye(3)
        fwd /= nf

        right = np.cross(fwd, up)      # right x up = -fwd (назад)
        return np.column_stack([right, up, -fwd])

    def run(self):
        try:
            with RayNeoGlasses() as g:
                g.enable_imu()
                self._flush_commands(g)
                time.sleep(0.15)
                ahrs = MadgwickAHRS(beta=0.06)
                last = time.perf_counter()
                t_rate, n_rate = last, 0
                bias_samples = []
                acc_samples = []
                still_since = None
                calib_start = time.perf_counter()
                for imu in g.frames():
                    self._flush_commands(g)
                    now = time.perf_counter()
                    dt = max(1e-4, now - last)
                    last = now

                    # Калибровка: ждём непрерывной неподвижности ~1.2 с,
                    # параллельно фильтр «успокаивается» по акселерометру.
                    if self.calibrating:
                        gnorm = math.sqrt(sum(v * v for v in imu.gyro_dps))
                        if gnorm < 5.0:
                            if still_since is None:
                                still_since = now
                            bias_samples.append(imu.gyro_rad)
                            acc_samples.append(imu.acc)
                            if len(bias_samples) > 600:
                                bias_samples.pop(0)
                                acc_samples.pop(0)
                        else:
                            still_since = None
                            bias_samples.clear()
                            acc_samples.clear()

                        self.calib_progress = (min(1.0, (now - still_since) / 1.0)
                                               if still_since is not None else 0.0)

                        if (still_since is not None
                                and now - still_since >= 1.0
                                and len(bias_samples) >= 120):
                            ahrs.gyro_bias = np.mean(np.array(bias_samples), axis=0)
                            g0 = np.mean(np.array(acc_samples), axis=0)
                            self.P = self._frame_from_gravity(g0)
                            self.calibrating = False
                        elif now - calib_start > 6.0 and len(bias_samples) >= 30:
                            # защита от «не могу замереть»: берём что есть
                            ahrs.gyro_bias = np.mean(np.array(bias_samples), axis=0)
                            g0 = np.mean(np.array(acc_samples), axis=0)
                            self.P = self._frame_from_gravity(g0)
                            self.calibrating = False

                    ahrs.update(imu.gyro_rad, imu.acc, dt)

                    # сглаженная гравитация (нужна для определения осей при ре-центровке)
                    if self.gravity is None:
                        self.gravity = np.array(imu.acc, dtype=float)
                    else:
                        self.gravity = 0.9 * self.gravity + 0.1 * np.array(imu.acc, dtype=float)

                    n_rate += 1
                    if now - t_rate >= 0.5:
                        self.rate_hz = n_rate / (now - t_rate)
                        t_rate, n_rate = now, 0
                    with self.lock:
                        self.rot = ahrs.rotation_matrix()
                        self.yaw_deg = ahrs.euler_deg[2]
                        self.calib_samples = len(bias_samples)
                        self.ready = not self.calibrating
                    if not self.running:
                        break
        except Exception as e:
            self.error = e


def main():
    try:
        # консоль может быть в cp1251/cp866 — не падаем на «⚠» и стрелках
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--frames", type=int, default=0)
    ap.add_argument("--capture", action="store_true", help="транслировать основной экран на виртуальный")
    ap.add_argument("--snapshot", default=None, help="сохранить кадр в PNG (для проверки)")
    ap.add_argument("--snapshot-frame", type=int, default=59,
                    help="номер кадра для --snapshot (для автотестов)")
    ap.add_argument("--start", choices=["launcher", "screen", "picker"], default="launcher",
                    help="стартовый режим: лаунчер, рабочий стол или список окон")
    ap.add_argument("--fixed-view", action="store_true",
                    help="не использовать IMU (проверка раскладки без очков)")
    ap.add_argument("--windows", type=int, default=0,
                    help="сразу повесить N окон в пространстве (для проверки)")
    ap.add_argument("--stereo", action="store_true",
                    help="SBS-стерео: две камеры на IPD, 3D-режим панели")
    ap.add_argument("--sendinput", action="store_true",
                    help="интерактив через настоящий SendInput, а не PostMessage")
    ap.add_argument("--ipd", type=float, default=63.0,
                    help="межзрачковое расстояние, мм")
    ap.add_argument("--conv", type=float, default=2.1,
                    help="дистанция нулевого параллакса, м")
    args = ap.parse_args()

    stereo = [bool(args.stereo)]
    sendinput_mode = [bool(args.sendinput)]
    ipd_m = max(0.03, min(0.09, args.ipd / 1000.0))
    conv = max(0.5, args.conv)

    # переключаем панель очков до создания окна, чтобы Windows увидела
    # новое разрешение (в 3D-режиме RayNeo отдаёт 3840x1080)
    set_display_mode(stereo[0], settle=1.2 if stereo[0] else 0.25)

    imu = ImuThread()
    imu.start()

    if not glfw.init():
        raise SystemExit("glfw.init failed")
    monitors = glfw.get_monitors()
    if not monitors:
        raise SystemExit("нет мониторов")
    print("Мониторы:")
    for i, m in enumerate(monitors):
        md = glfw.get_video_mode(m)
        pos = glfw.get_monitor_pos(m)
        try:
            name = glfw.get_monitor_name(m)
        except Exception:
            name = "?"
        print(f"  #{i}: {md.size.width}x{md.size.height} @ {pos[0]},{pos[1]}  {name}")
    idx = min(args.monitor, len(monitors) - 1)
    mon = monitors[idx]
    vid_mode = glfw.get_video_mode(mon)
    w, h = vid_mode.size.width, vid_mode.size.height

    uniq = {(glfw.get_video_mode(m).size.width,
             glfw.get_video_mode(m).size.height,
             tuple(glfw.get_monitor_pos(m))) for m in monitors}
    if len(uniq) < len(monitors) or len(monitors) == 1:
        print("\n⚠ Похоже, экраны в режиме «Дублировать».")
        print("  Нажми Win+P и выбери «Расширить» — тогда очки станут отдельным")
        print("  экраном, и на них можно будет показывать AR, не закрывая рабочий стол.\n")

    print(f"Окно на мониторе #{idx}: {w}x{h}")

    glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
    glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
    glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
    glfw.window_hint(glfw.DECORATED, glfw.FALSE)
    glfw.window_hint(glfw.FLOATING, glfw.TRUE)
    win = glfw.create_window(w, h, "RayNeo 3DoF", None, None)
    if not win:
        glfw.terminate()
        raise SystemExit("не удалось создать окно")
    pos = glfw.get_monitor_pos(mon)
    glfw.set_window_pos(win, pos[0], pos[1])
    glfw.focus_window(win)
    try:
        # консоль запуска может перехватывать фокус — забираем его у неё,
        # иначе первый клик мышью уходит в консоль
        ctypes.windll.user32.SetForegroundWindow(
            ctypes.c_void_p(glfw.get_win32_window(win)))
    except Exception:
        pass
    glfw.make_context_current(win)
    glfw.set_input_mode(win, glfw.CURSOR, glfw.CURSOR_HIDDEN)
    glfw.swap_interval(1)
    ctx = moderngl.create_context()

    prog = ctx.program(vertex_shader=VERT, fragment_shader=FRAG)
    if args.capture:
        qprog = ctx.program(vertex_shader=QUAD_VERT, fragment_shader=QUAD_FRAG_TEXTURE)
        qprog["tex"] = 0
    else:
        qprog = ctx.program(vertex_shader=QUAD_VERT, fragment_shader=QUAD_FRAG_CHECKER)

    # --- сетка ---
    verts = []
    n = 12
    step = 0.5
    y = -1.0
    for i in range(-n, n + 1):
        x = i * step
        c = (1.0, 0.3, 0.3) if i == 0 else (0.25, 0.30, 0.38)
        verts += [x, y, -n * step, *c, x, y, n * step, *c]
        c2 = (0.3, 1.0, 0.4) if i == 0 else (0.25, 0.30, 0.38)
        verts += [-n * step, y, x, *c2, n * step, y, x, *c2]
    vbo = ctx.buffer(np.array(verts, dtype="f4").tobytes())
    vao = ctx.vertex_array(prog, [(vbo, "3f 3f", "in_pos", "in_col")])

    # --- виртуальный экран 16:9, 1.6 x 0.9 м на расстоянии 2.2 м ---
    qw, qh, qz = 1.6, 0.9, -2.2
    screen_y = [0.0]

    def screen_verts(dy):
        y0, y1 = -qh + dy, qh + dy
        return np.array([
            -qw, y0, qz, 0.0, 1.0,
             qw, y0, qz, 1.0, 1.0,
             qw, y1, qz, 1.0, 0.0,
            -qw, y0, qz, 0.0, 1.0,
             qw, y1, qz, 1.0, 0.0,
            -qw, y1, qz, 0.0, 0.0,
        ], dtype="f4")

    qvbo = ctx.buffer(screen_verts(screen_y[0]).tobytes())
    qvao = ctx.vertex_array(qprog, [(qvbo, "3f 2f", "in_pos", "in_uv")])

    # --- лаунчер: плитки приложений ---
    ctx.enable(moderngl.BLEND)
    ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA

    tile_prog = ctx.program(vertex_shader=QUAD_VERT, fragment_shader=QUAD_FRAG_TEXTURE)
    tile_prog["tex"] = 0
    tile_quad = np.array([
        -0.5, -0.5, 0.0, 0.0, 1.0,
         0.5, -0.5, 0.0, 1.0, 1.0,
         0.5,  0.5, 0.0, 1.0, 0.0,
        -0.5, -0.5, 0.0, 0.0, 1.0,
         0.5,  0.5, 0.0, 1.0, 0.0,
        -0.5,  0.5, 0.0, 0.0, 0.0,
    ], dtype="f4")
    tile_vbo = ctx.buffer(tile_quad.tobytes())
    tile_vao = ctx.vertex_array(tile_prog, [(tile_vbo, "3f 2f", "in_pos", "in_uv")])

    # панели мультиокон: кадры приходят в BGRA — каналы меняем в шейдере
    panel_prog = ctx.program(vertex_shader=QUAD_VERT, fragment_shader=QUAD_FRAG_BGRA)
    panel_prog["tex"] = 0
    panel_vao = ctx.vertex_array(panel_prog, [(tile_vbo, "3f 2f", "in_pos", "in_uv")])

    # --- пост-проход: края кадра растворяются в чёрном, чтобы не было видно
    #     резкой прямоугольной границы LCD ---
    scene_tex = ctx.texture((w, h), 4)
    scene_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
    scene_fbo = ctx.framebuffer(color_attachments=[scene_tex])
    post_prog = ctx.program(vertex_shader=POST_VERT, fragment_shader=POST_FRAG)
    post_prog["tex"] = 0
    post_prog["edge"] = 0.0275
    post_prog["radius"] = 0.014
    post_prog["corner"] = 0.10
    post_quad = np.array([
        -1.0, -1.0, 0.0, 0.0,
         1.0, -1.0, 1.0, 0.0,
         1.0,  1.0, 1.0, 1.0,
        -1.0, -1.0, 0.0, 0.0,
         1.0,  1.0, 1.0, 1.0,
        -1.0,  1.0, 0.0, 1.0,
    ], dtype="f4")
    post_vbo = ctx.buffer(post_quad.tobytes())
    post_vao = ctx.vertex_array(post_prog, [(post_vbo, "2f 2f", "in_pos", "in_uv")])

    # рамка блюра дисплея: параметры из apps.json (меняются в «Настройках»)
    soft_edges = [True]

    def apply_display_settings():
        st = load_config()["settings"]
        soft_edges[0] = bool(st["soft_edges"])
        post_prog["edge"] = float(st["edge_width"])
        post_prog["radius"] = float(st["blur_radius"])
        post_prog["corner"] = float(st["corner_radius"])
        mode = st["blur_mode"]
        if mode == "ice":
            post_prog["tint"] = (0.62, 0.82, 1.0)
            post_prog["blend"] = 1
        elif mode == "color":
            post_prog["tint"] = hex_to_rgb(st["frame_color"], (1.0, 1.0, 1.0))
            post_prog["blend"] = 1
        else:
            post_prog["tint"] = (0.0, 0.0, 0.0)
            post_prog["blend"] = 0

    apply_display_settings()

    apps = []
    app_textures = []
    tile_positions = []
    sel = [0]
    hover = [-1]
    menu_for = [-1]     # индекс плитки, для которой открыто меню
    menu_state = [0]    # 0 — закрыто, 1 — основное, 2 — подтверждение удаления
    menu_hover = [-1]
    dialog = [None]

    sel_tex = ctx.texture((1, 1), 4, bytes([90, 200, 255, 255]))
    sel_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
    act_tex = ctx.texture((1, 1), 4, bytes([80, 255, 150, 255]))
    act_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)

    def make_tex(img):
        t = ctx.texture(img.size, 4, img.tobytes())
        t.filter = (moderngl.LINEAR, moderngl.LINEAR)
        return t

    add_tex = make_tex(build_add_tile())
    settings_tex = make_tex(build_settings_tile())
    menu_tex = {
        "Изменить": make_tex(build_text_tile("Изменить")),
        "Удалить": make_tex(build_text_tile("Удалить", danger=True)),
        "Удалить точно": make_tex(build_text_tile("Точно удалить", danger=True)),
        "Отмена": make_tex(build_text_tile("Отмена")),
    }
    menu_w = 0.44
    menu_h = menu_w * 112 / 512
    menu_gap = 0.012

    # раскладка плиток: 4 в ряд, последняя — «Добавить»
    cols = 4
    tw, th = 0.34, 0.28
    gx, gy = 0.05, 0.05
    tile_z = -2.4
    tile_y0 = 0.02

    def layout_positions(count):
        rows = max(1, (count + cols - 1) // cols)
        total_h = rows * th + (rows - 1) * gy
        out = []
        for i in range(count):
            r, c = divmod(i, cols)
            in_row = min(cols, count - r * cols)   # последний ряд может быть короче
            row_w = in_row * tw + (in_row - 1) * gx
            cx = -row_w / 2 + tw / 2 + c * (tw + gx)
            cy = tile_y0 + total_h / 2 - th / 2 - r * (th + gy)
            out.append((cx, cy, tile_z))
        return out

    def menu_items():
        if menu_state[0] == 1:
            return [("Изменить", "edit"), ("Удалить", "ask"), ("Отмена", "close")]
        if menu_state[0] == 2:
            return [("Удалить точно", "delete"), ("Отмена", "close")]
        return []

    def menu_quads(idx):
        cx, cy, cz = tile_positions[idx]
        if cx > 0.2:  # у правого края раскрываем меню влево
            x = cx - tw / 2 - menu_w / 2 - 0.03
        else:
            x = cx + tw / 2 + menu_w / 2 + 0.03
        items = menu_items()
        y0 = cy + (len(items) - 1) * (menu_h + menu_gap) / 2
        return [(x, y0 - k * (menu_h + menu_gap), cz + 0.03, menu_w, menu_h)
                for k in range(len(items))]

    def reload_launcher():
        for t in app_textures:
            try:
                t.release()
            except Exception:
                pass
        app_textures.clear()
        try:
            found = discover_apps()
        except Exception as e:
            print("Лаунчер не загрузился:", e)
            return
        apps[:] = found
        for a in apps:
            img = build_tile(a)
            tex = ctx.texture((256, 256), 4, img.tobytes())
            tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
            app_textures.append(tex)
        tile_positions[:] = layout_positions(len(apps) + 2)
        if sel[0] >= len(apps) + 2:
            sel[0] = max(0, len(apps) + 1)
        hover[0] = -1
        menu_state[0] = 0
        menu_for[0] = -1
        menu_hover[0] = -1
        print(f"Лаунчер: {len(apps)} приложений")

    def model_matrix(cx, cy, cz, sx, sy):
        m = np.eye(4, dtype="f4")
        m[0, 0] = sx
        m[1, 1] = sy
        m[0, 3] = cx
        m[1, 3] = cy
        m[2, 3] = cz
        return m

    def quad_at(mx, my, view, quads, proj_m=None, vw=None, vh=None):
        """Индекс квада под точкой окна (mx, my) или -1.

        vw/vh — размер вьюпорта: в SBS-стерео попадание считаем внутри
        половины экрана, где стоит курсор.
        """
        proj_m = proj if proj_m is None else proj_m
        vw = w if vw is None else vw
        vh = h if vh is None else vh
        for i, (cx, cy, cz, sx, sy) in enumerate(quads):
            m = proj_m @ view @ model_matrix(cx, cy, cz, sx, sy)
            poly = []
            for x, y in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
                v = m @ np.array([x, y, 0.0, 1.0], dtype="f4")
                if v[3] <= 0.0:
                    poly = []
                    break
                ndc = v[:3] / v[3]
                poly.append(((ndc[0] * 0.5 + 0.5) * vw,
                             (1.0 - (ndc[1] * 0.5 + 0.5)) * vh))
            if len(poly) != 4:
                continue
            inside = True
            for k in range(4):
                ax, ay = poly[k]
                bx, by = poly[(k + 1) % 4]
                if (bx - ax) * (my - ay) - (by - ay) * (mx - ax) > 0.0:
                    inside = False
                    break
            if inside:
                return i
        return -1

    def tile_at(mx, my, view, proj_m=None, vw=None, vh=None):
        quads = [(cx, cy, cz, tw, th) for cx, cy, cz in tile_positions]
        return quad_at(mx, my, view, quads, proj_m, vw, vh)

    reload_launcher()

    # прицел в центре (в NDC) — всегда виден, подтверждает рендер
    hud_verts = np.array([
        -0.020, 0.0, 0.0, 1.0, 1.0, 1.0,
         0.020, 0.0, 0.0, 1.0, 1.0, 1.0,
         0.0, -0.030, 0.0, 1.0, 1.0, 1.0,
         0.0,  0.030, 0.0, 1.0, 1.0, 1.0,
    ], dtype="f4")
    hud_vbo = ctx.buffer(hud_verts.tobytes())
    hud_vao = ctx.vertex_array(prog, [(hud_vbo, "3f 3f", "in_pos", "in_col")])

    # индикатор калибровки: полоса внизу экрана (2 квада = 12 вершин)
    bar_vbo = ctx.buffer(reserve=12 * 6 * 4)
    bar_vao = ctx.vertex_array(prog, [(bar_vbo, "3f 3f", "in_pos", "in_col")])

    # собственный курсор: две линии, чтобы он был виден и в SBS
    cursor_vbo = ctx.buffer(reserve=12 * 6 * 4)
    cursor_vao = ctx.vertex_array(prog, [(cursor_vbo, "3f 3f", "in_pos", "in_col")])

    if args.capture:
        from mss import MSS
        sct = MSS()
        src = sct.monitors[1]  # основной монитор
        tex = ctx.texture((src["width"], src["height"]), 4)
        tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        cur_sprite = make_cursor_sprite(2)

    proj = perspective(46.0, w / h, 0.05, 100.0)

    def eye_view(base, eye):
        """Сдвиг камеры на половину IPD: правый глаз +, левый −."""
        view_eye = np.array(base, dtype="f4", copy=True)
        offset = (ipd_m / 2.0) * (1.0 if eye == 1 else -1.0)
        view_eye[0, 3] -= offset
        return view_eye

    def eye_proj(eye):
        """Off-axis проекция для половины экрана: нулевой параллакс на conv."""
        p = perspective(46.0, (w / 2.0) / h, 0.05, 100.0)
        offset = (ipd_m / 2.0) * (1.0 if eye == 1 else -1.0)
        p[0, 2] = -p[0, 0] * offset / conv
        return p

    def hit_context(mx, my, view, proj):
        """Куда попал курсор: в SBS — в свою половину, со своей проекцией."""
        if not stereo[0]:
            return view, proj, mx, my, w, h
        half_w = w // 2
        eye = 0 if mx < half_w else 1
        return (eye_view(view, eye), eye_proj(eye),
                mx - (0 if eye == 0 else half_w), my, half_w, h)

    def cursor_ray(mx, my, view, proj):
        """Луч из глаз через мышь: (камера, dir_мир, dir_камера, ctx)."""
        hv, hp, hmx, hmy, hw, hh = hit_context(mx, my, view, proj)
        nx = (2.0 * hmx / hw) - 1.0
        ny = 1.0 - (2.0 * hmy / hh)
        try:
            inv = np.linalg.inv(np.array(hp, dtype=float))
        except np.linalg.LinAlgError:
            return None
        near = inv @ np.array([nx, ny, -1.0, 1.0])
        far = inv @ np.array([nx, ny, 1.0, 1.0])
        if abs(near[3]) < 1e-9 or abs(far[3]) < 1e-9:
            return None
        near = near / near[3]
        far = far / far[3]
        direction = far[:3] - near[:3]
        if direction[2] >= -1e-6:
            return None
        rot = np.array(view[:3, :3], dtype=float)
        trans = np.array(view[:3, 3], dtype=float)
        cam = -rot.T @ trans
        return (cam, rot.T @ direction, direction,
                (hv, hp, hmx, hmy, hw, hh))

    def make_cursor_world(mx, my, view, proj):
        """Точка на сфере вокруг центра вращения камеры (радиус 2.1 м)."""
        data = cursor_ray(mx, my, view, proj)
        if data is None:
            return None
        cam, dir_world, _dir_cam, _ctx = data
        a = float(dir_world @ dir_world)
        b = 2.0 * float(cam @ dir_world)
        c = float(cam @ cam) - CURSOR_RADIUS * CURSOR_RADIUS
        disc = b * b - 4.0 * a * c
        if disc < 0.0 or a < 1e-9:
            return None
        root = math.sqrt(disc)
        t = (-b - root) / (2.0 * a)
        if t <= 0.0:
            t = (-b + root) / (2.0 * a)
        if t <= 0.0:
            return None
        return cam + dir_world * t

    def project_world(world, view, proj):
        v = proj @ view @ np.array([world[0], world[1], world[2], 1.0])
        if v[3] <= 1e-6:
            return None
        nx, ny, nz = v[:3] / v[3]
        return float(nx), float(ny), float(nz)

    def move_cursor_world(dmx, dmy, view):
        """Сдвиг точки по сфере: тангенциальный delta + нормировка на радиус."""
        if cursor_world[0] is None:
            return
        rot = np.array(view[:3, :3], dtype=float)
        right = rot.T @ np.array([1.0, 0.0, 0.0])
        up = rot.T @ np.array([0.0, 1.0, 0.0])
        scale = (2.0 * CURSOR_RADIUS * math.tan(math.radians(23.0))) / h
        p = (cursor_world[0] + right * (dmx * scale)
             + up * (-dmy * scale))
        n = float(np.linalg.norm(p))
        if n > 1e-6:
            cursor_world[0] = p * (CURSOR_RADIUS / n)

    def cursor_hit_context(view, proj):
        """Контекст попадания по видимому положению мирового курсора."""
        world = cursor_world[0]
        if world is None:
            return None
        ndc = project_world(world, view, proj)
        if ndc is None:
            return None
        nx, ny, _nz = ndc
        if not (-1.0 <= nx <= 1.0 and -1.0 <= ny <= 1.0):
            return None
        if stereo[0]:
            eye = 0 if nx < 0.0 else 1
            lx = nx * 2.0 + (1.0 if eye == 0 else -1.0)
            hv = eye_view(view, eye)
            hp = eye_proj(eye)
            vw = w // 2
            return (hv, hp, (lx * 0.5 + 0.5) * vw,
                    (1.0 - (ny * 0.5 + 0.5)) * h, vw, h)
        return (view, proj, (nx * 0.5 + 0.5) * w,
                (1.0 - (ny * 0.5 + 0.5)) * h, w, h)

    # ------------------------------------------------------------------
    # Мультиокна: список окон Windows и живые панели в пространстве
    # ------------------------------------------------------------------
    MAX_PANELS = 5
    PICKER_ROWS = 6
    PICKER_W, PICKER_H = 1.00, 0.190
    PICKER_GAP = 0.020
    PICKER_Z = -2.40

    class Panel:
        """Одно захваченное окно на внутренней стороне сферы."""

        __slots__ = ("hwnd", "title", "capture", "tex", "az", "el",
                     "scale", "w", "h", "aspect")

        def __init__(self, info, azimuth=0.0, elevation=0.0):
            self.hwnd = info.hwnd
            self.title = info.title
            self.capture = WindowCapture(info.hwnd)
            self.tex = None
            self.az, self.el = clamp_angles(azimuth, elevation)
            self.scale = 1.0
            self.aspect = max(0.15, info.width / max(1, info.height))
            self.w = self.h = 0.0
            self.apply_scale()

        def apply_scale(self):
            w, h = panel_size(self.aspect)
            self.w, self.h = w * self.scale, h * self.scale

        def set_scale(self, scale):
            self.scale = clamp_scale(scale)
            self.apply_scale()

        def set_aspect(self, aspect):
            self.aspect = max(0.15, min(5.0, aspect))
            self.apply_scale()

        def release(self):
            self.capture.close()
            if self.tex is not None:
                try:
                    self.tex.release()
                except Exception:
                    pass
                self.tex = None

    panels = []
    panel_sel = [0]
    panel_hover = [-1]
    drag_panel = [-1]
    drag_last = [(0.0, 0.0)]
    picker_windows = []
    picker_texs = []
    picker_sel = [0]
    picker_scroll = [0]
    picker_hover = [-1]
    picker_prev = ["launcher"]

    # меню настроек (открывается плиткой «Настройки»)
    settings_texs = []
    settings_sel = [0]
    settings_hover = [-1]
    settings_page = [0]     # 0 — основное меню, 1 — рамка блюра дисплея
    SET_W, SET_H = 0.95, 0.145
    SET_GAP = 0.02
    SET_Z = -2.25

    # встроенный диалог добавления/редактирования плитки (для SBS-стерео:
    # нативное окно Windows в 3D-режиме видно только одним глазом)
    add_kind = [None]       # None | "add" | "edit"
    add_idx = [0]
    add_fields = ["", ""]   # путь, название
    add_focus = [0]
    add_texs = []
    ADD_W, ADD_H = 1.30, 0.146
    ADD_GAP = 0.02
    ADD_Z = -2.15
    add_hint_tex = make_tex(build_hint_tile(
        "Tab — поле · F2 — обзор · Ctrl+V — вставить · Enter — сохранить · Esc — отмена"))

    # встроенный проводник для выбора файла (в SBS нативный диалог не годится)
    browse_dir = [""]
    browse_entries = []
    browse_texs = []
    browse_sel = [0]
    browse_scroll = [0]
    browse_hover = [-1]
    browse_header = [False]
    browse_return = ["add"]   # куда вернуться по Esc: "add" или "launcher"
    browse_menu = [False]
    browse_menu_items = []
    browse_menu_texs = []
    browse_menu_sel = [0]
    browse_menu_hover = [-1]
    BROWSE_MENU_W, BROWSE_MENU_H = 0.95, 0.115
    BROWSE_MENU_GAP = 0.012
    BROWSE_MENU_Z = -2.05
    BROWSE_ROWS = 10
    BROWSE_W, BROWSE_H = 1.12, 0.115
    BROWSE_GAP = 0.012
    BROWSE_Z = -2.2
    BROWSE_EXTS = (".exe", ".lnk", ".bat", ".cmd", ".url", ".appref-ms")
    browse_hint_tex = make_tex(build_hint_tile(
        "F1 — диски/папки · ↑/↓ — выбор · Enter — открыть · Esc — назад"))

    # нативный диалог Windows, захваченный в сцену (эксперимент для SBS)
    native = {"hwnd": 0, "cap": None, "tex": None, "h": 0.7}
    NATIVE_W = 1.25
    NATIVE_Z = -1.95
    native_hint_tex = make_tex(build_hint_tile(
        "Файловый диалог: клик/колесо в сцене · Esc — отмена"))

    # HUD: часы/дата + иконки открытых окон
    hud = {"on": True, "clock": None, "clock_key": "", "apps": [],
           "apps_key": (), "hover": -1}
    hud_off = [0.0, 0.0]       # NDC-смещение HUD от инерции
    hud_prev_rot = [None]
    hud_last = [0.0]
    HUD_ICON = 0.085
    HUD_GAP = 0.012
    HUD_LAG_TAU = 0.18
    HUD_LAG_GAIN = 0.12
    HUD_LAG_MAX = 0.12
    hud_t = [0.0]

    # сферический курсор вокруг центра вращения камеры
    cursor_world = [None]
    cursor_last_mouse = [(-1.0, -1.0)]
    cursor_off = [False]
    CURSOR_RADIUS = 2.1

    def apply_hud_settings():
        nonlocal HUD_LAG_TAU, HUD_LAG_MAX, HUD_LAG_GAIN
        st = load_config()["settings"]
        HUD_LAG_TAU = float(st["hud_lag_tau"])
        HUD_LAG_MAX = float(st["hud_lag_max"])
        HUD_LAG_GAIN = HUD_LAG_MAX

    apply_hud_settings()

    # режим работы с содержимым выбранного окна
    interactive = [-1]
    suppress_release = [None]
    suppress_press = [None]
    mouse_hold = {"left": False, "right": False}
    mouse_last = [None, (0, 0)]     # hwnd, клиентские координаты
    last_forward = [None]
    cur_view = [np.eye(4, dtype="f4")]

    SNAP_KEYS = {
        glfw.KEY_1: "left", glfw.KEY_2: "right", glfw.KEY_3: "top",
        glfw.KEY_4: "bottom", glfw.KEY_5: "center",
        glfw.KEY_KP_1: "left", glfw.KEY_KP_2: "right", glfw.KEY_KP_3: "top",
        glfw.KEY_KP_4: "bottom", glfw.KEY_KP_5: "center",
    }

    def panel_pose(p):
        """Мировая позиция и локальные оси панели на сфере."""
        pos = sphere_position(p.az, p.el)
        right, up, normal = sphere_axes(p.az, p.el)
        return pos, right, up, normal

    def panel_hit_uv(mx, my, view, p, proj_m=None, vw=None, vh=None):
        proj_m = proj if proj_m is None else proj_m
        vw = w if vw is None else vw
        vh = h if vh is None else vh
        ndc_x = (2.0 * mx / vw) - 1.0
        ndc_y = 1.0 - (2.0 * my / vh)
        pos, right, up, normal = panel_pose(p)
        return ray_panel_uv(ndc_x, ndc_y, float(proj_m[0, 0]), float(proj_m[1, 1]),
                            view[:3, :3].T, pos, (right, up, normal), p.w, p.h)

    def uv_to_client(p, u, v):
        """UV панели -> клиентские координаты окна + экранная точка."""
        rect = window_rect(p.hwnd)
        origin = client_origin(p.hwnd)
        if not rect or not origin:
            return None
        left, top, right, bottom = rect
        screen_x = left + u * (right - left)
        screen_y = top + v * (bottom - top)
        return (int(round(screen_x - origin[0])),
                int(round(screen_y - origin[1])), (screen_x, screen_y))

    def forward_move(p, u, v):
        point = uv_to_client(p, u, v)
        if point is None:
            return
        cx, cy, (screen_x, screen_y) = point
        target, tx, ty = point_target(p.hwnd, screen_x, screen_y, cx, cy)
        mouse_last[0] = target
        mouse_last[1] = (tx, ty)
        post_mouse_move(target, tx, ty, mouse_hold["left"], mouse_hold["right"])

    def forward_press(p, u, v, right=False):
        point = uv_to_client(p, u, v)
        if point is None:
            return
        cx, cy, (screen_x, screen_y) = point
        target, tx, ty = point_target(p.hwnd, screen_x, screen_y, cx, cy)
        key = "right" if right else "left"
        mouse_hold[key] = True
        mouse_last[0] = target
        mouse_last[1] = (tx, ty)
        post_mouse_move(target, tx, ty, mouse_hold["left"], mouse_hold["right"])
        post_mouse_button(target, True, tx, ty, right)

    def forward_release(right=False):
        key = "right" if right else "left"
        target = mouse_last[0]
        if target is not None and mouse_hold[key]:
            tx, ty = mouse_last[1]
            post_mouse_button(target, False, tx, ty, right)
        mouse_hold[key] = False
        if not mouse_hold["left"] and not mouse_hold["right"]:
            mouse_last[0] = None

    def _app_hwnd():
        try:
            return int(glfw.get_win32_window(win))
        except Exception:
            return 0

    def _focus_app():
        """Вернуть фокус сцене (после событий и выхода из интерактива)."""
        try:
            set_foreground(_app_hwnd())
        except Exception:
            pass
        try:
            glfw.focus_window(win)
        except Exception:
            pass

    def mouse_local(window):
        """Позиция мыши в координатах окна (WinAPI, без задержки GLFW)."""
        try:
            sx, sy = get_cursor_pos()
            wx, wy = glfw.get_window_pos(window)
            return float(sx - wx), float(sy - wy)
        except Exception:
            return glfw.get_cursor_pos(window)

    def click_context(window):
        """Контекст попадания по позиции мыши."""
        mx, my = mouse_local(window)
        return hit_context(mx, my, cur_view[0], proj)

    def _activate(hwnd):
        for _ in range(2):
            set_foreground(hwnd)
            time.sleep(0.05)
            if int(_u32.GetForegroundWindow() or 0) == int(hwnd):
                return True
        return False

    def real_click(p, u, v, right=False):
        """Настоящий клик SendInput: активируем окно, курсор в точку, клик."""
        point = uv_to_client(p, u, v)
        if point is None:
            return False
        _cx, _cy, (screen_x, screen_y) = point
        old = get_cursor_pos()
        ok = False
        try:
            if not _activate(p.hwnd):
                return False
            _u32.SetCursorPos(int(screen_x), int(screen_y))
            time.sleep(0.04)
            # лёгкий сдвиг, чтобы окно получило WM_MOUSEMOVE перед кликом
            _u32.SetCursorPos(int(screen_x) + 1, int(screen_y))
            time.sleep(0.02)
            _u32.SetCursorPos(int(screen_x), int(screen_y))
            time.sleep(0.03)
            send_mouse_button(True, right)
            time.sleep(0.06)
            send_mouse_button(False, right)
            time.sleep(0.10)
            ok = True
        finally:
            _u32.SetCursorPos(int(old[0]), int(old[1]))
            _focus_app()
        return ok

    def real_wheel(p, delta):
        point = uv_to_client(p, 0.5, 0.5)
        if point is None:
            return False
        _cx, _cy, (screen_x, screen_y) = point
        old = get_cursor_pos()
        try:
            if not _activate(p.hwnd):
                return False
            _u32.SetCursorPos(int(screen_x), int(screen_y))
            time.sleep(0.04)
            send_mouse_wheel(delta)
            time.sleep(0.08)
        finally:
            _u32.SetCursorPos(int(old[0]), int(old[1]))
            _focus_app()
        return True

    def forward_key(sc, down):
        if not (0 <= interactive[0] < len(panels)):
            return
        target = focused_window(panels[interactive[0]].hwnd)
        vk = vk_from_scancode(sc)
        if sendinput_mode[0] and vk:
            ch = key_text_char(vk)
            if ch and not down:
                return
            ok = set_foreground(panels[interactive[0]].hwnd)
            if ok:
                time.sleep(0.02)
                if ch:
                    send_unicode_char(ch)
                else:
                    send_key_scancode(sc, down)
                time.sleep(0.02)
                _focus_app()
            else:
                post_key(target, vk, sc, down)
                if down and ch:
                    post_char(target, ch)
            return
        if vk:
            post_key(target, vk, sc, down)
            if down:
                ch = key_text_char(vk)
                if ch:
                    post_char(target, ch)

    def enter_interactive(idx, scancode=None):
        if not (0 <= idx < len(panels)):
            return
        interactive[0] = idx
        panel_sel[0] = idx
        suppress_release[0] = None if scancode is None else (int(scancode) & 0xFF)
        suppress_press[0] = None if scancode is None else (int(scancode) & 0xFF)
        mouse_hold["left"] = mouse_hold["right"] = False
        mouse_last[0] = None
        last_forward[0] = None
        print(f"Интерактив: {panels[idx].title}")

    def exit_interactive():
        interactive[0] = -1
        suppress_release[0] = None
        suppress_press[0] = None
        mouse_hold["left"] = mouse_hold["right"] = False
        mouse_last[0] = None
        last_forward[0] = None
        try:
            _focus_app()
        except Exception:
            pass

    def add_panel(info):
        for i, p in enumerate(panels):
            if p.hwnd == info.hwnd:
                panel_sel[0] = i
                return True
        if len(panels) >= MAX_PANELS:
            print(f"Мультиокна: больше {MAX_PANELS} панелей нельзя")
            return False

        index = len(panels)
        azimuth, elevation = DEFAULT_ANGLES[min(index, len(DEFAULT_ANGLES) - 1)]
        panels.append(Panel(info, azimuth, elevation))
        panel_sel[0] = index
        print(f"Мультиокна: добавлено «{info.title}» ({len(panels)} панелей)")
        return True

    def remove_panel(idx):
        if not (0 <= idx < len(panels)):
            return
        panels.pop(idx).release()
        if interactive[0] == idx:
            exit_interactive()
        elif interactive[0] > idx:
            interactive[0] -= 1
        panel_hover[0] = -1
        drag_panel[0] = -1
        panel_sel[0] = max(0, min(panel_sel[0], len(panels) - 1))
        if not panels:
            mode[0] = "launcher"

    def move_panel(idx, delta_az, delta_el):
        p = panels[idx]
        p.az, p.el = clamp_angles(p.az + delta_az, p.el + delta_el)

    def snap_panel(idx, name):
        p = panels[idx]
        p.az, p.el = clamp_angles(*SNAP_ANGLES[name])

    def resize_panel(idx, delta):
        p = panels[idx]
        p.set_scale(p.scale + delta)

    def reset_panel(idx):
        p = panels[idx]
        azimuth, elevation = DEFAULT_ANGLES[min(idx, len(DEFAULT_ANGLES) - 1)]
        p.az, p.el = clamp_angles(azimuth, elevation)
        p.set_scale(1.0)

    def begin_drag(idx, window):
        drag_panel[0] = idx
        drag_last[0] = glfw.get_cursor_pos(window)

    def update_drag():
        idx = drag_panel[0]
        if not (0 <= idx < len(panels)):
            drag_panel[0] = -1
            return
        if glfw.get_mouse_button(win, glfw.MOUSE_BUTTON_LEFT) != glfw.PRESS:
            drag_panel[0] = -1
            return
        mx, my = glfw.get_cursor_pos(win)
        lx, ly = drag_last[0]
        if mx == lx and my == ly:
            return
        # перетаскивание ведёт панель по сфере: пиксели -> градусы
        deg_per_px = 46.0 / h
        p = panels[idx]
        p.az, p.el = clamp_angles(p.az + (mx - lx) * deg_per_px,
                                  p.el - (my - ly) * deg_per_px)
        drag_last[0] = (mx, my)

    def refresh_picker():
        for t in picker_texs:
            try:
                t.release()
            except Exception:
                pass
        picker_texs.clear()
        try:
            own = int(glfw.get_win32_window(win))
        except Exception:
            own = 0
        picker_windows[:] = list_windows(exclude_hwnds=(own,))
        for info in picker_windows:
            in_space = any(p.hwnd == info.hwnd for p in panels)
            detail = "уже в пространстве" if in_space else (info.exe or "")
            picker_texs.append(make_tex(build_window_tile(info.title, detail)))
        picker_sel[0] = 0
        picker_scroll[0] = 0
        picker_hover[0] = -1

    def picker_quads():
        rows = max(0, min(PICKER_ROWS, len(picker_windows) - picker_scroll[0]))
        total = rows * PICKER_H + max(0, rows - 1) * PICKER_GAP
        top = total / 2 - PICKER_H / 2
        return [(0.0, top - k * (PICKER_H + PICKER_GAP), PICKER_Z, PICKER_W, PICKER_H)
                for k in range(rows)]

    def picker_clamp():
        n = len(picker_windows)
        if not n:
            return
        picker_sel[0] = max(0, min(n - 1, picker_sel[0]))
        if picker_sel[0] < picker_scroll[0]:
            picker_scroll[0] = picker_sel[0]
        elif picker_sel[0] >= picker_scroll[0] + PICKER_ROWS:
            picker_scroll[0] = picker_sel[0] - PICKER_ROWS + 1
        picker_scroll[0] = max(0, min(picker_scroll[0], max(0, n - PICKER_ROWS)))

    def cycle_value(value, choices):
        try:
            current = min(range(len(choices)),
                          key=lambda i: abs(float(choices[i]) - float(value)))
        except (TypeError, ValueError):
            current = 0
        return choices[(current + 1) % len(choices)]

    def color_name(value):
        for name, code in FRAME_COLORS:
            if code == value:
                return name
        return value

    def settings_rows():
        cfg = load_config()
        st = cfg["settings"]
        if settings_page[0] == 1:
            return [
                ("Мягкий край дисплея", "Вкл" if st["soft_edges"] else "Выкл"),
                ("Вариант размытия", BLUR_MODE_LABELS.get(st["blur_mode"], "—")),
                ("Цвет рамки", color_name(st["frame_color"])),
                ("Толщина полосы", f"{st['edge_width'] * 100:.2f}%"),
                ("Сила блюра", f"{st['blur_radius'] * 100:.2f}%"),
                ("Скругление углов", f"{st['corner_radius']:.2f}"),
                ("← Назад", ""),
            ]
        if settings_page[0] == 2:
            return [
                ("Скорость инерции", f"{st['hud_lag_tau']:.2f} с"),
                ("Дальность отставания", f"{st['hud_lag_max'] * 100:.0f}%"),
                ("← Назад", ""),
            ]
        return [
            ("Ярлыки из меню «Пуск»", "Вкл" if st["scan_start_menu"] else "Выкл"),
            ("Максимум плиток", str(st["max_tiles"])),
            ("Скрытые ярлыки", f"{len(cfg['hidden'])} · сбросить"),
            ("Рамка блюра дисплея", "→"),
            ("Инерция HUD", "→"),
            ("← Назад к плиткам", ""),
        ]

    def refresh_settings():
        for t in settings_texs:
            try:
                t.release()
            except Exception:
                pass
        settings_texs.clear()
        for label, value in settings_rows():
            settings_texs.append(make_tex(build_setting_row(label, value)))
        settings_sel[0] = max(0, min(settings_sel[0], len(settings_texs) - 1))
        settings_hover[0] = -1

    def settings_quads():
        n = len(settings_texs)
        total = n * SET_H + max(0, n - 1) * SET_GAP
        top = total / 2 - SET_H / 2
        return [(0.0, top - k * (SET_H + SET_GAP), SET_Z, SET_W, SET_H)
                for k in range(n)]

    def open_settings():
        exit_interactive()
        settings_page[0] = 0
        refresh_settings()
        settings_sel[0] = 0
        settings_hover[0] = -1
        mode[0] = "settings"

    def adjust_numeric(idx, direction):
        cfg = load_config()
        st = cfg["settings"]
        if settings_page[0] == 2:
            if idx == 0:
                value = float(st["hud_lag_tau"]) + direction * 0.10
                st["hud_lag_tau"] = round(min(2.00, max(0.04, value)), 3)
            elif idx == 1:
                value = float(st["hud_lag_max"]) + direction * 0.05
                st["hud_lag_max"] = round(min(1.00, max(0.02, value)), 3)
            else:
                return False
            save_config(cfg)
            apply_hud_settings()
            refresh_settings()
            return True
        if idx == 3:
            value = float(st["edge_width"]) + direction * EDGE_WIDTH_STEP
            st["edge_width"] = round(
                min(EDGE_WIDTH_MAX, max(EDGE_WIDTH_MIN, value)), 6)
        elif idx == 4:
            value = float(st["blur_radius"]) + direction * BLUR_RADIUS_STEP
            st["blur_radius"] = round(
                min(BLUR_RADIUS_MAX, max(BLUR_RADIUS_MIN, value)), 6)
        elif idx == 5:
            value = float(st["corner_radius"]) + direction * CORNER_RADIUS_STEP
            st["corner_radius"] = round(
                min(CORNER_RADIUS_MAX, max(CORNER_RADIUS_MIN, value)), 6)
        else:
            return False
        save_config(cfg)
        apply_display_settings()
        refresh_settings()
        return True

    def activate_setting(idx):
        cfg = load_config()
        st = cfg["settings"]

        if settings_page[0] == 2:
            if idx in (0, 1):
                adjust_numeric(idx, +1)
            elif idx == 2:
                settings_page[0] = 0
                settings_sel[0] = 4
                refresh_settings()
            return

        if settings_page[0] == 1:
            if idx == 0:
                st["soft_edges"] = not st["soft_edges"]
            elif idx == 1:
                try:
                    current = BLUR_MODES.index(st["blur_mode"])
                except ValueError:
                    current = 0
                st["blur_mode"] = BLUR_MODES[(current + 1) % len(BLUR_MODES)]
            elif idx == 2:
                codes = [code for _name, code in FRAME_COLORS]
                try:
                    current = codes.index(st["frame_color"])
                except ValueError:
                    current = 0
                st["frame_color"] = codes[(current + 1) % len(codes)]
            elif idx in (3, 4, 5):
                adjust_numeric(idx, +1)
                return
            elif idx == 6:
                settings_page[0] = 0
                settings_sel[0] = 3
                refresh_settings()
                return
            else:
                return
            save_config(cfg)
            apply_display_settings()
            refresh_settings()
            return

        if idx == 0:
            st["scan_start_menu"] = not st["scan_start_menu"]
        elif idx == 1:
            st["max_tiles"] = int(cycle_value(int(st["max_tiles"]), MAX_TILE_CHOICES))
        elif idx == 2:
            cfg["hidden"] = []
        elif idx == 3:
            settings_page[0] = 1
            settings_sel[0] = 0
            refresh_settings()
            return
        elif idx == 4:
            settings_page[0] = 2
            settings_sel[0] = 0
            refresh_settings()
            return
        elif idx == 5:
            mode[0] = "launcher"
            sel[0] = len(apps) + 1
            return
        else:
            return
        save_config(cfg)
        refresh_settings()
        reload_launcher()

    def _short(text, limit=56):
        return text if len(text) <= limit else "…" + text[-(limit - 1):]

    def refresh_add():
        for t in add_texs:
            try:
                t.release()
            except Exception:
                pass
        add_texs.clear()
        caret = "|"
        path = add_fields[0] + (caret if add_focus[0] == 0 else "")
        name = add_fields[1] + (caret if add_focus[0] == 1 else "")
        add_texs.append(make_tex(build_setting_row("Путь", _short(path))))
        add_texs.append(make_tex(build_setting_row("Название", _short(name))))

    def add_quads():
        n = len(add_texs)
        total = n * ADD_H + max(0, n - 1) * ADD_GAP
        top = total / 2 - ADD_H / 2
        return [(0.0, top - k * (ADD_H + ADD_GAP), ADD_Z, ADD_W, ADD_H)
                for k in range(n)]

    def open_add_scene(kind, idx=0):
        add_kind[0] = kind
        add_idx[0] = idx
        add_focus[0] = 0
        if kind == "edit" and 0 <= idx < len(apps):
            add_fields[0] = apps[idx].target
            add_fields[1] = apps[idx].name
        else:
            add_fields[0] = ""
            add_fields[1] = ""
        refresh_add()
        mode[0] = "add"

    def save_add_scene():
        path = add_fields[0].strip()
        if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
            path = path[1:-1].strip()
        if not path:
            return
        name = add_fields[1].strip()
        if not name:
            base = os.path.basename(path.rstrip("\\/")) or path
            name = os.path.splitext(base)[0] or base
        cfg = load_config()
        entry = {"name": name, "target": path}
        if add_kind[0] == "edit" and 0 <= add_idx[0] < len(cfg["apps"]):
            cfg["apps"][add_idx[0]] = entry
        else:
            cfg["apps"].append(entry)
        save_config(cfg)
        add_kind[0] = None
        reload_launcher()
        mode[0] = "launcher"
        sel[0] = max(0, len(apps) - 1)

    def render_add(view, proj):
        for k, ((cx, cy, cz, sx, sy), tex) in enumerate(
                zip(add_quads(), add_texs)):
            if k == add_focus[0]:
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.005,
                                                sx * 1.02, sy * 1.10)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            m = proj @ view @ model_matrix(cx, cy, cz, sx, sy)
            tile_prog["mvp"].write(m.T.astype("f4").tobytes())
            tex.use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    # --- встроенный проводник (для SBS) ---
    def _start_browse_dir():
        pd = os.environ.get("ProgramData")
        if pd:
            p = os.path.join(pd, "Microsoft", "Windows", "Start Menu", "Programs")
            if os.path.isdir(p):
                return p
        home = os.path.expanduser("~")
        for p in (os.path.join(home, "Desktop"), home, "C:\\"):
            if os.path.isdir(p):
                return p
        return "C:\\"

    def refresh_browse_texs():
        for t in browse_texs:
            try:
                t.release()
            except Exception:
                pass
        browse_texs.clear()
        browse_texs.append(make_tex(
            build_setting_row("Диски и папки", _short(browse_dir[0], 26))))
        start = browse_scroll[0]
        for name, path, is_dir in browse_entries[start:start + BROWSE_ROWS]:
            if path == "":
                detail = "ввод"
            else:
                detail = "папка" if is_dir else "файл"
            browse_texs.append(make_tex(build_setting_row(
                _short(name, 34), detail)))

    def browse_clamp():
        n = len(browse_entries)
        if not n:
            browse_sel[0] = 0
            browse_scroll[0] = 0
        else:
            browse_sel[0] = max(0, min(n - 1, browse_sel[0]))
            if browse_sel[0] < browse_scroll[0]:
                browse_scroll[0] = browse_sel[0]
            if browse_sel[0] >= browse_scroll[0] + BROWSE_ROWS:
                browse_scroll[0] = browse_sel[0] - BROWSE_ROWS + 1
            browse_scroll[0] = max(0, min(max(0, n - BROWSE_ROWS),
                                          browse_scroll[0]))
        refresh_browse_texs()

    def browse_menu_entries():
        home = os.path.expanduser("~")
        pd = os.environ.get("ProgramData", "")
        items = [("Ввести путь вручную", "", False)]
        quick = [
            ("Меню «Пуск»", os.path.join(pd, "Microsoft", "Windows",
                                         "Start Menu", "Programs")),
            ("Загрузки", os.path.join(home, "Downloads")),
            ("Документы", os.path.join(home, "Documents")),
            ("Рабочий стол", os.path.join(home, "Desktop")),
        ]
        for label, path in quick:
            if path and os.path.isdir(path):
                items.append((label, path, True))
        drive_kinds = {2: "Флешка", 3: "Диск", 4: "Сеть", 6: "RAM"}
        try:
            roots = os.listdrives()
        except Exception:
            roots = []
        for root in roots:
            try:
                kind = int(_k32.GetDriveTypeW(root))
            except Exception:
                kind = 0
            if kind in drive_kinds and os.path.isdir(root):
                items.append((f"{drive_kinds[kind]} {root[0]}:", root, True))
        return items

    def refresh_browse_menu():
        for t in browse_menu_texs:
            try:
                t.release()
            except Exception:
                pass
        browse_menu_texs.clear()
        browse_menu_items[:] = browse_menu_entries()
        for name, path, is_dir in browse_menu_items:
            if path == "":
                detail = "ввод"
            else:
                detail = "папка" if is_dir else "файл"
            browse_menu_texs.append(make_tex(build_setting_row(
                _short(name, 34), detail)))
        browse_menu_sel[0] = max(0, min(browse_menu_sel[0],
                                        len(browse_menu_texs) - 1))
        browse_menu_hover[0] = -1

    def open_browse_menu():
        refresh_browse_menu()
        browse_menu_sel[0] = 0
        browse_menu[0] = True

    def close_browse_menu():
        browse_menu[0] = False
        browse_menu_hover[0] = -1

    def browse_menu_quads():
        n = len(browse_menu_texs)
        top = 0.45
        return [(0.0, top - k * (BROWSE_MENU_H + BROWSE_MENU_GAP),
                 BROWSE_MENU_Z, BROWSE_MENU_W, BROWSE_MENU_H)
                for k in range(n)]

    def render_browse_menu(view, proj):
        for k, ((cx, cy, cz, sx, sy), tex) in enumerate(
                zip(browse_menu_quads(), browse_menu_texs)):
            if k == browse_menu_sel[0] or k == browse_menu_hover[0]:
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.005,
                                                sx * 1.02, sy * 1.10)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            m = proj @ view @ model_matrix(cx, cy, cz, sx, sy)
            tile_prog["mvp"].write(m.T.astype("f4").tobytes())
            tex.use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    def browse_menu_activate():
        if not browse_menu_items:
            return
        idx = max(0, min(len(browse_menu_items) - 1, browse_menu_sel[0]))
        _name, path, _is_dir = browse_menu_items[idx]
        close_browse_menu()
        if path == "":
            add_fields[0] = ""
            add_fields[1] = ""
            refresh_add()
            mode[0] = "add"
            return
        browse_dir[0] = path
        refresh_browse()

    def refresh_browse():
        entries = []
        d = browse_dir[0]
        parent = os.path.dirname(d.rstrip("\\/"))
        if parent and os.path.normcase(parent) != os.path.normcase(d):
            entries.append(("..", parent, True))
        try:
            items = list(os.scandir(d))
        except OSError:
            items = []
        dirs, files = [], []
        for it in items:
            try:
                if it.is_dir():
                    dirs.append(it.name)
                elif os.path.splitext(it.name)[1].lower() in BROWSE_EXTS:
                    files.append(it.name)
            except OSError:
                pass
        dirs.sort(key=str.lower)
        files.sort(key=str.lower)
        for name in dirs:
            entries.append((name, os.path.join(d, name), True))
        for name in files:
            entries.append((name, os.path.join(d, name), False))
        browse_entries[:] = entries
        browse_sel[0] = 0
        browse_scroll[0] = 0
        browse_hover[0] = -1
        browse_clamp()

    def open_browse(return_mode="add"):
        browse_return[0] = return_mode
        browse_dir[0] = _start_browse_dir()
        refresh_browse()
        mode[0] = "browse"
        open_browse_menu()

    def browse_activate():
        if not browse_entries:
            return
        idx = max(0, min(len(browse_entries) - 1, browse_sel[0]))
        _name, path, is_dir = browse_entries[idx]
        if path == "":
            add_fields[0] = ""
            add_fields[1] = ""
            refresh_add()
            mode[0] = "add"
            return
        if is_dir:
            browse_dir[0] = path
            refresh_browse()
            return
        add_fields[0] = path
        if not add_fields[1].strip():
            add_fields[1] = os.path.splitext(os.path.basename(path))[0]
        refresh_add()
        mode[0] = "add"

    def browse_quads():
        n = len(browse_texs)
        total = n * BROWSE_H + max(0, n - 1) * BROWSE_GAP
        top = total / 2 - BROWSE_H / 2
        return [(0.0, top - k * (BROWSE_H + BROWSE_GAP), BROWSE_Z,
                 BROWSE_W, BROWSE_H) for k in range(n)]

    def render_browse(view, proj):
        for k, ((cx, cy, cz, sx, sy), tex) in enumerate(
                zip(browse_quads(), browse_texs)):
            item = k - 1 + browse_scroll[0]
            if k > 0 and (item == browse_sel[0] or item == browse_hover[0]):
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.005,
                                                sx * 1.02, sy * 1.12)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            m = proj @ view @ model_matrix(cx, cy, cz, sx, sy)
            tile_prog["mvp"].write(m.T.astype("f4").tobytes())
            tex.use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    # --- нативный файловый диалог, захваченный в сцену ---
    def native_reset():
        if native["tex"] is not None:
            try:
                native["tex"].release()
            except Exception:
                pass
        if native["cap"] is not None:
            try:
                native["cap"].close()
            except Exception:
                pass
        native.update({"hwnd": 0, "cap": None, "tex": None, "h": 0.7})

    def start_native_pick():
        if dialog[0] is not None:
            return
        native_reset()
        dialog[0] = DialogWorker("pick", screen_pos=(0, 0),
                                 screen_size=(w, h))
        dialog[0].start()
        mode[0] = "native"

    def update_native_capture():
        hwnd = native["hwnd"]
        if hwnd and not is_valid_window(hwnd):
            native_reset()
            return
        if not hwnd:
            found = find_native_dialog_hwnd()
            if not found:
                return
            native["hwnd"] = found
            move_dialog_offscreen(found)
            native["cap"] = WindowCapture(found, max_size=(1100, 700),
                                          slow_interval=0.12)
            try:
                set_foreground(found)
            except Exception:
                pass
        cap = native["cap"]
        if cap is None:
            return
        frame = cap.grab()
        if frame is None:
            return
        fh, fw = frame.shape[:2]
        if native["tex"] is None or native["tex"].size != (fw, fh):
            if native["tex"] is not None:
                native["tex"].release()
            native["tex"] = ctx.texture((fw, fh), 4)
            native["tex"].filter = (moderngl.LINEAR, moderngl.LINEAR)
            native["h"] = NATIVE_W * fh / fw
        native["tex"].write(frame.tobytes())

    def render_native(view, proj):
        if native["tex"] is None:      # диалог ещё открывается
            render_hint(native_hint_tex, view, proj)
            return
        m = proj @ view @ model_matrix(0.0, 0.0, NATIVE_Z,
                                       NATIVE_W, native["h"])
        panel_prog["mvp"].write(m.T.astype("f4").tobytes())
        native["tex"].use(0)
        panel_vao.render(mode=moderngl.TRIANGLES)

    def native_quad_uv(mx, my, view, proj_m, vw, vh):
        ndc_x = (2.0 * mx / vw) - 1.0
        ndc_y = 1.0 - (2.0 * my / vh)
        return ray_panel_uv(ndc_x, ndc_y, float(proj_m[0, 0]),
                            float(proj_m[1, 1]), view[:3, :3].T,
                            (0.0, 0.0, NATIVE_Z),
                            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
                            NATIVE_W, native["h"])

    def native_client_point(uv):
        rect = window_rect(native["hwnd"])
        if not rect:
            return None
        left, top, right, bottom = rect
        # UV считается по всему окну (захват включает рамку/заголовок),
        # а клик шлём в клиентские координаты диалога
        ix = uv[0] * (right - left)
        iy = uv[1] * (bottom - top)
        p = POINT(0, 0)
        _u32.ClientToScreen(native["hwnd"], ctypes.byref(p))
        return int(ix - (p.x - left)), int(iy - (p.y - top))

    def toggle_picker():
        if mode[0] == "picker":
            mode[0] = picker_prev[0]
            return
        picker_prev[0] = mode[0]
        refresh_picker()
        mode[0] = "picker"

    t_panel_cap = [0.0]
    panel_cap_i = [0]

    def update_panel_captures(now):
        if not panels:
            return
        if now - t_panel_cap[0] < 1.0 / 30.0:
            return
        t_panel_cap[0] = now
        p = panels[panel_cap_i[0] % len(panels)]
        panel_cap_i[0] += 1
        if not is_valid_window(p.hwnd):
            remove_panel(panels.index(p))
            return
        frame = p.capture.grab()
        if frame is None:
            return
        fh, fw = frame.shape[:2]
        if p.tex is None or p.tex.size != (fw, fh):
            if p.tex is not None:
                p.tex.release()
            p.tex = ctx.texture((fw, fh), 4)
            p.tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        p.tex.write(np.ascontiguousarray(frame).tobytes())
        aspect = fw / fh
        if abs(aspect - p.aspect) > 0.01:
            p.set_aspect(aspect)

    def panel_matrix(p, scale=1.0):
        pos, right, up, normal = panel_pose(p)
        sx, sy = p.w * scale, p.h * scale
        m = np.eye(4, dtype="f4")
        m[:3, 0] = np.array(right) * sx
        m[:3, 1] = np.array(up) * sy
        m[:3, 2] = np.array(normal)
        m[:3, 3] = pos
        return m

    def panel_corners(p, scale=1.0):
        pos, right, up, _normal = panel_pose(p)
        half_w, half_h = p.w * scale / 2, p.h * scale / 2

        def corner(sign_r, sign_u):
            return tuple(pos[i] + right[i] * half_w * sign_r
                         + up[i] * half_h * sign_u for i in range(3))

        return [corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1)]

    def poly_hit(poly, mx, my):
        for k in range(len(poly)):
            ax, ay = poly[k]
            bx, by = poly[(k + 1) % len(poly)]
            if (bx - ax) * (my - ay) - (by - ay) * (mx - ax) > 0.0:
                return False
        return True

    def world_poly(view, corners, proj_m=None, vw=None, vh=None):
        proj_m = proj if proj_m is None else proj_m
        vw = w if vw is None else vw
        vh = h if vh is None else vh
        pts = []
        for pt in corners:
            v = proj_m @ view @ np.array([pt[0], pt[1], pt[2], 1.0], dtype="f4")
            if v[3] <= 1e-6:
                return None
            ndc = v[:3] / v[3]
            pts.append(((ndc[0] * 0.5 + 0.5) * vw,
                        (1.0 - (ndc[1] * 0.5 + 0.5)) * vh))
        return pts

    def panel_at(mx, my, view, proj_m=None, vw=None, vh=None):
        for i in range(len(panels) - 1, -1, -1):
            poly = world_poly(view, panel_corners(panels[i]), proj_m, vw, vh)
            if poly and poly_hit(poly, mx, my):
                return i
        return -1

    def render_panels(view, proj):
        order = [i for i in range(len(panels)) if i != panel_sel[0]]
        if 0 <= panel_sel[0] < len(panels):
            order.append(panel_sel[0])   # выбранная — поверх остальных
        for i in order:
            p = panels[i]
            if p.tex is None:
                continue
            if i == interactive[0]:
                mh = proj @ view @ panel_matrix(p, 1.05)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                act_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            elif i == panel_sel[0] or i == panel_hover[0]:
                mh = proj @ view @ panel_matrix(p, 1.035)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            m = proj @ view @ panel_matrix(p)
            panel_prog["mvp"].write(m.T.astype("f4").tobytes())
            p.tex.use(0)
            panel_vao.render(mode=moderngl.TRIANGLES)

    def render_picker(view, proj):
        for k, (cx, cy, cz, sx, sy) in enumerate(picker_quads()):
            idx = picker_scroll[0] + k
            if idx == picker_sel[0] or idx == picker_hover[0]:
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.01, sx * 1.02, sy * 1.08)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            mm = proj @ view @ model_matrix(cx, cy, cz, sx, sy)
            tile_prog["mvp"].write(mm.T.astype("f4").tobytes())
            picker_texs[idx].use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    def render_settings(view, proj):
        for k, (cx, cy, cz, sx, sy) in enumerate(settings_quads()):
            if k == settings_sel[0] or k == settings_hover[0]:
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.01, sx * 1.02, sy * 1.12)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            mm = proj @ view @ model_matrix(cx, cy, cz, sx, sy)
            tile_prog["mvp"].write(mm.T.astype("f4").tobytes())
            settings_texs[k].use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    hint_w = 1.55
    hint_h = hint_w * 64.0 / 1200.0
    windows_hint_tex = make_tex(build_hint_tile(
        "Shift+стрелки — по сфере · -/+ 20% · 1-5 бока/верх/низ · 0 сброс · Enter — интерактив · W список"))
    picker_hint_tex = make_tex(build_hint_tile(
        "↑/↓ — выбор · Enter — добавить в пространство · W — назад"))
    interactive_hint_tex = make_tex(build_hint_tile(
        "ИНТЕРАКТИВ · клики, колесо и клавиши идут в окно · Esc — выйти"))
    settings_hint_tex = make_tex(build_hint_tile(
        "↑/↓ — выбор · ←/→ — значение · Enter — изменить · Esc — назад"))

    def render_hint(tex, view, proj):
        m = proj @ view @ model_matrix(0.0, -0.78, -2.0, hint_w, hint_h)
        tile_prog["mvp"].write(m.T.astype("f4").tobytes())
        tex.use(0)
        tile_vao.render(mode=moderngl.TRIANGLES)

    yaw_offset = [0.0]
    R0 = [np.eye(3)]
    P0 = [np.eye(3)]
    was_ready = [False]
    show_grid = [True]
    recenter_pending = [True]
    mode = [args.start]

    if args.windows:
        try:
            own = int(glfw.get_win32_window(win))
        except Exception:
            own = 0
        for info in list_windows(exclude_hwnds=(own,))[:args.windows]:
            add_panel(info)
        if panels:
            mode[0] = "windows"

    if args.start == "picker":
        picker_prev[0] = "launcher"
        refresh_picker()
        mode[0] = "picker"

    def launch_app(app):
        try:
            os.startfile(app.target)
            print(f"Запуск: {app.name} -> {app.target}")
        except Exception:
            try:
                subprocess.Popen(app.target, shell=True)
                print(f"Запуск (shell): {app.name}")
            except Exception as e:
                print(f"Не удалось запустить {app.target}: {e}")

    def start_add():
        if dialog[0] is not None:
            return
        add_kind[0] = "add"
        add_idx[0] = 0
        add_fields[0] = ""
        add_fields[1] = ""
        add_focus[0] = 0
        refresh_add()
        open_browse("launcher")

    def start_edit(idx):
        if dialog[0] is not None or not (0 <= idx < len(apps)):
            return
        open_add_scene("edit", idx)

    def key_cb(window, key, sc, action, mods):
        # в интерактиве клавиши уходят в целевое окно, Esc — выход
        if interactive[0] >= 0 and mode[0] == "windows":
            if key == glfw.KEY_ESCAPE and action == glfw.PRESS:
                exit_interactive()
                return
            if action == glfw.RELEASE:
                if suppress_press[0] is not None and (sc & 0xFF) == suppress_press[0]:
                    suppress_press[0] = None
                    suppress_release[0] = None
                    return
                if suppress_release[0] is not None and (sc & 0xFF) == suppress_release[0]:
                    suppress_release[0] = None
                    return
                forward_key(sc, False)
            elif action in (glfw.PRESS, glfw.REPEAT):
                if suppress_press[0] is not None and (sc & 0xFF) == suppress_press[0]:
                    return
                forward_key(sc, True)
            return
        if action != glfw.PRESS:
            return

        if mode[0] == "settings":
            if key in (glfw.KEY_ESCAPE, glfw.KEY_TAB, glfw.KEY_BACKSPACE):
                if settings_page[0] == 2:
                    settings_page[0] = 0
                    settings_sel[0] = 4
                    refresh_settings()
                elif settings_page[0] == 1:
                    settings_page[0] = 0
                    settings_sel[0] = 3
                    refresh_settings()
                else:
                    mode[0] = "launcher"
                    sel[0] = len(apps) + 1      # подсветить плитку «Настройки»
                return
            if key == glfw.KEY_F5:
                refresh_settings()
                return
            if key == glfw.KEY_UP:
                settings_sel[0] = max(0, settings_sel[0] - 1)
                return
            if key == glfw.KEY_DOWN:
                settings_sel[0] = min(len(settings_texs) - 1, settings_sel[0] + 1)
                return
            if key in (glfw.KEY_LEFT, glfw.KEY_RIGHT):
                if settings_page[0] == 2 and settings_sel[0] in (0, 1):
                    adjust_numeric(settings_sel[0],
                                   -1 if key == glfw.KEY_LEFT else 1)
                elif settings_page[0] == 1 and settings_sel[0] in (3, 4, 5):
                    adjust_numeric(settings_sel[0],
                                   -1 if key == glfw.KEY_LEFT else 1)
                return
            if key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER, glfw.KEY_SPACE):
                activate_setting(settings_sel[0])
                return
            return

        if mode[0] == "add":
            if key == glfw.KEY_ESCAPE and action == glfw.PRESS:
                add_kind[0] = None
                mode[0] = "launcher"
                return
            if action != glfw.PRESS:
                return
            if key == glfw.KEY_TAB:
                add_focus[0] = 1 - add_focus[0]
                refresh_add()
            elif key == glfw.KEY_F2:
                open_browse()
            elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                save_add_scene()
            elif key == glfw.KEY_BACKSPACE:
                field = add_fields[add_focus[0]]
                add_fields[add_focus[0]] = field[:-1]
                refresh_add()
            elif key == glfw.KEY_V and (mods & glfw.MOD_CONTROL):
                text = glfw.get_clipboard_string(win)
                if text:
                    add_fields[add_focus[0]] += text.replace("\r", "").replace("\n", "")
                    refresh_add()
            return

        if mode[0] == "browse":
            if action != glfw.PRESS:
                return
            if browse_menu[0]:
                if key == glfw.KEY_ESCAPE:
                    close_browse_menu()
                elif key == glfw.KEY_UP:
                    browse_menu_sel[0] = max(0, browse_menu_sel[0] - 1)
                elif key == glfw.KEY_DOWN:
                    browse_menu_sel[0] = min(len(browse_menu_texs) - 1,
                                             browse_menu_sel[0] + 1)
                elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                    browse_menu_activate()
                return
            if key == glfw.KEY_ESCAPE:
                if browse_return[0] == "launcher":
                    add_kind[0] = None
                    mode[0] = "launcher"
                else:
                    mode[0] = "add"
                return
            if key in (glfw.KEY_F1, glfw.KEY_TAB):
                open_browse_menu()
                return
            if key == glfw.KEY_UP:
                browse_sel[0] -= 1
                browse_clamp()
            elif key == glfw.KEY_F5:
                refresh_browse()
            elif key == glfw.KEY_DOWN:
                browse_sel[0] += 1
                browse_clamp()
            elif key == glfw.KEY_PAGEUP:
                browse_sel[0] -= BROWSE_ROWS
                browse_clamp()
            elif key == glfw.KEY_PAGEDOWN:
                browse_sel[0] += BROWSE_ROWS
                browse_clamp()
            elif key == glfw.KEY_HOME:
                browse_sel[0] = 0
                browse_clamp()
            elif key == glfw.KEY_END:
                browse_sel[0] = len(browse_entries) - 1
                browse_clamp()
            elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                browse_activate()
            elif key in (glfw.KEY_BACKSPACE, glfw.KEY_LEFT):
                d = browse_dir[0]
                parent = os.path.dirname(d.rstrip("\\/"))
                if parent and os.path.normcase(parent) != os.path.normcase(d):
                    browse_dir[0] = parent
                    refresh_browse()
            return

        if mode[0] == "native":
            if native["hwnd"]:
                target = focused_window(native["hwnd"]) or native["hwnd"]
                if action == glfw.PRESS:
                    _u32.PostMessageW(target, 0x0100, key, 1)
                elif action == glfw.RELEASE:
                    _u32.PostMessageW(target, 0x0101, key, 0xC0000001)
            return

        if key == glfw.KEY_H and action == glfw.PRESS:
            hud["on"] = not hud["on"]
            return
        if key == glfw.KEY_F9 and action == glfw.PRESS:
            sendinput_mode[0] = not sendinput_mode[0]
            print("Интерактив:", "SendInput" if sendinput_mode[0] else "PostMessage")
            return

        if key == glfw.KEY_F5:
            if mode[0] == "picker":
                refresh_picker()
            else:
                reload_launcher()
            return
        if key == glfw.KEY_INSERT and mode[0] == "launcher":
            start_add()
            return
        if key == glfw.KEY_W:
            toggle_picker()
            return
        if key == glfw.KEY_TAB:
            if mode[0] in ("windows", "picker"):
                mode[0] = "launcher"
            else:
                mode[0] = "screen" if mode[0] == "launcher" else "launcher"
            menu_state[0] = 0
            menu_for[0] = -1
            return
        if key == glfw.KEY_ESCAPE:
            if mode[0] == "picker":
                mode[0] = picker_prev[0]
                return
            if mode[0] == "windows":
                mode[0] = "launcher"
                return
            glfw.set_window_should_close(window, True)
            return
        if key == glfw.KEY_Q:
            glfw.set_window_should_close(window, True)
            return
        if key == glfw.KEY_R:
            recenter_pending[0] = True
            return
        if key == glfw.KEY_G:
            show_grid[0] = not show_grid[0]
            return

        if mode[0] == "picker":
            n = len(picker_windows)
            if n:
                if key == glfw.KEY_UP:
                    picker_sel[0] = max(0, picker_sel[0] - 1)
                    picker_clamp()
                elif key == glfw.KEY_DOWN:
                    picker_sel[0] = min(n - 1, picker_sel[0] + 1)
                    picker_clamp()
                elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                    if add_panel(picker_windows[picker_sel[0]]):
                        mode[0] = "windows"
            return

        if mode[0] == "windows":
            n = len(panels)
            if n:
                cur = panel_sel[0]
                shift = bool(mods & glfw.MOD_SHIFT)
                if shift and key in (glfw.KEY_LEFT, glfw.KEY_RIGHT,
                                     glfw.KEY_UP, glfw.KEY_DOWN):
                    step = PANEL_STEP_DEG
                    if key == glfw.KEY_LEFT:
                        move_panel(cur, -step, 0.0)
                    elif key == glfw.KEY_RIGHT:
                        move_panel(cur, step, 0.0)
                    elif key == glfw.KEY_UP:
                        move_panel(cur, 0.0, step)
                    else:
                        move_panel(cur, 0.0, -step)
                elif key == glfw.KEY_LEFT:
                    panel_sel[0] = (cur - 1) % n
                elif key == glfw.KEY_RIGHT:
                    panel_sel[0] = (cur + 1) % n
                elif key in (glfw.KEY_DELETE, glfw.KEY_BACKSPACE):
                    remove_panel(cur)
                elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                    if mods & glfw.MOD_CONTROL:
                        set_foreground(panels[cur].hwnd)
                    else:
                        enter_interactive(cur, sc)
                elif key in (glfw.KEY_EQUAL, glfw.KEY_KP_ADD):
                    resize_panel(cur, 0.2)
                elif key in (glfw.KEY_MINUS, glfw.KEY_KP_SUBTRACT):
                    resize_panel(cur, -0.2)
                elif key in (glfw.KEY_0, glfw.KEY_KP_0):
                    reset_panel(cur)
                elif key in SNAP_KEYS:
                    snap_panel(cur, SNAP_KEYS[key])
            return

        if mode[0] == "launcher":
            total = len(apps) + 2
            if key == glfw.KEY_LEFT:
                sel[0] = max(0, sel[0] - 1)
            elif key == glfw.KEY_RIGHT:
                sel[0] = min(total - 1, sel[0] + 1)
            elif key == glfw.KEY_UP:
                sel[0] = max(0, sel[0] - cols)
            elif key == glfw.KEY_DOWN:
                sel[0] = min(total - 1, sel[0] + cols)
            elif key == glfw.KEY_DELETE and (mods & glfw.MOD_SHIFT):
                if 0 <= sel[0] < len(apps):
                    target = apps[sel[0]].target
                    remove_app(target)
                    reload_launcher()
            elif key in (glfw.KEY_ENTER, glfw.KEY_KP_ENTER):
                if 0 <= sel[0] < len(apps):
                    launch_app(apps[sel[0]])
                    mode[0] = "screen"
                elif sel[0] == len(apps):
                    start_add()
                else:
                    open_settings()
            return

        # режим экрана: стрелки двигают экран по высоте
        if key == glfw.KEY_UP:
            screen_y[0] += 0.05
            qvbo.write(screen_verts(screen_y[0]).tobytes())
        elif key == glfw.KEY_DOWN:
            screen_y[0] -= 0.05
            qvbo.write(screen_verts(screen_y[0]).tobytes())

    glfw.set_key_callback(win, key_cb)

    def char_cb(window, codepoint):
        if mode[0] == "native":
            if native["hwnd"]:
                target = focused_window(native["hwnd"]) or native["hwnd"]
                _u32.PostMessageW(target, 0x0102, codepoint, 1)
            return
        if mode[0] != "add" or codepoint < 32:
            return
        if (glfw.get_key(win, glfw.KEY_LEFT_CONTROL) == glfw.PRESS
                or glfw.get_key(win, glfw.KEY_RIGHT_CONTROL) == glfw.PRESS):
            return
        add_fields[add_focus[0]] += chr(codepoint)
        refresh_add()

    glfw.set_char_callback(win, char_cb)

    def mouse_cb(window, button, action, mods):
        if action == glfw.PRESS and hud["on"]:
            hview, hproj, hmx, hmy, hw, hh = click_context(window)
            idx = hud_hit(hmx, hmy, hw, hh)
            if 0 <= idx < len(hud["apps"]):
                set_foreground(hud["apps"][idx]["hwnd"])
                return
        if mode[0] == "windows":
            # интерактив: мышь уходит в целевое окно
            if interactive[0] >= 0:
                if not (0 <= interactive[0] < len(panels)):
                    exit_interactive()
                    return
                p = panels[interactive[0]]
                if button == glfw.MOUSE_BUTTON_LEFT:
                    if action == glfw.PRESS:
                        hview, hproj, hmx, hmy, hw, hh = click_context(window)
                        uv = panel_hit_uv(hmx, hmy, hview, p, hproj, hw, hh)
                        if uv:
                            if sendinput_mode[0]:
                                if not real_click(p, uv[0], uv[1]):
                                    forward_press(p, uv[0], uv[1])
                                    forward_release()
                            else:
                                forward_press(p, uv[0], uv[1])
                    elif action == glfw.RELEASE and not sendinput_mode[0]:
                        forward_release()
                    return
                if button == glfw.MOUSE_BUTTON_RIGHT and action == glfw.PRESS:
                    hview, hproj, hmx, hmy, hw, hh = click_context(window)
                    uv = panel_hit_uv(hmx, hmy, hview, p, hproj, hw, hh)
                    if uv:
                        if sendinput_mode[0]:
                            if not real_click(p, uv[0], uv[1], right=True):
                                forward_press(p, uv[0], uv[1], right=True)
                                forward_release(right=True)
                        else:
                            forward_press(p, uv[0], uv[1], right=True)
                            forward_release(right=True)
                return

            # панели: левая кнопка выбирает и начинает перетаскивание, правая убирает
            if button == glfw.MOUSE_BUTTON_LEFT:
                if action == glfw.PRESS and 0 <= panel_hover[0] < len(panels):
                    panel_sel[0] = panel_hover[0]
                    begin_drag(panel_hover[0], window)
                elif action == glfw.RELEASE:
                    drag_panel[0] = -1
                return
            if action == glfw.PRESS and button == glfw.MOUSE_BUTTON_RIGHT:
                if 0 <= panel_hover[0] < len(panels):
                    remove_panel(panel_hover[0])
            return

        if action != glfw.PRESS and action != glfw.RELEASE:
            return

        if mode[0] == "native":
            if native["hwnd"]:
                mx, my = glfw.get_cursor_pos(window)
                hview, hproj, hmx, hmy, hw, hh = hit_context(
                    mx, my, cur_view[0], proj)
                uv = native_quad_uv(hmx, hmy, hview, hproj, hw, hh)
                if uv:
                    cx, cy = native_client_point(uv)
                    if action == glfw.PRESS:
                        forward_dialog_mouse(native["hwnd"], cx, cy, WM_MOUSEMOVE)
                        forward_dialog_mouse(native["hwnd"], cx, cy, WM_LBUTTONDOWN)
                    else:
                        forward_dialog_mouse(native["hwnd"], cx, cy, WM_LBUTTONUP)
            return

        if action != glfw.PRESS:
            return

        if mode[0] == "browse":
            if button == glfw.MOUSE_BUTTON_RIGHT and action == glfw.PRESS:
                open_browse_menu()
                return
            if button == glfw.MOUSE_BUTTON_LEFT:
                if browse_menu[0]:
                    if 0 <= browse_menu_hover[0] < len(browse_menu_texs):
                        browse_menu_sel[0] = browse_menu_hover[0]
                        browse_menu_activate()
                elif browse_header[0]:
                    open_browse_menu()
                elif 0 <= browse_hover[0] < len(browse_entries):
                    browse_sel[0] = browse_hover[0]
                    browse_activate()
            return

        # список окон: клик по строке добавляет окно в пространство
        if mode[0] == "picker":
            if button == glfw.MOUSE_BUTTON_LEFT and 0 <= picker_hover[0] < len(picker_windows):
                if add_panel(picker_windows[picker_hover[0]]):
                    mode[0] = "windows"
            return

        if mode[0] == "settings":
            if button == glfw.MOUSE_BUTTON_RIGHT:
                # правая кнопка — на уровень назад / к плиткам
                if settings_page[0] == 1:
                    settings_page[0] = 0
                    settings_sel[0] = 3
                    refresh_settings()
                else:
                    mode[0] = "launcher"
                    sel[0] = len(apps) + 1
                return
            if button == glfw.MOUSE_BUTTON_LEFT and 0 <= settings_hover[0] < len(settings_texs):
                activate_setting(settings_hover[0])
            return

        if mode[0] != "launcher":
            return

        # правая кнопка — меню плитки
        if button == glfw.MOUSE_BUTTON_RIGHT:
            hi = hover[0]
            if 0 <= hi < len(apps):
                menu_for[0] = hi
                menu_state[0] = 1
            else:
                menu_for[0] = -1
                menu_state[0] = 0
            menu_hover[0] = -1
            return

        if button != glfw.MOUSE_BUTTON_LEFT:
            return

        # клик по открытому меню
        if menu_state[0] and 0 <= menu_for[0] < len(tile_positions):
            items = menu_items()
            mi = menu_hover[0]
            if 0 <= mi < len(items):
                act = items[mi][1]
                if act == "edit":
                    idx = menu_for[0]
                    menu_state[0] = 0
                    menu_for[0] = -1
                    start_edit(idx)
                elif act == "ask":
                    menu_state[0] = 2
                    menu_hover[0] = -1
                elif act == "delete":
                    idx = menu_for[0]
                    if 0 <= idx < len(apps):
                        remove_app(apps[idx].target)
                    menu_state[0] = 0
                    menu_for[0] = -1
                    reload_launcher()
                else:
                    menu_state[0] = 0
                    menu_for[0] = -1
                return
            # клик мимо пунктов — закрыть меню
            menu_state[0] = 0
            menu_for[0] = -1
            return

        hi = hover[0]
        if hi == len(apps):            # плитка «Добавить»
            start_add()
        elif hi == len(apps) + 1:      # плитка «Настройки»
            open_settings()
        elif 0 <= hi < len(apps):      # обычная плитка
            launch_app(apps[hi])
            mode[0] = "screen"

    glfw.set_mouse_button_callback(win, mouse_cb)

    def scroll_cb(window, xoffset, yoffset):
        if mode[0] == "native":
            if native["hwnd"]:
                mx, my = glfw.get_cursor_pos(window)
                hview, hproj, hmx, hmy, hw, hh = hit_context(
                    mx, my, cur_view[0], proj)
                uv = native_quad_uv(hmx, hmy, hview, hproj, hw, hh)
                if uv:
                    cx, cy = native_client_point(uv)
                    forward_dialog_mouse(native["hwnd"], cx, cy, WM_MOUSEWHEEL,
                                         wheel=int(120 * yoffset))
            return
        if mode[0] == "browse":
            if browse_menu[0]:
                browse_menu_sel[0] = max(
                    0, min(len(browse_menu_texs) - 1,
                           browse_menu_sel[0] + int(round(yoffset)) * 2))
            else:
                browse_sel[0] += int(round(yoffset)) * 3
                browse_clamp()
            return
        if mode[0] == "windows" and 0 <= interactive[0] < len(panels):
            p = panels[interactive[0]]
            hview, hproj, hmx, hmy, hw, hh = click_context(window)
            uv = panel_hit_uv(hmx, hmy, hview, p, hproj, hw, hh)
            if uv:
                if sendinput_mode[0]:
                    real_wheel(p, int(120 * yoffset))
                else:
                    point = uv_to_client(p, uv[0], uv[1])
                    if point:
                        cx, cy, (screen_x, screen_y) = point
                        target, _tx, _ty = point_target(
                            p.hwnd, screen_x, screen_y, cx, cy)
                        post_wheel(target, int(screen_x), int(screen_y),
                                   int(120 * yoffset))
            return
        if mode[0] == "windows" and 0 <= panel_hover[0] < len(panels):
            resize_panel(panel_hover[0], 0.05 * yoffset)

    glfw.set_scroll_callback(win, scroll_cb)

    # глобальные клавиши: работают, даже когда фокус ушёл в окно на основном мониторе
    toggle_flag = [False]
    quit_flag = [False]
    exit_flag = [False]
    hk = HotkeyThread([
        (1, MOD_CONTROL | MOD_ALT, ord("L"), lambda: toggle_flag.__setitem__(0, True)),
        (2, MOD_CONTROL | MOD_ALT, ord("Q"), lambda: quit_flag.__setitem__(0, True)),
        (3, MOD_CONTROL | MOD_ALT, 0x1B, lambda: exit_flag.__setitem__(0, True)),
    ])
    hk.start()
    hk.ready.wait(1.5)
    if 1 in hk.registered:
        print("Глобальные клавиши: Ctrl+Alt+L — лаунчер/рабочий стол, "
              "Ctrl+Alt+Esc — выйти из интерактива, Ctrl+Alt+Q — выход")
    else:
        print("ВНИМАНИЕ: не удалось зарегистрировать Ctrl+Alt+L")

    # --- отрисовка сцены для одного глаза (моно или SBS) ---
    def draw_world(view, proj, update_capture=True):
        nonlocal t_last_cap
        mvp = proj @ view
        if show_grid[0]:
            prog["mvp"].write(mvp.T.astype("f4").tobytes())
            vao.render(mode=moderngl.LINES)

        if mode[0] == "launcher":
            hl = hover[0] if hover[0] >= 0 else sel[0]
            if 0 <= hl < len(tile_positions):
                cx, cy, cz = tile_positions[hl]
                mh = proj @ view @ model_matrix(cx, cy, cz - 0.01, tw * 1.08, th * 1.08)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            for i, tile_tex in enumerate(app_textures):
                cx, cy, cz = tile_positions[i]
                mt = proj @ view @ model_matrix(cx, cy, cz, tw, th)
                tile_prog["mvp"].write(mt.T.astype("f4").tobytes())
                tile_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)

            cx, cy, cz = tile_positions[len(apps)]
            mt = proj @ view @ model_matrix(cx, cy, cz, tw, th)
            tile_prog["mvp"].write(mt.T.astype("f4").tobytes())
            add_tex.use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

            cx, cy, cz = tile_positions[len(apps) + 1]
            mt = proj @ view @ model_matrix(cx, cy, cz, tw, th)
            tile_prog["mvp"].write(mt.T.astype("f4").tobytes())
            settings_tex.use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

            if menu_state[0] and 0 <= menu_for[0] < len(tile_positions):
                items = menu_items()
                for k, (qx, qy, qz, qsx, qsy) in enumerate(menu_quads(menu_for[0])):
                    if menu_hover[0] == k:
                        mh = proj @ view @ model_matrix(qx, qy, qz - 0.005,
                                                        qsx * 1.06, qsy * 1.12)
                        tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                        sel_tex.use(0)
                        tile_vao.render(mode=moderngl.TRIANGLES)
                    mm = proj @ view @ model_matrix(qx, qy, qz, qsx, qsy)
                    tile_prog["mvp"].write(mm.T.astype("f4").tobytes())
                    menu_tex[items[k][0]].use(0)
                    tile_vao.render(mode=moderngl.TRIANGLES)
        elif mode[0] == "windows":
            if update_capture:
                update_panel_captures(time.perf_counter())
            render_panels(view, proj)
        elif mode[0] == "picker":
            render_picker(view, proj)
        elif mode[0] == "settings":
            render_settings(view, proj)
        elif mode[0] == "add":
            render_add(view, proj)
        elif mode[0] == "browse":
            if browse_menu[0]:
                render_browse_menu(view, proj)
            else:
                render_browse(view, proj)
        elif mode[0] == "native":
            render_native(view, proj)
        else:
            if args.capture:
                if update_capture:
                    now = time.perf_counter()
                    if now - t_last_cap > 1 / 30:
                        t_last_cap = now
                        try:
                            shot = sct.grab(src)
                            frame = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(
                                src["height"], src["width"], 4)
                            rgba = np.ascontiguousarray(frame[:, :, [2, 1, 0, 3]])
                            blend_cursor(rgba, get_cursor_pos(), cur_sprite,
                                         (src["left"], src["top"]))
                            tex.write(rgba.tobytes())
                        except Exception:
                            pass
                tex.use(0)

            qprog["mvp"].write(mvp.T.astype("f4").tobytes())
            qvao.render(mode=moderngl.TRIANGLES)

    def draw_overlays(view, proj, ready):
        if mode[0] == "windows":
            hint_tex = interactive_hint_tex if interactive[0] >= 0 else windows_hint_tex
            render_hint(hint_tex, view, proj)
        elif mode[0] == "picker":
            render_hint(picker_hint_tex, view, proj)
        elif mode[0] == "settings":
            render_hint(settings_hint_tex, view, proj)
        elif mode[0] == "add":
            render_hint(add_hint_tex, view, proj)
        elif mode[0] == "browse":
            render_hint(browse_hint_tex, view, proj)
        elif mode[0] == "native":
            render_hint(native_hint_tex, view, proj)

        if mode[0] not in ("settings", "picker", "add", "browse", "native"):
            prog["mvp"].write(np.eye(4, dtype="f4").tobytes())
            hud_vao.render(mode=moderngl.LINES)

        if not ready:
            frac = max(0.0, min(1.0, imu.calib_progress))

            def quad(x0, y0, x1, y1, c):
                return [x0, y0, 0.0, *c, x1, y0, 0.0, *c, x1, y1, 0.0, *c,
                        x0, y0, 0.0, *c, x1, y1, 0.0, *c, x0, y1, 0.0, *c]

            verts = quad(-0.30, -0.90, 0.30, -0.855, (0.15, 0.15, 0.18))
            verts += quad(-0.30, -0.90, -0.30 + 0.60 * frac, -0.855,
                          (0.20, 0.90, 0.40))
            bar_vbo.write(np.array(verts, dtype="f4").tobytes())
            prog["mvp"].write(np.eye(4, dtype="f4").tobytes())
            bar_vao.render(mode=moderngl.TRIANGLES)

    def draw_cursor(mx, my, vw, vh):
        nx = (mx / vw) * 2.0 - 1.0
        ny = 1.0 - (my / vh) * 2.0
        arm = 16.0 / vw * 2.0
        arm_y = 16.0 / vh * 2.0
        half = 2.5 / vw * 2.0
        half_y = 2.5 / vh * 2.0
        col = (1.0, 0.16, 0.16)

        def quad(x0, x1, y0, y1):
            return [
                x0, y0, 0.0, *col, x1, y0, 0.0, *col, x1, y1, 0.0, *col,
                x0, y0, 0.0, *col, x1, y1, 0.0, *col, x0, y1, 0.0, *col,
            ]

        verts = quad(nx - arm, nx + arm, ny - half_y, ny + half_y)
        verts += quad(nx - half, nx + half, ny - arm_y, ny + arm_y)
        cursor_vbo.write(np.array(verts, dtype="f4").tobytes())
        prog["mvp"].write(np.eye(4, dtype="f4").tobytes())
        cursor_vao.render(mode=moderngl.TRIANGLES)

    # --- HUD: часы/дата и иконки открытых окон ---
    def update_hud_inertia(dt, view):
        """Небольшое отставание HUD от поворота головы (угловая скорость IMU)."""
        decay = math.exp(-dt / HUD_LAG_TAU)
        hud_off[0] *= decay
        hud_off[1] *= decay
        rot = np.array(view[:3, :3], dtype=float)
        prev = hud_prev_rot[0]
        if prev is not None and dt > 1e-4:
            d = rot @ prev.T
            tr = float(np.trace(d))
            ang = math.acos(max(-1.0, min(1.0, (tr - 1.0) * 0.5)))
            if ang > 1e-5:
                s = math.sin(ang)
                if s > 1e-5:
                    axis = np.array([
                        d[2, 1] - d[1, 2],
                        d[0, 2] - d[2, 0],
                        d[1, 0] - d[0, 1],
                    ]) / (2.0 * s)
                    yaw_rate = axis[1] * ang / dt
                    pitch_rate = axis[0] * ang / dt
                    hud_off[0] -= yaw_rate * dt * HUD_LAG_GAIN
                    hud_off[1] += pitch_rate * dt * HUD_LAG_GAIN
        hud_off[0] = max(-HUD_LAG_MAX, min(HUD_LAG_MAX, hud_off[0]))
        hud_off[1] = max(-HUD_LAG_MAX, min(HUD_LAG_MAX, hud_off[1]))
        hud_prev_rot[0] = rot.copy()

    def hud_rects():
        rects = []
        size = HUD_ICON
        ox, oy = hud_off
        x1 = 0.97 + ox
        y0 = 0.95 - size + oy
        for _ in range(len(hud["apps"])):
            rects.append((x1 - size, y0, x1, y0 + size))
            x1 -= size + HUD_GAP
        return rects

    def refresh_hud():
        now = datetime.datetime.now()
        clock_key = now.strftime("%H:%M")
        if clock_key != hud["clock_key"]:
            wd = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")[now.weekday()]
            tex = make_tex(build_hud_clock(
                now.strftime("%H:%M"), f"{now:%d.%m.%Y} · {wd}"))
            if hud["clock"] is not None:
                try:
                    hud["clock"].release()
                except Exception:
                    pass
            hud["clock"] = tex
            hud["clock_key"] = clock_key
        try:
            own = int(glfw.get_win32_window(win))
        except Exception:
            own = 0
        try:
            wins = list_windows(exclude_hwnds=(own,))[:8]
        except Exception:
            wins = []
        key = tuple((w.hwnd, w.title) for w in wins)
        if key != hud["apps_key"]:
            for app in hud["apps"]:
                try:
                    app["tex"].release()
                except Exception:
                    pass
            apps = []
            for w in wins:
                try:
                    icon = get_window_icon(w.hwnd)
                    letter = (w.title.strip()[:1] or "?").upper()
                    apps.append({"hwnd": w.hwnd, "title": w.title,
                                 "tex": make_tex(build_hud_icon(icon, letter))})
                except Exception:
                    continue
            hud["apps"] = apps
            hud["apps_key"] = key
            hud["hover"] = -1

    def hud_hit(mx, my, vw, vh):
        if not hud["on"]:
            return -1
        nx = (2.0 * mx / vw) - 1.0
        ny = 1.0 - (2.0 * my / vh)
        for i, (x0, y0, x1, y1) in enumerate(hud_rects()):
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                return i
        return -1

    def draw_hud():
        if not hud["on"]:
            return
        if hud["clock"] is not None:
            cw = 0.34
            ch = cw * 150.0 / 460.0
            cx = -0.97 + cw / 2 + hud_off[0]
            cy = 0.95 - ch / 2 + hud_off[1]
            m = model_matrix(cx, cy, 0.0, cw, ch)
            tile_prog["mvp"].write(m.T.astype("f4").tobytes())
            hud["clock"].use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)
        for i, ((x0, y0, x1, y1), app) in enumerate(zip(hud_rects(), hud["apps"])):
            cx = (x0 + x1) / 2
            cy = (y0 + y1) / 2
            size = x1 - x0
            if i == hud["hover"]:
                mh = model_matrix(cx, cy, 0.0, size * 1.12, size * 1.12)
                tile_prog["mvp"].write(mh.T.astype("f4").tobytes())
                sel_tex.use(0)
                tile_vao.render(mode=moderngl.TRIANGLES)
            m = model_matrix(cx, cy, 0.0, size, size)
            tile_prog["mvp"].write(m.T.astype("f4").tobytes())
            app["tex"].use(0)
            tile_vao.render(mode=moderngl.TRIANGLES)

    refresh_hud()

    frames = 0
    t_last_title = 0.0
    t_last_cap = 0.0
    while not glfw.window_should_close(win):
        glfw.poll_events()

        if exit_flag[0]:
            exit_flag[0] = False
            exit_interactive()
            _focus_app()
            glfw.focus_window(win)
        if toggle_flag[0]:
            toggle_flag[0] = False
            exit_interactive()
            mode[0] = "screen" if mode[0] == "launcher" else "launcher"
            menu_state[0] = 0
            menu_for[0] = -1
            if mode[0] == "launcher":
                glfw.focus_window(win)
        if quit_flag[0]:
            break

        # результат диалога добавления/редактирования
        if dialog[0] is not None and dialog[0].done:
            wk = dialog[0]
            dialog[0] = None
            if wk.error:
                print("Диалог:", wk.error)
            elif wk.kind == "pick":
                native_reset()
                path = (wk.result or {}).get("path", "")
                if path:
                    open_add_scene("add")
                    add_fields[0] = path
                    add_fields[1] = os.path.splitext(os.path.basename(path))[0]
                    refresh_add()
                else:
                    mode[0] = "launcher"
            elif wk.result:
                cfg = load_config()
                if wk.kind == "add":
                    cfg["apps"].append(wk.result)
                else:
                    old = wk.entry.get("target", "")
                    new = wk.result
                    replaced = False
                    for e in cfg["apps"]:
                        if e["target"] == old:
                            e["name"] = new["name"]
                            e["target"] = new["target"]
                            replaced = True
                            break
                    if not replaced:
                        cfg["apps"].append(new)
                        if old and old not in cfg["hidden"]:
                            cfg["hidden"].append(old)
                save_config(cfg)
                reload_launcher()

        if soft_edges[0]:
            scene_fbo.use()
            ctx.viewport = (0, 0, w, h)
            scene_fbo.clear(0.02, 0.02, 0.03)
        else:
            ctx.screen.use()
            ctx.viewport = (0, 0, w, h)
            ctx.clear(0.02, 0.02, 0.03)

        with imu.lock:
            R = imu.rot.copy()
            g = None if imu.gravity is None else imu.gravity.copy()
            yaw = imu.yaw_deg
            ready = imu.ready
        # оси камеры определяем по текущей гравитации — в момент ре-центровки,
        # когда очки надеты и голова в нейтральном положении
        P = ImuThread._frame_from_gravity(g) if g is not None else np.eye(3)
        if not ready:
            # ещё идёт калибровка — опорная ориентация по горизонту
            R0[0] = level_reference(R, P)
            P0[0] = P
            was_ready[0] = False
        elif recenter_pending[0] or not was_ready[0]:
            # «вперёд» = азимут в момент калибровки / нажатия R, но строго по горизонту
            R0[0] = level_reference(R, P)
            P0[0] = P
            yaw_offset[0] = yaw
            recenter_pending[0] = False
            was_ready[0] = True

        # R: устройство -> мир (Z вверх). R0 — горизонтная опора (камера -> мир).
        view = np.eye(4, dtype="f4")
        view[:3, :3] = P0[0].T @ R.T @ R0[0]
        mvp = proj @ view
        if args.fixed_view:
            view = np.eye(4, dtype="f4")
            mvp = proj @ view
            ready = True

        t_hud_now = time.perf_counter()
        dt_hud = min(0.1, max(0.0, t_hud_now - hud_last[0]))
        hud_last[0] = t_hud_now
        if hud["on"]:
            update_hud_inertia(dt_hud, view)
        else:
            hud_off[0] = hud_off[1] = 0.0
            hud_prev_rot[0] = None

        cur_view[0] = view
        if mode[0] == "windows" and interactive[0] < 0:
            update_drag()

        # наведение мышью: в SBS — в той половине, где курсор
        hovered = bool(glfw.get_window_attrib(win, glfw.HOVERED))
        mx, my = mouse_local(win) if hovered else (0.0, 0.0)
        hit_view, hit_proj, hit_mx, hit_my, hit_w, hit_h = hit_context(
            mx, my, view, proj)
        hud["hover"] = (hud_hit(hit_mx, hit_my, hit_w, hit_h)
                        if hovered else -1)
        if mode[0] == "launcher" and tile_positions:
            hover[0] = (tile_at(hit_mx, hit_my, hit_view, hit_proj, hit_w, hit_h)
                        if hovered else -1)
            if 0 <= hover[0] < len(tile_positions):
                sel[0] = hover[0]
            if hovered and menu_state[0] and 0 <= menu_for[0] < len(tile_positions):
                menu_hover[0] = quad_at(hit_mx, hit_my, hit_view,
                                        menu_quads(menu_for[0]),
                                        hit_proj, hit_w, hit_h)
            else:
                menu_hover[0] = -1
        else:
            hover[0] = -1
            menu_state[0] = 0
            menu_for[0] = -1
            menu_hover[0] = -1
            picker_hover[0] = -1
            panel_hover[0] = -1
            settings_hover[0] = -1
            browse_hover[0] = -1
            browse_header[0] = False
            browse_menu_hover[0] = -1
            if hovered and mode[0] == "picker" and picker_texs:
                row = quad_at(hit_mx, hit_my, hit_view, picker_quads(),
                              hit_proj, hit_w, hit_h)
                if row >= 0:
                    picker_hover[0] = picker_scroll[0] + row
            elif hovered and mode[0] == "windows" and panels:
                panel_hover[0] = panel_at(hit_mx, hit_my, hit_view,
                                          hit_proj, hit_w, hit_h)
            elif hovered and mode[0] == "settings" and settings_texs:
                settings_hover[0] = quad_at(hit_mx, hit_my, hit_view,
                                            settings_quads(),
                                            hit_proj, hit_w, hit_h)
            elif hovered and mode[0] == "browse" and browse_texs:
                if browse_menu[0]:
                    browse_menu_hover[0] = quad_at(
                        hit_mx, hit_my, hit_view, browse_menu_quads(),
                        hit_proj, hit_w, hit_h)
                    browse_header[0] = False
                else:
                    browse_menu_hover[0] = -1
                    row = quad_at(hit_mx, hit_my, hit_view, browse_quads(),
                                  hit_proj, hit_w, hit_h)
                    browse_header[0] = (row == 0)
                    browse_hover[0] = ((row - 1 + browse_scroll[0])
                                       if row > 0 else -1)

        # интерактив: наведение мыши тоже уходит в целевое окно
        if (mode[0] == "windows" and hovered and 0 <= interactive[0] < len(panels)
                and not sendinput_mode[0]):
            p = panels[interactive[0]]
            uv = panel_hit_uv(hit_mx, hit_my, hit_view, p,
                              hit_proj, hit_w, hit_h)
            if uv is None:
                last_forward[0] = None
            else:
                key = (round(uv[0], 4), round(uv[1], 4),
                       mouse_hold["left"], mouse_hold["right"])
                if key != last_forward[0]:
                    forward_move(p, uv[0], uv[1])
                    last_forward[0] = key

        # сцена: моно или SBS (два прохода по глазам)
        if hud["on"] and time.perf_counter() - hud_t[0] > 0.5:
            hud_t[0] = time.perf_counter()
            try:
                refresh_hud()
            except Exception:
                pass
        if mode[0] == "native":
            update_native_capture()
        if stereo[0]:
            for eye in (0, 1):
                ctx.viewport = (0 if eye == 0 else w // 2, 0, w // 2, h)
                draw_world(eye_view(view, eye), eye_proj(eye),
                           update_capture=(eye == 0))
        else:
            ctx.viewport = (0, 0, w, h)
            draw_world(view, proj)

        ctx.viewport = (0, 0, w, h)
        post_prog["stereo"] = 1 if stereo[0] else 0
        # пост-проход: блюр и затухание к краям кадра — прячет рамку LCD
        if soft_edges[0]:
            ctx.screen.use()
            ctx.viewport = (0, 0, w, h)
            ctx.clear(0.0, 0.0, 0.0)
            scene_tex.use(0)
            post_vao.render(mode=moderngl.TRIANGLES)

        # оверлеи (подсказки, прицел, калибровка) — на каждый глаз
        if stereo[0]:
            for eye in (0, 1):
                ctx.viewport = (0 if eye == 0 else w // 2, 0, w // 2, h)
                draw_overlays(eye_view(view, eye), eye_proj(eye), ready)
                draw_hud()
        else:
            ctx.viewport = (0, 0, w, h)
            draw_overlays(view, proj, ready)
            draw_hud()

        # красный крестик следует за мышью (в SBS — в обеих половинах)
        if hovered:
            if stereo[0]:
                half_w = w // 2
                local_x = mx if mx < half_w else mx - half_w
                for eye in (0, 1):
                    ctx.viewport = (0 if eye == 0 else half_w, 0, half_w, h)
                    draw_cursor(local_x, my, half_w, h)
            else:
                ctx.viewport = (0, 0, w, h)
                draw_cursor(mx, my, w, h)

        if args.snapshot and frames == args.snapshot_frame:
            data = ctx.screen.read(components=3, alignment=1)
            from PIL import Image
            img = Image.frombytes("RGB", (w, h), data).transpose(Image.FLIP_TOP_BOTTOM)
            img.save(args.snapshot)
            print("snapshot:", args.snapshot)

        glfw.swap_buffers(win)

        frames += 1
        now = time.perf_counter()
        if now - t_last_title > 0.25:
            t_last_title = now
            if not ready:
                status = f"CALIBRATING {imu.calib_samples}/120 - hold still"
            elif mode[0] == "picker":
                status = f"окна: {len(picker_windows)}  (Enter=добавить, W=назад)"
            elif mode[0] == "windows" and interactive[0] >= 0:
                p = panels[interactive[0]]
                status = f"ИНТЕРАКТИВ: {p.title[:26]}  (Esc=выйти)"
            elif mode[0] == "windows" and panels:
                p = panels[panel_sel[0]]
                status = (f"окно {panel_sel[0] + 1}/{len(panels)}: {p.title[:22]} "
                          f"| {p.scale * 100:.0f}% | az={p.az:+.0f}° el={p.el:+.0f}°")
            elif mode[0] == "settings":
                status = "Настройки: ↑/↓, Enter — изменить, Esc — назад"
            elif mode[0] == "add":
                status = "Новая плитка: Tab, F2 — обзор, Enter — сохранить"
            elif mode[0] == "browse":
                status = f"Проводник: {browse_dir[0]}"
            elif mode[0] == "native":
                status = "Выбор файла: клик/колесо в сцене, Esc — отмена"
            elif mode[0] == "launcher":
                if 0 <= sel[0] < len(apps):
                    status = f"launcher: {apps[sel[0]].name}  (Tab=screen, Enter=launch)"
                elif sel[0] == len(apps):
                    status = "launcher: Добавить приложение"
                else:
                    status = "launcher: Настройки"
            else:
                status = f"yaw={yaw - yaw_offset[0]:+6.1f} deg  (Tab=launcher, W=окна)"
            glfw.set_window_title(
                win,
                f"RayNeo 3DoF | {status} | {imu.rate_hz:.0f} Hz | "
                f"R=center G=grid W=windows"
                f"{' | SBS' if stereo[0] else ''}",
            )
        if args.frames and frames >= args.frames:
            break

    imu.running = False
    imu.join(timeout=1.5)
    glfw.terminate()
    set_display_mode(False, settle=0.2)
    if imu.error:
        print("IMU error:", imu.error)


if __name__ == "__main__":
    main()
