"""Извлечение иконок Windows (HICON -> PIL.Image) через ctypes.

Без pywin32: используем shell32.SHGetFileInfoW + gdi32.GetDIBits.
"""

import ctypes
from ctypes import wintypes

from PIL import Image

shell32 = ctypes.windll.shell32
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


class SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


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
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


SHGFI_ICON = 0x000000100
SHGFI_LARGEICON = 0x000000000


# --- прототипы функций (иначе ctypes теряет 64-битные хэндлы) ---
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(ICONINFO)]
user32.GetIconInfo.restype = wintypes.BOOL
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.DestroyIcon.restype = wintypes.BOOL

gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID]
gdi32.GetObjectW.restype = ctypes.c_int
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
gdi32.SelectObject.restype = wintypes.HANDLE
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    wintypes.LPVOID, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int

shell32.SHGetFileInfoW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(SHFILEINFOW),
    wintypes.UINT, wintypes.UINT,
]
shell32.SHGetFileInfoW.restype = ctypes.c_void_p


def _hicon_to_image(hicon):
    ii = ICONINFO()
    if not user32.GetIconInfo(hicon, ctypes.byref(ii)):
        return None

    bm = BITMAP()
    gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(BITMAP), ctypes.byref(bm))
    w, h = bm.bmWidth, bm.bmHeight
    if w <= 0 or h <= 0:
        if ii.hbmMask:
            gdi32.DeleteObject(ii.hbmMask)
        if ii.hbmColor:
            gdi32.DeleteObject(ii.hbmColor)
        return None

    hdc = user32.GetDC(None)
    memdc = gdi32.CreateCompatibleDC(hdc)
    gdi32.SelectObject(memdc, ii.hbmColor)

    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h  # top-down
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = 0  # BI_RGB

    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(memdc, ii.hbmColor, 0, h, buf, ctypes.byref(bi), 0)

    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(None, hdc)
    if ii.hbmMask:
        gdi32.DeleteObject(ii.hbmMask)
    if ii.hbmColor:
        gdi32.DeleteObject(ii.hbmColor)

    img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
    # у части иконок альфа приходит нулевой — тогда считаем её непрозрачной
    if img.getchannel("A").getextrema() == (0, 0):
        img.putalpha(255)
    return img


def get_icon(path):
    """Возвращает PIL.Image (RGBA) иконки файла/ярлыка или None."""
    info = SHFILEINFOW()
    res = shell32.SHGetFileInfoW(
        ctypes.c_wchar_p(path), 0,
        ctypes.byref(info), ctypes.sizeof(info),
        SHGFI_ICON | SHGFI_LARGEICON,
    )
    if not res or not info.hIcon:
        return None
    try:
        return _hicon_to_image(info.hIcon)
    finally:
        user32.DestroyIcon(info.hIcon)


# --- иконка живого окна (для HUD) ---
WM_GETICON = 0x007F
ICON_BIG = 1
ICON_SMALL = 0
GCLP_HICON = -14
GCLP_HICONSM = -34

user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.IsHungAppWindow.argtypes = [wintypes.HWND]
user32.IsHungAppWindow.restype = wintypes.BOOL
try:
    user32.GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetClassLongPtrW.restype = ctypes.c_void_p
except AttributeError:
    pass


def get_window_icon(hwnd):
    """Иконка окна: WM_GETICON -> класс окна; None, если нет.

    Иконки окна принадлежат ему, поэтому DestroyIcon не вызываем.
    """
    try:
        if user32.IsHungAppWindow(int(hwnd)):
            return None
    except Exception:
        pass
    for kind in (ICON_BIG, ICON_SMALL):
        hicon = user32.SendMessageW(int(hwnd), WM_GETICON, kind, 0)
        if hicon:
            try:
                img = _hicon_to_image(wintypes.HICON(hicon))
            except Exception:
                img = None
            if img is not None:
                return img
    for attr in (GCLP_HICON, GCLP_HICONSM):
        try:
            hicon = user32.GetClassLongPtrW(int(hwnd), attr)
        except Exception:
            hicon = 0
        if hicon:
            try:
                img = _hicon_to_image(wintypes.HICON(hicon))
            except Exception:
                img = None
            if img is not None:
                return img
    return None


if __name__ == "__main__":
    import sys

    p = sys.argv[1] if len(sys.argv) > 1 else "C:\\Windows\\System32\\notepad.exe"
    im = get_icon(p)
    print("icon:", im, im.size if im else None)
    if im:
        im.save("diag\\icon_test.png")
        print("saved diag\\icon_test.png")
