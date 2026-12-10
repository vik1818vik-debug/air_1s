"""Проброс ввода в настоящее окно Windows.

Сцена остаётся в фокусе (очки), а события уходят целевому окну через
``PostMessage``:

* мышь — в самое глубокое дочернее окно под точкой (кнопка, поле ввода,
  render-widget браузера), координаты пересчитываются в его клиентские;
* клавиатура — в окно, которое держит фокус в потоке цели
  (``GetGUIThreadInfo.hwndFocus``), иначе — в само окно.

Синтетические сообщения понимают обычные Win32-приложения и большинство
браузерных окон; игры с DirectInput и приложения, читающие Raw Input,
такой ввод игнорируют — для них нужен другой уровень (SendInput/хук).
"""

import ctypes
from ctypes import wintypes

from wincapture import POINT, RECT

user32 = ctypes.windll.user32

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MOUSEWHEEL = 0x020A
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MAPVK_VSC_TO_VK = 1
MAPVK_VSC_TO_VK_EX = 3


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", RECT),
    ]


user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                ctypes.c_ssize_t]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
user32.GetGUIThreadInfo.restype = wintypes.BOOL
user32.RealChildWindowFromPoint.argtypes = [wintypes.HWND, POINT]
user32.RealChildWindowFromPoint.restype = wintypes.HWND
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ScreenToClient.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.WindowFromPoint.argtypes = [POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.EnumChildWindows.argtypes = [
    wintypes.HWND,
    ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
    wintypes.LPARAM,
]
user32.EnumChildWindows.restype = wintypes.BOOL

GA_ROOT = 2


def point_target(hwnd, screen_x, screen_y, client_x, client_y):
    """Куда реально попал бы клик: окно под точкой экрана, если оно из цели.

    Для видимого окна это повторяет обычный hit-test Windows (браузер сам
    разбирает, куда внутри страницы пришёлся клик). Если окно перекрыто,
    берём самое глубокое дочернее окно по топологии.
    """
    hit = user32.WindowFromPoint(POINT(int(screen_x), int(screen_y)))
    if hit:
        root = user32.GetAncestor(hit, GA_ROOT)
        if int(root or hit) == int(hwnd):
            point = POINT(int(screen_x), int(screen_y))
            if user32.ScreenToClient(hit, ctypes.byref(point)):
                return int(hit), point.x, point.y
    return child_at_client(hwnd, client_x, client_y)


def client_origin(hwnd):
    """Клиентский (0,0) окна в экранных координатах."""
    point = POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    return point.x, point.y


def child_at_client(hwnd, x, y):
    """Самое глубокое дочернее окно под точкой + координаты в нём."""
    current, cx, cy = int(hwnd), int(x), int(y)
    for _ in range(8):
        child = user32.RealChildWindowFromPoint(current, POINT(cx, cy))
        if not child or int(child) == current:
            return current, cx, cy
        point = POINT(cx, cy)
        if not user32.ClientToScreen(current, ctypes.byref(point)):
            return current, cx, cy
        if not user32.ScreenToClient(child, ctypes.byref(point)):
            return current, cx, cy
        current, cx, cy = int(child), point.x, point.y
    return current, cx, cy


def _window_class(hwnd):
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(int(hwnd), buf, 128)
    return buf.value


TEXT_CLASS_HINTS = ("edit", "richedit", "scintilla", "textbox", "text")


def _is_text_class(cls):
    low = cls.lower()
    return any(h in low for h in TEXT_CLASS_HINTS)


def _find_text_child(hwnd):
    """Ищет дочерний контрол ввода (Notepad, RichEdit и т.п.)."""
    found = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(child, _lparam):
        if _is_text_class(_window_class(child)):
            found.append(int(child))
            return False
        return True

    try:
        user32.EnumChildWindows(int(hwnd), proc_type(callback), 0)
    except Exception:
        pass
    return found[0] if found else 0


def focused_window(hwnd):
    """Окно в потоке цели, которое принимает клавиатуру."""
    thread_id = user32.GetWindowThreadProcessId(hwnd, None)
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(GUITHREADINFO)
    focus = 0
    if (user32.GetGUIThreadInfo(thread_id, ctypes.byref(info))
            and info.hwndFocus and user32.IsWindow(info.hwndFocus)):
        focus = int(info.hwndFocus)
    if focus and _is_text_class(_window_class(focus)):
        return focus
    child = _find_text_child(hwnd)
    if child:
        return child
    return focus or int(hwnd)


def is_text_window(hwnd):
    """True для обычного поля ввода (Edit/RichEdit/Scintilla)."""
    try:
        return _is_text_class(_window_class(hwnd))
    except Exception:
        return False


def _lparam(x, y):
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def post_mouse_move(hwnd, x, y, left=False, right=False):
    flags = (MK_LBUTTON if left else 0) | (MK_RBUTTON if right else 0)
    return bool(user32.PostMessageW(int(hwnd), WM_MOUSEMOVE, flags, _lparam(x, y)))


def post_mouse_button(hwnd, down, x, y, right=False):
    if right:
        message = WM_RBUTTONDOWN if down else WM_RBUTTONUP
        flags = MK_RBUTTON if down else 0
    else:
        message = WM_LBUTTONDOWN if down else WM_LBUTTONUP
        flags = MK_LBUTTON if down else 0
    return bool(user32.PostMessageW(int(hwnd), message, flags, _lparam(x, y)))


def post_wheel(hwnd, screen_x, screen_y, delta):
    wparam = (int(delta) & 0xFFFF) << 16
    return bool(user32.PostMessageW(int(hwnd), WM_MOUSEWHEEL, wparam,
                                    _lparam(screen_x, screen_y)))


def vk_from_scancode(scancode):
    code = int(scancode) & 0xFF
    vk = user32.MapVirtualKeyW(code, MAPVK_VSC_TO_VK_EX)
    if not vk:
        vk = user32.MapVirtualKeyW(code, MAPVK_VSC_TO_VK)
    return int(vk)


def post_key(hwnd, vk, scancode, down):
    extended = bool(int(scancode) & 0x100)
    scan = int(scancode) & 0xFF
    lparam = 1 | (scan << 16)
    if extended:
        lparam |= 1 << 24
    if not down:
        lparam |= (1 << 30) | (1 << 31)
    message = WM_KEYDOWN if down else WM_KEYUP
    return bool(user32.PostMessageW(int(hwnd), message, int(vk), lparam))


WM_CHAR = 0x0102
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12


def post_char(hwnd, ch):
    return bool(user32.PostMessageW(int(hwnd), WM_CHAR, ord(ch), 1))


def key_text_char(vk):
    """Печатный символ для VK (буквы/цифры/пробел/Enter/Backspace/Tab)."""
    shift = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
    ctrl = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
    alt = bool(user32.GetKeyState(VK_MENU) & 0x8000)
    if ctrl or alt:
        return None
    if 0x41 <= vk <= 0x5A:
        return chr(vk + (0 if shift else 32))
    if 0x30 <= vk <= 0x39:
        return chr(vk)
    return {0x20: " ", 0x0D: "\r", 0x08: "\b", 0x09: "\t"}.get(vk)


# --- настоящий SendInput (для режима real input) ---
ULONG_PTR = ctypes.c_size_t
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008
INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT


def _send_inputs(inputs):
    arr = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def send_key_scancode(scancode, down):
    scan = int(scancode) & 0xFF
    flags = KEYEVENTF_SCANCODE
    if int(scancode) & 0x100:
        flags |= KEYEVENTF_EXTENDEDKEY
    if not down:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, scan, flags, 0, 0)
    return _send_inputs([inp]) == 1


def send_key_vk(vk, down):
    """Настоящее нажатие по виртуальному коду (с нормальным скан-кодом)."""
    flags = 0 if down else KEYEVENTF_KEYUP
    scan = user32.MapVirtualKeyW(int(vk) & 0xFF, 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(int(vk) & 0xFF, scan, flags, 0, 0)
    return _send_inputs([inp]) == 1


def send_unicode_char(ch):
    code = ord(ch)
    down = INPUT(type=INPUT_KEYBOARD)
    down.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)
    up = INPUT(type=INPUT_KEYBOARD)
    up.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
    return _send_inputs([down, up]) == 2


def send_mouse_button(down, right=False):
    flags = ((MOUSEEVENTF_RIGHTDOWN if right else MOUSEEVENTF_LEFTDOWN)
             if down else
             (MOUSEEVENTF_RIGHTUP if right else MOUSEEVENTF_LEFTUP))
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    return _send_inputs([inp]) == 1


def send_mouse_wheel(delta):
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, int(delta) & 0xFFFFFFFF,
                        MOUSEEVENTF_WHEEL, 0, 0)
    return _send_inputs([inp]) == 1
