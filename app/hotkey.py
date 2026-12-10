"""Глобальные горячие клавиши Windows (RegisterHotKey).

Нужны, когда окно 3DoF теряет фокус: клик по зеркалу рабочего стола уходит
в настоящее приложение на основном мониторе, и обычные клавиши до нас
уже не доходят.

Клавиши регистрируются в отдельном потоке со скрытым окном и своим
циклом сообщений, поэтому не конфликтуют с обработкой сообщений GLFW.
"""

import ctypes
import threading
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t

WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.WORD
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT


class HotkeyThread(threading.Thread):
    """Регистрирует набор горячих клавиш и вызывает колбэки из своего потока.

    bindings: список (id, mods, vk, callback).
    """

    def __init__(self, bindings):
        super().__init__(daemon=True)
        self.bindings = bindings
        self.hwnd = None
        self.registered = []
        self.ready = threading.Event()
        self._proc_ref = None

    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        clsname = f"RayNeoHotkey{id(self)}"

        def proc(hwnd, msg, wparam, lparam):
            if msg == WM_HOTKEY:
                for hid, _mods, _vk, cb in self.bindings:
                    if wparam == hid:
                        try:
                            cb()
                        except Exception:
                            pass
                        return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc_ref = WNDPROC(proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc_ref
        wc.hInstance = hinst
        wc.lpszClassName = clsname
        user32.RegisterClassW(ctypes.byref(wc))

        self.hwnd = user32.CreateWindowExW(
            0, clsname, "RayNeoHotkey", 0, 0, 0, 0, 0,
            None, None, hinst, None,
        )
        if not self.hwnd:
            self.ready.set()
            return

        for hid, mods, vk, _cb in self.bindings:
            if user32.RegisterHotKey(self.hwnd, hid, mods | MOD_NOREPEAT, vk):
                self.registered.append(hid)
        self.ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        for hid in self.registered:
            user32.UnregisterHotKey(self.hwnd, hid)
