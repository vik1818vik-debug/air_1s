"""Захват отдельных окон Windows для режима мультиокон.

Два пути, выбор автоматический:

* **Быстрый** — если окно целиком на экране и в контрольных точках видно
  именно его, пиксели копируются с экранного DC через ``BitBlt`` (~2-5 мс).
  Это основной режим: окна на основном мониторе ничем не перекрыты, пока
  3DoF-сцена висит на очках.
* **Медленный** — если окно перекрыто, свёрнуто в пикселях или выходит за
  экран, используется ``PrintWindow`` с ``PW_RENDERFULLCONTENT``: DWM
  отрисовывает окно целиком (~60-150 мс), поэтому такой кадр обновляется
  не чаще ``slow_interval`` секунд, а между обновлениями отдаётся кэш.

Модуль ничего не знает про OpenGL: отдаёт numpy-массив BGRA (uint8) без
перекодирования каналов — панель в 3DoF-сцене показывает его через шейдер
со swizzle. Кадр может быть прорежен целочисленным шагом до ``max_size``.
"""

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass

import numpy as np

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
dwmapi = ctypes.windll.dwmapi
kernel32 = ctypes.windll.kernel32

# --- константы Windows ---
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_CLOAKED = 14
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GA_ROOT = 2

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

EXCLUDE_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "DV2ControlHost", "Windows.UI.Core.CoreWindow", "ForegroundStaging",
    "MultitaskingViewFrame", "TaskManagerWindow", "XamlExplorerHostIslandWindow",
})
EXCLUDE_TITLES = frozenset({
    "Default IME", "MSCTFIME UI", "Program Manager", "Программа",
})


# --- структуры и прототипы ---
class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", wintypes.DWORD * 3)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
for _fn in (user32.IsWindowVisible, user32.IsIconic, user32.IsWindow,
            user32.IsHungAppWindow):
    _fn.argtypes = [wintypes.HWND]
    _fn.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.WindowFromPoint.argtypes = [POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL

gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE,
                                   wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int,
                         wintypes.DWORD]
gdi32.BitBlt.restype = wintypes.BOOL

dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                         ctypes.c_void_p, wintypes.DWORD]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


@dataclass(frozen=True)
class WindowInfo:
    """Видимое окно верхнего уровня."""

    hwnd: int
    title: str
    pid: int
    exe: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def window_rect(hwnd):
    """Видимые границы окна (без тени DWM)."""
    r = RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                    ctypes.byref(r), ctypes.sizeof(r)) == 0:
        if r.right > r.left and r.bottom > r.top:
            return r.left, r.top, r.right, r.bottom
    if user32.GetWindowRect(hwnd, ctypes.byref(r)):
        if r.right > r.left and r.bottom > r.top:
            return r.left, r.top, r.right, r.bottom
    return None


def _is_cloaked(hwnd):
    value = wintypes.DWORD(0)
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED,
                                    ctypes.byref(value), ctypes.sizeof(value)) == 0:
        return bool(value.value)
    return False


def _process_exe(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(handle)
    return ""


def list_windows(exclude_hwnds=()):
    """Список видимых окон верхнего уровня в порядке z-порядка (сверху вниз)."""
    exclude = {int(h) for h in exclude_hwnds}
    own_pid = os.getpid()
    found = []

    def callback(hwnd, _lparam):
        try:
            if hwnd in exclude or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            if user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            if _is_cloaked(hwnd):
                return True

            rect = window_rect(hwnd)
            if not rect:
                return True
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            if width < 120 or height < 90:
                return True

            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own_pid:
                return True

            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            if cls_buf.value in EXCLUDE_CLASSES:
                return True

            title_buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buf, 512)
            title = title_buf.value.strip()
            if not title or title in EXCLUDE_TITLES:
                return True

            found.append(WindowInfo(int(hwnd), title, pid.value, _process_exe(pid.value), *rect))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found


def is_valid_window(hwnd):
    return bool(user32.IsWindow(hwnd))


def set_foreground(hwnd):
    """Поднять окно на передний план (с обходом ограничения фокуса)."""
    if not is_valid_window(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.SetForegroundWindow(hwnd):
        return True
    # Windows не даёт менять фокус «чужому» потоку — прицепляемся к активному.
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    current = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(current, fg_thread, True)
    try:
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        user32.AttachThreadInput(current, fg_thread, False)


def _shrink(frame, max_size):
    """Прореживает кадр целочисленным шагом — быстро и без PIL."""
    height, width = frame.shape[:2]
    max_w, max_h = max_size
    step_x = max(1, width // max_w)
    step_y = max(1, height // max_h)
    if step_x == 1 and step_y == 1:
        return frame
    return frame[::step_y, ::step_x]


class _Dib:
    """32-битный DIB-раздел с прямым доступом к пикселям (BGRA, top-down)."""

    def __init__(self, width, height):
        self.width = width
        self.height = height
        screen = user32.GetDC(None)
        try:
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height          # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            self.bits = ctypes.c_void_p()
            self.hbm = gdi32.CreateDIBSection(screen, ctypes.byref(bmi), DIB_RGB_COLORS,
                                              ctypes.byref(self.bits), None, 0)
            if not self.hbm or not self.bits.value:
                raise OSError("CreateDIBSection failed")
            self.memdc = gdi32.CreateCompatibleDC(screen)
            self.old = gdi32.SelectObject(self.memdc, self.hbm)
        finally:
            user32.ReleaseDC(None, screen)
        self._buf = (ctypes.c_ubyte * (width * height * 4)).from_address(self.bits.value)
        self.pixels = np.ctypeslib.as_array(self._buf).reshape(height, width, 4)

    def clear(self):
        self.pixels[...] = 0

    def read(self):
        return self.pixels.copy()

    def close(self):
        if getattr(self, "memdc", None):
            gdi32.SelectObject(self.memdc, self.old)
            gdi32.DeleteDC(self.memdc)
            self.memdc = None
        if getattr(self, "hbm", None):
            gdi32.DeleteObject(self.hbm)
            self.hbm = None
        self.pixels = None
        self._buf = None


class WindowCapture:
    """Живой захват одного окна.

    ``grab()`` возвращает RGBA-кадр или None, если окно свернулось/закрылось
    или захват не удался (тогда панель продолжает показывать прошлый кадр).
    """

    def __init__(self, hwnd, max_size=(1280, 720), slow_interval=0.35):
        self.hwnd = int(hwnd)
        self.max_size = max_size
        self.slow_interval = slow_interval
        self._dib = None
        self._screen_dc = None
        self._last = None
        self._last_slow = 0.0
        self._error_reported = False

    def _ensure_dib(self, width, height):
        if self._dib is None or self._dib.width != width or self._dib.height != height:
            if self._dib is not None:
                self._dib.close()
            self._dib = _Dib(width, height)
        return self._dib

    def _screen_bitblt(self, dib, rect):
        if self._screen_dc is None:
            self._screen_dc = user32.GetDC(None)
        return bool(gdi32.BitBlt(dib.memdc, 0, 0, dib.width, dib.height,
                                 self._screen_dc, rect[0], rect[1], SRCCOPY))

    def _visible_on_screen(self, rect):
        """Окно целиком в пределах экрана и не перекрыто в контрольных точках."""
        left, top, right, bottom = rect
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        if vw <= 0 or vh <= 0:
            return False
        if left < vx or top < vy or right > vx + vw or bottom > vy + vh:
            return False
        width, height = right - left, bottom - top
        dx, dy = int(width * 0.15), int(height * 0.15)
        points = [
            ((left + right) // 2, (top + bottom) // 2),
            (left + dx, top + dy), (right - dx, top + dy),
            (left + dx, bottom - dy), (right - dx, bottom - dy),
        ]
        for x, y in points:
            hit = user32.WindowFromPoint(POINT(x, y))
            if not hit:
                return False
            if int(user32.GetAncestor(hit, GA_ROOT) or hit) != self.hwnd:
                return False
        return True

    def _grab_screen(self, rect):
        dib = self._ensure_dib(rect[2] - rect[0], rect[3] - rect[1])
        if self._screen_bitblt(dib, rect):
            frame = dib.pixels
            if frame[::8, ::8, :3].any():
                return frame
        return None

    def _grab_printwindow(self, rect):
        if user32.IsHungAppWindow(self.hwnd):
            return None
        dib = self._ensure_dib(rect[2] - rect[0], rect[3] - rect[1])
        dib.clear()
        ok = bool(user32.PrintWindow(self.hwnd, dib.memdc, PW_RENDERFULLCONTENT))
        if not ok:
            return None
        frame = dib.pixels
        if not frame[::8, ::8, :3].any():
            return None
        return frame

    def grab(self):
        try:
            return self._grab()
        except Exception as exc:
            if not self._error_reported:
                self._error_reported = True
                print(f"Захват окна: {exc!r}")
            return self._last

    def _grab(self):
        if not is_valid_window(self.hwnd) or user32.IsIconic(self.hwnd):
            return None
        rect = window_rect(self.hwnd)
        if not rect or rect[2] - rect[0] < 8 or rect[3] - rect[1] < 8:
            return None

        # Быстрый путь: окно видно на мониторе — берём пиксели прямо с экрана.
        # Возвращаем вид на DIB: вызывающий обязан скопировать его в текстуру
        # до следующего grab().
        if self._visible_on_screen(rect):
            frame = self._grab_screen(rect)
            if frame is not None:
                return _shrink(frame, self.max_size)

        # Медленный путь: перекрытое/ушедшее за экран окно рисует DWM.
        now = time.perf_counter()
        if self._last is not None and now - self._last_slow < self.slow_interval:
            return self._last
        self._last_slow = now
        frame = self._grab_printwindow(rect)
        if frame is not None:
            self._last = np.array(_shrink(frame, self.max_size))
        return self._last

    def close(self):
        if self._dib is not None:
            self._dib.close()
            self._dib = None
        if self._screen_dc is not None:
            user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None
        self._last = None
