"""Диалоги Windows для добавления и редактирования плиток.

Tkinter запускается в отдельном потоке, чтобы 3DoF-сцена не замирала,
пока открыт выбор файла. Окно-владелец ставится на монитор очков,
поэтому и диалог появляется там же.
"""

import os
import threading


class DialogWorker(threading.Thread):
    """kind: "add" | "edit". Результат — dict(name, target) или None."""

    def __init__(self, kind, entry=None, screen_pos=(0, 0), screen_size=(1920, 1080)):
        super().__init__(daemon=True)
        self.kind = kind
        self.entry = entry or {}
        self.pos = screen_pos
        self.size = screen_size
        self.result = None
        self.error = None
        self.done = False

    def run(self):
        try:
            if self.kind == "pick":
                self.result = self._pick()
            else:
                self.result = self._add() if self.kind == "add" else self._edit()
        except Exception as e:  # диалог не должен ронять приложение
            self.error = e
        finally:
            self.done = True

    def _pick(self):
        """Только выбор файла; имя спросим уже в сцене."""
        from tkinter import filedialog

        root = self._root()
        try:
            path = filedialog.askopenfilename(
                parent=root,
                title="Приложение для плитки",
                filetypes=[
                    ("Программы и ярлыки", "*.exe *.lnk *.bat *.cmd *.url"),
                    ("Все файлы", "*.*"),
                ],
            )
            return {"path": os.path.normpath(path)} if path else None
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    # --- вспомогательное ---
    def _center(self, win_w, win_h):
        x = self.pos[0] + max(0, (self.size[0] - win_w) // 2)
        y = self.pos[1] + max(0, (self.size[1] - win_h) // 2)
        return x, y

    def _root(self):
        import tkinter as tk

        root = tk.Tk()
        root.overrideredirect(True)
        cx = self.pos[0] + self.size[0] // 2
        cy = self.pos[1] + self.size[1] // 2
        root.geometry(f"1x1+{cx}+{cy}")
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.0)
        except Exception:
            pass
        root.update_idletasks()
        return root

    # --- сценарии ---
    def _add(self):
        from tkinter import filedialog, simpledialog

        root = self._root()
        try:
            path = filedialog.askopenfilename(
                parent=root,
                title="Приложение для плитки",
                filetypes=[
                    ("Программы и ярлыки", "*.exe *.lnk *.bat *.cmd *.url"),
                    ("Все файлы", "*.*"),
                ],
            )
            if not path:
                return None
            path = os.path.normpath(path)
            default = os.path.splitext(os.path.basename(path))[0]
            name = simpledialog.askstring(
                "Новая плитка", "Название на плитке:",
                initialvalue=default, parent=root,
            )
            if not name or not name.strip():
                return None
            return {"name": name.strip(), "target": path}
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def _edit(self):
        import tkinter as tk
        from tkinter import filedialog

        root = self._root()
        try:
            win = tk.Toplevel(root)
            win.title("Плитка")
            win.attributes("-topmost", True)
            win.resizable(False, False)
            wdt, hgt = 580, 200
            x, y = self._center(wdt, hgt)
            win.geometry(f"{wdt}x{hgt}+{x}+{y}")

            name_var = tk.StringVar(value=self.entry.get("name", ""))
            target_var = tk.StringVar(value=self.entry.get("target", ""))

            tk.Label(win, text="Название").place(x=16, y=12)
            tk.Entry(win, textvariable=name_var, width=58).place(x=16, y=36)
            tk.Label(win, text="Путь, ярлык или URL").place(x=16, y=76)
            tk.Entry(win, textvariable=target_var, width=48).place(x=16, y=100)

            def browse():
                p = filedialog.askopenfilename(
                    parent=win, title="Выберите приложение",
                    filetypes=[
                        ("Программы и ярлыки", "*.exe *.lnk *.bat *.cmd *.url"),
                        ("Все файлы", "*.*"),
                    ],
                )
                if p:
                    target_var.set(os.path.normpath(p))

            tk.Button(win, text="…", command=browse, width=3).place(x=520, y=98)

            res = {}

            def ok():
                n = name_var.get().strip()
                t = target_var.get().strip()
                if n and t:
                    res["name"] = n
                    res["target"] = t
                win.destroy()

            tk.Button(win, text="Сохранить", command=ok, width=16).place(x=16, y=146)
            tk.Button(win, text="Отмена", command=win.destroy, width=12).place(x=180, y=146)

            win.grab_set()
            win.focus_force()
            root.wait_window(win)
            return res or None
        finally:
            try:
                root.destroy()
            except Exception:
                pass
