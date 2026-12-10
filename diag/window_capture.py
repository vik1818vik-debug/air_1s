"""Проверка захвата отдельных окон Windows.

Запуск из корня проекта:
    python diag\\window_capture.py              # список видимых окон
    python diag\\window_capture.py --save 4     # + сохранить первые 4 кадра в diag/
    python diag\\window_capture.py --title chrome --save 1
"""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "app"))

from PIL import Image

from wincapture import list_windows, WindowCapture


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", type=int, default=0, help="сохранить N кадров в diag/")
    ap.add_argument("--title", default="", help="фильтр по подстроке заголовка")
    args = ap.parse_args()

    windows = list_windows()
    if args.title:
        windows = [w for w in windows if args.title.lower() in w.title.lower()]

    print(f"Видимых окон: {len(windows)}")
    for i, w in enumerate(windows):
        print(f"  [{i:2d}] {w.width}x{w.height}  {w.exe or '?':20s}  «{w.title}»")

    saved = 0
    for w in windows:
        if saved >= args.save:
            break
        cap = WindowCapture(w.hwnd, max_size=(960, 540))
        try:
            t0 = time.perf_counter()
            frame = cap.grab()
            elapsed = (time.perf_counter() - t0) * 1000.0
        finally:
            cap.close()
        if frame is None:
            print(f"  ЗАХВАТ НЕ УДАЛСЯ: {w.title}")
            continue
        path = os.path.join(ROOT, "diag", f"window_{saved}.png")
        Image.fromarray(frame, "RGBA").save(path)
        print(f"  сохранено {path}  {frame.shape[1]}x{frame.shape[0]}  {elapsed:.1f} мс")
        saved += 1

    if args.save and saved == 0:
        print("Не удалось захватить ни одного окна.")


if __name__ == "__main__":
    main()
