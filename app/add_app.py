"""Диалог добавления приложения в apps.json.

Запуск: двойной клик по add_app.cmd или `python app\\add_app.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

from launcher import load_config, save_config


def main():
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)

    path = filedialog.askopenfilename(
        title="Выберите приложение для плитки",
        filetypes=[
            ("Программы и ярлыки", "*.exe *.lnk *.bat *.cmd *.url"),
            ("Все файлы", "*.*"),
        ],
    )
    if not path:
        return

    path = os.path.normpath(path)
    default = os.path.splitext(os.path.basename(path))[0]
    name = simpledialog.askstring("Новая плитка", "Название на плитке:",
                                  initialvalue=default, parent=root)
    if not name or not name.strip():
        return

    cfg = load_config()
    cfg["apps"].append({"name": name.strip(), "target": path})
    save_config(cfg)

    messagebox.showinfo(
        "Готово",
        f"«{name.strip()}» добавлено в apps.json.\n\n"
        "В очках нажмите F5, чтобы обновить плитки.",
    )
    print(f"Добавлено: {name.strip()} -> {path}")


if __name__ == "__main__":
    main()
