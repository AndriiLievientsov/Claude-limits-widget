"""Плавающий виджет лимитов Claude (Windows/macOS/Linux). Только стандартная библиотека.

Левая кнопка: перетащить; короткий клик переключает «через сколько» и «во сколько» сброс.
Правая кнопка: меню (источник, вид, размер, тема, компактный режим и т. д.).
"""
import json
import math
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import limits_core as core

CONFIG = Path.home() / ".claude-limits-widget.json"
DEFAULTS = {
    "mode": "file", "x": 40, "y": 40, "alpha": 0.92, "topmost": True, "live_ok": False,
    "hidden": [], "shown_extra": [], "show_breakdown": True,
    "view": "bars", "size": "M", "theme": "auto", "accent": "Зелёный",
    "compact": False, "pulse": True, "snap": True, "ghost": False,
    "reset_abs": False, "rounded": False, "auto_login": True, "pace": True,
    "history": True, "notify": True, "show_session": True, "taskbar": False,
    "show_history": True, "show_models": True, "strip_color": "level", "strip_view": "bars",
}

PALETTES = {
    "dark": {"bg": "#1f1f1f", "border": "#3a3a3a", "track": "#363636", "fg": "#ececec", "dim": "#9a9a9a"},
    "light": {"bg": "#f7f7f7", "border": "#cfcfcf", "track": "#e0e0e0", "fg": "#1b1b1b", "dim": "#6a6a6a"},
}
ACCENTS = {"Зелёный": "#30a46c", "Синий": "#3b82f6", "Фиолетовый": "#8b5cf6", "Бирюзовый": "#14b8a6"}
SIZES = {"S": 0.85, "M": 1.0, "L": 1.25}
KEYCOLOR = "#010203"  # прозрачный цвет для скруглённых углов (только Windows)
STALE_SECONDS = 300
AUTO_LOGIN_COOLDOWN, AUTO_LOGIN_MAX_FAILS = 1800, 3
FILE_POLL_MS, LIVE_POLL_MS, REDRAW_MS, PULSE_MS = 5_000, 120_000, 30_000, 700
GHOST_ALPHA = 0.35
STRIP_W, SYMBOL_W = 206, 42  # ширина на панели задач: две строки и свёрнутый символ
CLAUDE_COLOR = "#d97757"
# На панели задач фон прозрачный, поэтому цвета и ключ прозрачности берём под тему самой панели:
# края букв сглаживаются к цвету ключа, и он должен быть близок к фону.
STRIP_PALETTES = {
    "dark": {"bg": KEYCOLOR, "track": "#4a4a4a", "fg": "#ffffff", "dim": "#d0d0d0"},
    "light": {"bg": "#f3f2f1", "track": "#c4c4c4", "fg": "#1b1b1b", "dim": "#4a4a4a"},
}
STRIP_COLORS = {"Белый": "#ffffff", "Серый": "#a8a8a8", "Чёрный": "#1b1b1b", **ACCENTS}
TOAST_MS = 10_000
HISTORY_CHARTS = {"five_hour": ("5 часов · за сутки", 86400), "seven_day": ("Неделя · за 7 дней", 7 * 86400)}
HISTORY_SPAN = 7 * 86400
MODELS_EVERY = 600  # как часто пересчитывать доли моделей по логам, с
RED, AMBER = "#e5484d", "#f5a524"


def load_config() -> dict:
    try:
        cfg = {**DEFAULTS, **json.loads(CONFIG.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        cfg = dict(DEFAULTS)
    if cfg["mode"] not in ("file", "live"):
        cfg["mode"] = "file"
    if cfg["view"] not in ("bars", "rings"):
        cfg["view"] = "bars"
    if cfg["size"] not in SIZES:
        cfg["size"] = "M"
    if cfg["theme"] not in ("auto", "dark", "light"):
        cfg["theme"] = "auto"
    if cfg["accent"] not in ACCENTS:
        cfg["accent"] = "Зелёный"
    if cfg["strip_color"] not in STRIP_COLORS:
        cfg["strip_color"] = "level"
    if cfg["strip_view"] not in ("bars", "blocks"):
        cfg["strip_view"] = "bars"
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def enable_dpi_awareness() -> None:
    """Без этого на экранах с масштабом выше 100% Windows растягивает окно и оно мылится."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def system_theme(value: str = "AppsUseLightTheme") -> str:
    """«light» или «dark» по настройке Windows; где её нет, тёмная. У панели задач своя: SystemUsesLightTheme."""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return "light" if winreg.QueryValueEx(key, value)[0] else "dark"
    except Exception:
        return "dark"


RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "ClaudeLimitsWidget"


def autostart_command() -> str:
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")  # без окна консоли
    return f'"{windowless if windowless.exists() else exe}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    """Записан ли в автозапуск именно этот экземпляр (после переноса папки галочка снимется)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, RUN_NAME)[0] == autostart_command()
    except (ImportError, OSError):
        return False


def set_autostart(on: bool) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def monitor_rects() -> list:
    """Рабочие области всех мониторов [(left, top, right, bottom)] в пикселях экрана; вне Windows пусто."""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        rects: list = []
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)

        def callback(hmon, _hdc, _rect, _lparam):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if ctypes.windll.user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
                r = info.rcWork
                rects.append((r.left, r.top, r.right, r.bottom))
            return 1

        ctypes.windll.user32.EnumDisplayMonitors(None, None, proc_type(callback), 0)
        return rects
    except Exception:
        return []


def _user32():
    """Свой экземпляр user32 с типами: без них 64-битные дескрипторы окон обрезаются."""
    import ctypes
    from ctypes import wintypes as wt
    u = ctypes.WinDLL("user32")
    u.FindWindowW.restype, u.FindWindowW.argtypes = wt.HWND, [wt.LPCWSTR, wt.LPCWSTR]
    u.FindWindowExW.restype, u.FindWindowExW.argtypes = wt.HWND, [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
    u.GetAncestor.restype, u.GetAncestor.argtypes = wt.HWND, [wt.HWND, wt.UINT]
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.GetWindowLongPtrW.restype, u.GetWindowLongPtrW.argtypes = ctypes.c_ssize_t, [wt.HWND, ctypes.c_int]
    u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    u.SetWindowPos.argtypes = [wt.HWND, wt.HWND] + [ctypes.c_int] * 4 + [wt.UINT]
    return u


def taskbar_centered() -> bool:
    """Значки панели по центру (Windows 11, если не выбрано «слева»)."""
    if sys.getwindowsversion().build < 22000:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced") as key:
            return winreg.QueryValueEx(key, "TaskbarAl")[0] != 0
    except OSError:
        return True


def taskbar_info():
    """Основная панель задач: (hwnd, (left, top, right, bottom), левый край трея, видна ли, правый край значков).

    None, если панели нет.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u, r = _user32(), wintypes.RECT()
        bar = u.FindWindowW("Shell_TrayWnd", None)
        if not bar or not u.GetWindowRect(bar, ctypes.byref(r)):
            return None
        rect = (r.left, r.top, r.right, r.bottom)
        tray = u.FindWindowExW(bar, None, "TrayNotifyWnd", None)
        tray_left = r.left if tray and u.GetWindowRect(tray, ctypes.byref(r)) else rect[2]
        # Ряд значков стоит по центру, поэтому его правый край зеркален левому краю «Пуска».
        # shortcut: при значках слева край неизвестен (0, не сворачиваемся); понадобится — брать из UI Automation
        start = u.FindWindowExW(bar, None, "Start", None)
        centered = start and taskbar_centered() and u.GetWindowRect(start, ctypes.byref(r))
        icons_right = rect[0] + rect[2] - r.left if centered else 0
        # под полноэкранным окном Windows снимает с панели WS_EX_TOPMOST
        return bar, rect, tray_left, bool(u.GetWindowLongPtrW(bar, -20) & 0x8), icons_right
    except Exception:
        return None


def attach_to_taskbar(win_id: int, bar, visible: bool = True) -> None:
    """Делает панель владельцем окна, чтобы она его не перекрывала; bar=None отвязывает."""
    try:
        u = _user32()
        hwnd = u.GetAncestor(win_id, 2)
        u.SetWindowLongPtrW(hwnd, -8, bar)
        u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x13 | (0x40 if visible else 0x80))  # без сдвига и фокуса
    except Exception:
        pass


def pick_monitor(rects: list, cx: int, cy: int) -> tuple:
    """Монитор, на котором лежит точка; если ни на одном, то ближайший."""
    for r in rects:
        if r[0] <= cx < r[2] and r[1] <= cy < r[3]:
            return r

    def dist(r) -> int:
        dx = max(r[0] - cx, 0, cx - r[2] + 1)
        dy = max(r[1] - cy, 0, cy - r[3] + 1)
        return dx * dx + dy * dy

    return min(rects, key=dist)


def snap_position(x: int, y: int, w: int, h: int, rect: tuple, margin: int, thresh: int) -> tuple:
    """Прижимает окно к краю прямоугольника монитора, если оно ближе thresh пикселей."""
    left, top, right, bottom = rect
    if x - left < thresh:
        x = left + margin
    elif right - (x + w) < thresh:
        x = right - w - margin
    if y - top < thresh:
        y = top + margin
    elif bottom - (y + h) < thresh:
        y = bottom - h - margin
    return x, y


def clamp_into(x: int, y: int, w: int, h: int, rects: list) -> tuple:
    """Оставляет окно где есть, если его центр на каком-то мониторе; иначе переносит на ближайший."""
    cx, cy = x + w // 2, y + h // 2
    for r in rects:
        if r[0] <= cx < r[2] and r[1] <= cy < r[3]:
            return x, y
    r = pick_monitor(rects, cx, cy)
    return min(max(x, r[0]), max(r[2] - w, r[0])), min(max(y, r[1]), max(r[3] - h, r[1]))


class Widget:
    def __init__(self) -> None:
        enable_dpi_awareness()
        self.cfg = load_config()
        self.data = core.Data(error="Загрузка…")
        self.results: "queue.Queue[core.Data]" = queue.Queue()
        self.busy = False
        self.next_live_at = 0.0
        self.backoff = 0
        self.hovering = False
        self.menu_open = False
        self.pulse_on = False
        self._collapse_job = None
        self._press = None
        self._moved = False
        self._vars: dict = {}
        self._buttons: list = []  # (x1, y1, x2, y2, действие) кнопок, нарисованных на холсте
        self.login_busy = False
        self.login_msg = ""
        self.login_msg_at = 0.0
        self.login_fails = 0
        self.last_login_try = 0.0
        self.login_results: "queue.Queue[tuple]" = queue.Queue()
        self.last_hist = None  # последняя записанная строка истории
        self.hist = core.read_history(since=time.time() - HISTORY_SPAN)  # замеры для графика
        self.models: list = []  # доли моделей в Claude Code (Share)
        self.model_results: "queue.Queue[list]" = queue.Queue()
        self.next_models_at = 0.0
        self.alert_state: dict = {}  # что уже сообщили по каждому окну
        self.toast = None
        self._filter_vars: dict = {}
        self.bar = None  # taskbar_info(), пока виджет живёт на панели задач
        self.expanded = False  # на панели задач: раскрыт ли большой вид
        self.crowded = False  # значки панели дошли до строк: вместо них один символ
        self._docked_at = None
        self._chrome = None  # ключ прозрачности полосы, под который настроено окно; None — обычное окно
        self.catcher = None  # почти невидимое окно под полосой: сквозь прозрачные места клики проваливаются
        self.theme_name = "dark"
        self.pal = PALETTES["dark"]

        self.root = tk.Tk()
        self.root.title("Лимиты Claude")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        self.dpi = max(self.root.winfo_fpixels("1i") / 96.0, 0.5)
        self.k = self.dpi

        self.canvas = tk.Canvas(self.root, width=10, height=10, highlightthickness=0, bd=0)
        self.canvas.pack(padx=1, pady=1)
        self._bind_mouse(self.canvas)

        self._build_menu()
        self._resolve_theme()
        self._apply_chrome()
        self._apply_alpha()
        self.render()
        self.root.update_idletasks()
        self._place()
        self._dock()
        self.refresh()
        self._refresh_models()
        self.root.after(200, self._poll_results)
        self.root.after(REDRAW_MS, self._redraw_loop)
        self.root.after(FILE_POLL_MS, self._auto_refresh)
        self.root.after(PULSE_MS, self._pulse_loop)

    def _bind_mouse(self, widget) -> None:
        widget.bind("<ButtonPress-1>", self._press_start)
        widget.bind("<B1-Motion>", self._drag_move)
        widget.bind("<ButtonRelease-1>", self._press_end)
        widget.bind("<Enter>", self._enter)
        widget.bind("<Leave>", self._leave)
        for ev in ("<Button-3>", "<Control-Button-1>"):
            widget.bind(ev, self._menu)

    # ---------- размеры и шрифты ----------
    def px(self, n: float) -> int:
        return max(1, int(round(n * self.k)))

    def font(self, pt: float, bold: bool = False):
        size = max(6, int(round(pt * SIZES[self.cfg["size"]])))
        return ("Segoe UI", size, "bold") if bold else ("Segoe UI", size)

    # ---------- меню ----------
    def _radio_menu(self, parent, title, key, options, command=None) -> None:
        var = tk.StringVar(value=self._radio_value(key))
        self._vars[key] = var
        sub = tk.Menu(parent, tearoff=0)
        for label, value in options:
            sub.add_radiobutton(label=label, value=value, variable=var,
                                command=command or (lambda k=key: self._radio_changed(k)))
        parent.add_cascade(label=title, menu=sub)

    def _radio_value(self, key: str) -> str:
        if key == "alpha":
            return str(round(float(self.cfg["alpha"]) * 100))
        return str(self.cfg[key])

    def _check(self, parent, label: str, key: str) -> None:
        var = tk.BooleanVar(value=bool(self.cfg[key]))
        self._vars[key] = var
        parent.add_checkbutton(label=label, variable=var, command=lambda k=key: self._toggled(k))

    def _build_menu(self) -> None:
        m = self.menu = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Обновить сейчас", command=self.refresh)
        m.add_command(label="Обновить вход (запустит claude)", command=lambda: self.start_login(manual=True))
        self._radio_menu(m, "Источник данных", "mode",
                         [("Из файла (безопасно)", "file"), ("Live (токен Claude Code)", "live")],
                         self._mode_changed)
        self._radio_menu(m, "Вид", "view", [("Шкалы", "bars"), ("Кольца", "rings")])
        self._radio_menu(m, "Размер", "size", [("Мелкий", "S"), ("Средний", "M"), ("Крупный", "L")])
        self._radio_menu(m, "Тема", "theme",
                         [("Авто (как в Windows)", "auto"), ("Тёмная", "dark"), ("Светлая", "light")])
        self._radio_menu(m, "Цвет шкал", "accent", [(n, n) for n in ACCENTS])
        if sys.platform == "win32":
            self._radio_menu(m, "Вид на панели задач", "strip_view", [("Шкалы", "bars"), ("Сегменты", "blocks")])
            self._radio_menu(m, "Цвет на панели задач", "strip_color",
                             [("По уровню расхода", "level")] + [(n, n) for n in STRIP_COLORS])
        self._radio_menu(m, "Прозрачность", "alpha",
                         [("100%", "100"), ("90%", "90"), ("75%", "75"), ("60%", "60")])
        m.add_separator()
        self._check(m, "Компактный режим (разворачивается при наведении)", "compact")
        self._check(m, "Время сброса: точное («в 14:40»)", "reset_abs")
        self._check(m, "Неделя по продуктам", "show_breakdown")
        self._check(m, "График истории", "show_history")
        self._check(m, "Модели в Claude Code за 7 дней", "show_models")
        self._check(m, "Карточка сессии Claude Code", "show_session")
        self._check(m, "Темп и прогноз исчерпания", "pace")
        self._check(m, "Пульсация при 90% и выше", "pulse")
        self._check(m, "Уведомлять о 80/90% и сбросе", "notify")
        self._check(m, "Писать историю замеров", "history")
        self._check(m, "Автоматически обновлять вход в Live", "auto_login")
        m.add_separator()
        if sys.platform == "win32":
            self._check(m, "Панель задач (две строки у часов)", "taskbar")
            self.autostart_var = tk.BooleanVar(value=autostart_enabled())  # хранится в реестре, не в конфиге
            m.add_checkbutton(label="Запускать вместе с Windows", variable=self.autostart_var,
                              command=self._autostart_toggled)
        self._check(m, "Поверх всех окон", "topmost")
        self._check(m, "Прилипать к краям экрана", "snap")
        self._check(m, "Бледнеть, когда мышь не рядом", "ghost")
        self._check(m, "Скруглённые углы (экспериментально)", "rounded")
        m.add_separator()
        self.filter_menu = tk.Menu(m, tearoff=0)
        m.add_cascade(label="Показывать лимиты", menu=self.filter_menu)
        m.add_command(label="Сырой ответ…", command=self.show_raw)
        m.add_separator()
        m.add_command(label="Выход", command=self.root.destroy)

    def _menu(self, e) -> None:
        self._rebuild_filter_menu()
        self.menu_open = True
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()
            self.menu_open = False

    def _rebuild_filter_menu(self) -> None:
        self.filter_menu.delete(0, "end")
        self._filter_vars = {}
        if not self.data.windows:
            self.filter_menu.add_command(label="(нет данных)", state="disabled")
            return
        for w in self.data.windows:
            var = tk.BooleanVar(value=self._is_visible(w.kind))
            self._filter_vars[w.kind] = var
            self.filter_menu.add_checkbutton(label=core.label_for(w.kind), variable=var,
                                             command=self._filter_changed)

    def _is_visible(self, kind: str) -> bool:
        if kind in core.KNOWN:
            return kind not in self.cfg["hidden"]
        return kind in self.cfg["shown_extra"]  # незнакомые окна скрыты, пока не включишь

    def _filter_changed(self) -> None:
        self.cfg["hidden"] = [k for k, v in self._filter_vars.items() if k in core.KNOWN and not v.get()]
        self.cfg["shown_extra"] = [k for k, v in self._filter_vars.items() if k not in core.KNOWN and v.get()]
        save_config(self.cfg)
        self.render()

    def _toggled(self, key: str) -> None:
        self.cfg[key] = bool(self._vars[key].get())
        save_config(self.cfg)
        if key == "topmost":
            self.root.attributes("-topmost", self.cfg["topmost"] or self.bar is not None)
        elif key == "taskbar":
            self._taskbar_toggled()
        elif key == "show_models":
            self._refresh_models()
        elif key == "rounded":
            self._apply_chrome()
        elif key == "ghost":
            self._apply_alpha()
        self.render()

    def _autostart_toggled(self) -> None:
        try:
            set_autostart(self.autostart_var.get())
        except OSError as exc:
            messagebox.showerror("Автозапуск", f"Не удалось изменить автозапуск: {exc}")
        self.autostart_var.set(autostart_enabled())

    def _radio_changed(self, key: str) -> None:
        value = self._vars[key].get()
        self.cfg[key] = int(value) / 100 if key == "alpha" else value
        save_config(self.cfg)
        if key == "theme":
            self._resolve_theme()
            self._apply_chrome()
        elif key == "alpha":
            self._apply_alpha()
        self.render()

    def show_raw(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Сырой ответ (токен не включён)")
        win.attributes("-topmost", True)
        text = tk.Text(win, width=70, height=24, font=("Consolas", 9), wrap="none")
        text.pack(fill="both", expand=True)
        body = json.dumps(self.data.raw, indent=2, ensure_ascii=False) if self.data.raw is not None \
            else "Данных пока нет."
        text.insert("1.0", body)

        def copy() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(body)

        tk.Button(win, text="Копировать", command=copy).pack(pady=4)

    # ---------- окно ----------
    def _resolve_theme(self) -> bool:
        name = system_theme() if self.cfg["theme"] == "auto" else self.cfg["theme"]
        changed = name != self.theme_name
        self.theme_name, self.pal = name, PALETTES.get(name, PALETTES["dark"])
        return changed

    def _apply_chrome(self) -> None:
        pal = self.pal
        if self._chrome or self.cfg["rounded"]:
            key = self._chrome or KEYCOLOR
            self.root.configure(bg=key)
            self.canvas.configure(bg=key)
            self.canvas.pack_configure(padx=0, pady=0)
            try:
                self.root.attributes("-transparentcolor", key)
            except tk.TclError:
                pass  # не Windows: углы остаются прямыми
        else:
            try:
                self.root.attributes("-transparentcolor", "")
            except tk.TclError:
                pass
            self.root.configure(bg=pal["border"])
            self.canvas.configure(bg=pal["bg"])
            self.canvas.pack_configure(padx=1, pady=1)

    def _apply_alpha(self) -> None:
        alpha = float(self.cfg["alpha"])
        if self.cfg["ghost"] and not self.hovering:
            alpha = min(alpha, GHOST_ALPHA)
        try:
            self.root.attributes("-alpha", alpha)
        except tk.TclError:
            pass

    def _monitors(self) -> list:
        rects = monitor_rects()
        return rects or [(0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())]

    def _place(self) -> None:
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x, y = clamp_into(int(self.cfg["x"]), int(self.cfg["y"]), w, h, self._monitors())
        self.root.geometry(f"+{x}+{y}")

    def _dock(self) -> None:
        """Держит окно у трея (или раскрытым над панелью); зовётся часто, двигает только при изменениях."""
        info = taskbar_info() if self.cfg["taskbar"] else None
        if info is None:  # Проводник перезапускается: остаёмся где были
            return
        bar, (_left, top, right, bottom), tray_left, visible, icons_right = info
        old = (self.bar[1], self.crowded) if self.bar else None
        self.bar, self.crowded = info, icons_right > tray_left - (STRIP_W + 8) * self.dpi
        if old != (info[1], self.crowded):
            self.render()
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        if self.expanded:
            x, y = right - w - self.px(8), top - h - self.px(8)
        else:
            x, y = tray_left - w - self.px(4), top + (bottom - top - h) // 2
        if (bar, x, y, w, h, visible) != self._docked_at:
            self._docked_at = (bar, x, y, w, h, visible)
            if self.catcher is None:
                self.catcher = tk.Toplevel(self.root)
                self.catcher.overrideredirect(True)
                self.catcher.attributes("-alpha", 0.01)
                self._bind_mouse(self.catcher)
            self.catcher.geometry(f"{w}x{h}+{x}+{y}")
            self.catcher.update_idletasks()
            attach_to_taskbar(self.catcher.winfo_id(), bar, visible and not self.expanded)
            self.root.geometry(f"+{x}+{y}")
            self.root.update_idletasks()  # иначе SetWindowPos ниже отменит ещё не применённый сдвиг
            attach_to_taskbar(self.root.winfo_id(), bar, visible)

    def _taskbar_toggled(self) -> None:
        self.expanded = False
        if self.cfg["taskbar"]:
            self._dock()
            return
        self.bar = self._docked_at = None
        if self.catcher is not None:
            self.catcher.destroy()
            self.catcher = None
        attach_to_taskbar(self.root.winfo_id(), None)
        self.root.attributes("-topmost", self.cfg["topmost"])
        self.render()
        self.root.update_idletasks()
        self._place()

    def _snap(self) -> tuple:
        """Прилипает к краям того монитора, на котором стоит окно. Возвращает итоговые (x, y)."""
        x, y = self.root.winfo_x(), self.root.winfo_y()
        if not self.cfg["snap"]:
            return x, y
        self.root.update_idletasks()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        rect = pick_monitor(self._monitors(), x + w // 2, y + h // 2)
        nx, ny = snap_position(x, y, w, h, rect, self.px(8), self.px(22))
        if (nx, ny) != (x, y):
            self.root.geometry(f"+{nx}+{ny}")
        return nx, ny

    def _press_start(self, e) -> None:
        self._press = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y())
        self._moved = False

    def _drag_move(self, e) -> None:
        if not self._press or self.bar:
            return
        px0, py0, wx, wy = self._press
        dx, dy = e.x_root - px0, e.y_root - py0
        if abs(dx) > 3 or abs(dy) > 3:
            self._moved = True
        if self._moved:
            self.root.geometry(f"+{wx + dx}+{wy + dy}")

    def _press_end(self, _e) -> None:
        if self._moved:
            self.cfg["x"], self.cfg["y"] = self._snap()
            save_config(self.cfg)
        elif self._hit_button(_e) is not None:
            self._hit_button(_e)()
        elif self.bar:
            self.expanded = not self.expanded
            self.render()
            self._dock()
        else:  # короткий клик: «через сколько» ↔ «во сколько»
            self.cfg["reset_abs"] = not self.cfg["reset_abs"]
            if "reset_abs" in self._vars:
                self._vars["reset_abs"].set(self.cfg["reset_abs"])
            save_config(self.cfg)
            self.render()
        self._press = None

    def _hit_button(self, e):
        x, y = getattr(e, "x", -1), getattr(e, "y", -1)
        for x1, y1, x2, y2, action in self._buttons:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return action
        return None

    def _enter(self, _e) -> None:
        if self._collapse_job is not None:
            self.root.after_cancel(self._collapse_job)
            self._collapse_job = None
        if not self.hovering:
            self.hovering = True
            self._apply_alpha()
            if self.cfg["compact"]:
                self.render()

    def _leave(self, _e) -> None:
        if self._collapse_job is None:
            self._collapse_job = self.root.after(500, self._collapse)

    def _collapse(self) -> None:
        self._collapse_job = None
        if self.menu_open:
            self._collapse_job = self.root.after(500, self._collapse)
            return
        self.hovering = False
        self._apply_alpha()
        if self.cfg["compact"]:
            self.render()

    # ---------- данные ----------
    def _mode_changed(self) -> None:
        mode = self._vars["mode"].get()
        if mode == "live" and not self.cfg["live_ok"]:
            ok = messagebox.askokcancel(
                "Режим Live",
                "Виджет будет сам обращаться к недокументированному адресу Anthropic, "
                "используя твой токен входа Claude Code из файла .credentials.json.\n\n"
                "Это неофициальный способ: он может нарушать условия использования, "
                "перестать работать или получать ошибки 429. Токен никуда, кроме api.anthropic.com, "
                "не отправляется.\n\nВключить?")
            if not ok:
                self._vars["mode"].set("file")
                return
            self.cfg["live_ok"] = True
        self.cfg["mode"] = mode
        save_config(self.cfg)
        self.backoff = 0
        self.next_live_at = 0.0
        self.refresh()

    def refresh(self) -> None:
        if self.busy:
            return
        self.busy = True
        mode = self.cfg["mode"]

        def work() -> None:
            try:
                res = core.fetch_live() if mode == "live" else core.read_snapshot()
            except Exception as exc:  # виджет не должен падать
                res = core.Data(error=f"Ошибка: {exc}")
            self.results.put(res)

        threading.Thread(target=work, daemon=True).start()

    def _refresh_models(self) -> None:
        if not self.cfg["show_models"] or time.time() < self.next_models_at:
            return
        self.next_models_at = time.time() + MODELS_EVERY

        def work() -> None:
            try:
                self.model_results.put(core.read_model_shares())
            except Exception:  # нет логов или прав: полоски просто не будет
                pass

        threading.Thread(target=work, daemon=True).start()

    def _poll_results(self) -> None:
        try:
            while True:
                res = self.results.get_nowait()
                self.busy = False
                if self.cfg["mode"] == "live":
                    if res.error and res.error.startswith("429"):
                        self.backoff = min(self.backoff + 1, 4)
                    elif not res.error:
                        self.backoff = 0
                    self.next_live_at = time.time() + LIVE_POLL_MS / 1000 * (2 ** self.backoff)
                self._record_history(res)
                if not res.error:
                    self._check_alerts(res)
                # при ошибке оставляем прошлые цифры, но показываем причину
                if res.error and self.data.windows:
                    res = core.Data(self.data.windows, self.data.context_percent,
                                    self.data.updated_at, res.error, self.data.raw, self.data.breakdown,
                                    res.auth_error, self.data.sessions)
                self.data = res
                self._maybe_auto_login()
                self.render()
        except queue.Empty:
            pass
        try:
            while True:
                self._login_done(*self.login_results.get_nowait())
        except queue.Empty:
            pass
        try:
            self.models = self.model_results.get_nowait()
            self.render()
        except queue.Empty:
            pass
        self._dock()
        self.root.after(200, self._poll_results)

    def _record_history(self, res) -> None:
        if not self.cfg["history"]:
            return
        rec = core.history_record(res)
        if core.should_record(rec, self.last_hist):
            err = core.append_history(rec)
            if err is None:
                self.last_hist = rec
                self.hist = [r for r in self.hist if r["t"] >= rec["t"] - HISTORY_SPAN] + [rec]

    def _check_alerts(self, res) -> None:
        windows = [w for w in res.windows if self._is_visible(w.kind)]
        msgs, self.alert_state = core.check_alerts(windows, self.alert_state)
        if msgs and self.cfg["notify"]:
            self.show_toast(msgs)

    def show_toast(self, lines: list) -> None:
        """Маленькое окно рядом с виджетом; закрывается само или по клику."""
        self._close_toast()
        pal, px = self.pal, self.px
        t = self.toast = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg=AMBER)
        label = tk.Label(t, text="\n".join(lines), justify="left", bg=pal["bg"], fg=pal["fg"],
                         font=self.font(9, True), padx=px(10), pady=px(8), wraplength=px(250))
        label.pack(padx=1, pady=1)
        for widget in (t, label):
            widget.bind("<Button-1>", lambda _e: self._close_toast())
        t.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        th, gap = t.winfo_reqheight(), px(6)
        rect = pick_monitor(self._monitors(), x + self.root.winfo_width() // 2, y)
        ty = y + self.root.winfo_height() + gap
        if ty + th > rect[3]:
            ty = max(y - th - gap, rect[1])
        t.geometry(f"+{x}+{ty}")
        try:
            self.root.bell()
        except tk.TclError:
            pass
        t.after(TOAST_MS, lambda tw=t: self._close_toast(tw))

    def _close_toast(self, only=None) -> None:
        if self.toast is None or (only is not None and only is not self.toast):
            return
        try:
            self.toast.destroy()
        except tk.TclError:
            pass
        self.toast = None

    # ---------- обновление входа ----------
    def _maybe_auto_login(self) -> None:
        if (self.cfg["mode"] == "live" and self.cfg["auto_login"] and self.data.auth_error
                and not self.login_busy and self.login_fails < AUTO_LOGIN_MAX_FAILS
                and time.time() - self.last_login_try > AUTO_LOGIN_COOLDOWN):
            self.start_login(manual=False)

    def start_login(self, manual: bool = False) -> None:
        if self.login_busy:
            return
        self.login_busy = True
        self.last_login_try = time.time()
        if manual:
            self.login_fails = 0
        self._set_login_msg("Обновляю вход…")
        self.render()

        def work() -> None:
            try:
                result = core.refresh_login()
            except Exception as exc:
                result = (False, f"Ошибка: {exc}")
            self.login_results.put(result)

        threading.Thread(target=work, daemon=True).start()

    def _login_done(self, ok: bool, message: str) -> None:
        self.login_busy = False
        self._set_login_msg(message)
        if ok:
            self.login_fails = 0
            self.backoff = 0
            self.next_live_at = 0.0
            self.refresh()
        else:
            self.login_fails += 1
        self.render()

    def _set_login_msg(self, text: str) -> None:
        self.login_msg, self.login_msg_at = text, time.time()

    def _auto_refresh(self) -> None:
        if self.cfg["mode"] == "file" or time.time() >= self.next_live_at:
            self.refresh()
        self._refresh_models()
        self.root.after(FILE_POLL_MS, self._auto_refresh)

    def _redraw_loop(self) -> None:
        if self._resolve_theme():
            self._apply_chrome()
        self.render()
        self.root.after(REDRAW_MS, self._redraw_loop)

    def _pulse_loop(self) -> None:
        self.pulse_on = not self.pulse_on
        if self.cfg["pulse"] and any(w.percent >= 90 for w in self._visible()):
            self.render()
        self.root.after(PULSE_MS, self._pulse_loop)

    # ---------- рисование ----------
    def _visible(self) -> list:
        return [w for w in self.data.windows if self._is_visible(w.kind)]

    def _is_stale(self, now: float) -> bool:
        d = self.data
        return bool(d.error) or (d.updated_at is not None and now - d.updated_at > STALE_SECONDS)

    def _tint(self, color: str) -> str:
        # на прозрачном фоне сильное приглушение делает текст нечитаемым
        return core.mix(color, self.pal["bg"], 0.25 if self._chrome else 0.5) if self._stale else color

    def _fill_color(self, w) -> str:
        col = core.color_for(max(w.percent, 0.0), w.severity, ACCENTS[self.cfg["accent"]])
        if self.cfg["pulse"] and self.pulse_on and w.percent >= 90:
            col = core.mix(col, "#ffffff", 0.35)
        return self._tint(col)

    def _reset_text(self, w, now: float) -> str:
        if self.cfg["reset_abs"]:
            return core.format_reset_abs(w.resets_at, now)
        return core.format_reset(w.resets_at, now)

    def _forecast_text(self, w, now: float) -> str:
        if not self.cfg["pace"] or w.percent >= 100:
            return ""
        at = core.forecast_exhaust(w, now)
        return f"При таком темпе кончится {core.format_reset_abs(at, now)}" if at else ""

    def _value_text(self, w) -> str:
        if w.limit_dollars is not None and w.used_dollars is not None:
            return f"${w.used_dollars:.0f} / ${w.limit_dollars:.0f}"
        return f"{max(w.percent, 0):.0f}%"

    def _pace(self, w, now: float):
        return core.pace_percent(w, now) if self.cfg["pace"] else None

    def _bar(self, x1, y, x2, height, pct, color, pace=None) -> None:
        c, pal = self.canvas, self.pal
        c.create_rectangle(x1, y, x2, y + height, fill=pal["track"], outline="")
        fill_w = (x2 - x1) * min(max(pct, 0), 100) / 100
        if fill_w > 0:
            c.create_rectangle(x1, y, x1 + fill_w, y + height, fill=color, outline="")
        if height >= self.px(5):  # отметки 70% и 90%
            for t in (70, 90):
                tx = x1 + (x2 - x1) * t / 100
                c.create_line(tx, y, tx, y + height, fill=pal["bg"])
        if pace is not None:  # где была бы шкала при ровном расходе
            tx = x1 + (x2 - x1) * min(max(pace, 0), 100) / 100
            c.create_line(tx, y - self.px(3), tx, y + height + self.px(3), fill=self._tint(pal["fg"]),
                          width=max(self.px(2), 1))

    def render(self) -> None:
        cfg, c = self.cfg, self.canvas
        now = time.time()
        strip = self.bar is not None and not self.expanded
        self.pal = pal = self._strip_palette() if strip else PALETTES[self.theme_name]
        chrome = pal["bg"] if strip else None
        if chrome != self._chrome:
            self._chrome = chrome
            self._apply_chrome()
        self.k = self.dpi * SIZES[cfg["size"]]
        self._stale = self._is_stale(now)
        px = self.px
        self._W, self._PAD = px(270), px(12)
        c.delete("all")
        self._buttons = []
        visible = self._visible()
        compact = cfg["compact"] and not self.hovering

        y = self._PAD
        if strip:
            self.k = self.dpi  # высоту диктует панель, размер S/M/L тут не действует
            self._W = px(SYMBOL_W if self.crowded else STRIP_W)
        elif compact:
            y = self._draw_compact(visible, y, now)
        else:
            y = self._draw_header(y)
            y = self._draw_rings(visible, y, now) if cfg["view"] == "rings" else self._draw_bars(visible, y, now)
            y = self._draw_history(visible, y, now)
            if cfg["show_breakdown"]:
                y = self._draw_shares(y, "Неделя по продуктам", self.data.breakdown, core.BREAKDOWN_COLORS)
            if cfg["show_models"]:
                y = self._draw_shares(y, "Модели в Code · за 7 дней (оценка)", self.models, core.MODEL_COLORS)
            y = self._draw_session(y, now) if self._has_session(now) else self._draw_context(y)
            y = self._draw_note(y, now)
        height = max(y + self._PAD // 2, px(40))
        if strip:
            height = self.bar[1][3] - self.bar[1][1] - px(6)
            self._draw_symbol(height) if self.crowded else self._draw_strip(height, now)
            c.configure(width=self._W, height=height)
            return

        # фон рисуем последним и опускаем под всё остальное
        if cfg["rounded"]:
            self._round_rect(0, 0, self._W - 1, height - 1, px(12), fill=pal["bg"], outline=pal["border"])
        else:
            c.create_rectangle(0, 0, self._W, height, fill=pal["bg"], outline="", tags="bgfill")
        c.tag_lower("bgfill") if not cfg["rounded"] else c.tag_lower("roundbg")
        c.configure(width=self._W, height=height)

    def _round_rect(self, x1, y1, x2, y2, r, **kw) -> None:
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        self.canvas.create_polygon(pts, smooth=True, tags="roundbg", **kw)

    def _freshness_color(self) -> str:
        if self.data.error:
            return RED
        return AMBER if self._stale else ACCENTS[self.cfg["accent"]]

    def _draw_header(self, y: int) -> int:
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        c.create_text(PAD, y, anchor="nw", text="Claude · лимиты", fill=pal["dim"], font=self.font(8, True))
        r = px(4)
        cx, cy = W - PAD - r, y + px(7)
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=self._freshness_color(), outline="")
        return y + px(22)

    def _draw_bars(self, visible, y: int, now: float) -> int:
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        for w in visible:
            col = self._fill_color(w)
            c.create_text(PAD, y, anchor="nw", text=core.label_for(w.kind),
                          fill=self._tint(pal["fg"]), font=self.font(9))
            right = self._value_text(w)
            reset = self._reset_text(w, now)
            if reset:
                right += f" · {reset}"
            c.create_text(W - PAD, y, anchor="ne", text=right, fill=col, font=self.font(9, True))
            self._bar(PAD, y + px(20), W - PAD, px(6), w.percent, col, self._pace(w, now))
            y += px(38)
            warn = self._forecast_text(w, now)
            if warn:
                c.create_text(PAD, y - px(10), anchor="nw", text=warn, fill=self._tint(AMBER), font=self.font(8))
                y += px(14)
        return y

    def _draw_rings(self, visible, y: int, now: float) -> int:
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        shown = visible[:4]
        if not shown:
            return y
        colw = (W - 2 * PAD) / len(shown)
        diam = int(min(px(78), colw - px(10)))
        thick = max(px(7), 3)
        for i, w in enumerate(shown):
            col = self._fill_color(w)
            cx = PAD + colw * (i + 0.5)
            x1, y1, x2, y2 = cx - diam / 2, y + thick, cx + diam / 2, y + thick + diam
            c.create_oval(x1, y1, x2, y2, outline=pal["track"], width=thick)
            extent = -min(max(w.percent, 0), 99.9) * 3.6
            if extent < 0:
                c.create_arc(x1, y1, x2, y2, start=90, extent=extent, style="arc", outline=col, width=thick)
            pace = self._pace(w, now)
            if pace is not None:  # метка ровного темпа поперёк кольца
                a = math.radians(90 - min(max(pace, 0), 100) * 3.6)
                rin, rout = diam / 2 - thick / 2 - px(1), diam / 2 + thick / 2 + px(1)
                cy = (y1 + y2) / 2
                c.create_line(cx + rin * math.cos(a), cy - rin * math.sin(a),
                              cx + rout * math.cos(a), cy - rout * math.sin(a),
                              fill=self._tint(pal["fg"]), width=max(px(2), 1))
            center = f"${w.used_dollars:.0f}" if w.used_dollars is not None and w.limit_dollars is not None \
                else f"{max(w.percent, 0):.0f}%"
            c.create_text(cx, (y1 + y2) / 2, text=center, fill=col, font=self.font(11, True))
            c.create_text(cx, y2 + thick + px(2), anchor="n", text=core.short_label(w.kind),
                          fill=self._tint(pal["fg"]), font=self.font(8))
            reset = self._reset_text(w, now)
            if reset:
                c.create_text(cx, y2 + thick + px(16), anchor="n", text=reset, fill=pal["dim"], font=self.font(8))
        return y + thick + diam + thick + px(34)

    def _draw_compact(self, visible, y: int, now: float) -> int:
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        shown = visible[:2]
        if not shown:
            c.create_text(PAD, y, anchor="nw", text="Лимиты: нет данных", fill=pal["dim"], font=self.font(8))
            return y + px(16)
        colw = (W - 2 * PAD) / len(shown)
        for i, w in enumerate(shown):
            col = self._fill_color(w)
            x1 = PAD + colw * i
            x2 = x1 + colw - (px(8) if i < len(shown) - 1 else 0)
            c.create_text(x1, y, anchor="nw", text=f"{core.short_label(w.kind)} {self._value_text(w)}",
                          fill=col, font=self.font(9, True))
            self._bar(x1, y + px(18), x2, px(4), w.percent, col)
        r = px(3)
        c.create_oval(W - PAD - r * 2, y + px(2), W - PAD, y + px(2) + r * 2,
                      fill=self._freshness_color(), outline="")
        return y + px(28)

    def _blocks(self, x: int, y: float, pct: float, color: str) -> None:
        """Пять косых сегментов: закрашенные — израсходовано (с округлением до 20%), остальные контуром.

        Первый загорается при любом видимом расходе, то есть от 1%.
        """
        px, filled = self.px, round(min(pct, 100) / 20) or int(round(pct) > 0)
        for i in range(5):
            left, h = x + i * px(12), px(3)
            self.canvas.create_polygon(left + px(3), y - h, left + px(12), y - h, left + px(9), y + h, left, y + h,
                                       fill=color if i < filled else "", outline=color)

    def _strip_palette(self) -> dict:
        pal = STRIP_PALETTES[system_theme("SystemUsesLightTheme")]
        color = STRIP_COLORS.get(self.cfg["strip_color"])
        if color is None:
            return pal
        return {**pal, "fg": color, "dim": color, "track": core.mix(color, pal["bg"], 0.7)}

    def _draw_symbol(self, height: int) -> None:
        """Лучистый символ Claude вместо строк, когда на панели тесно."""
        cx, cy, r = self._W / 2, height / 2, self.px(11)
        color = STRIP_COLORS.get(self.cfg["strip_color"], CLAUDE_COLOR)
        for i in range(12):
            a = math.radians(i * 30 + 8)
            k = 1 if i % 2 else 0.85
            self.canvas.create_line(cx, cy, cx + r * k * math.cos(a), cy + r * k * math.sin(a),
                                    fill=color, width=self.px(2), capstyle="round")

    def _draw_strip(self, height: int, now: float) -> None:
        """Две строки для панели задач: 5 часов и неделя. Без пульсации."""
        d, c, pal, px, W = self.data, self.canvas, self.pal, self.px, self._W
        one = STRIP_COLORS.get(self.cfg["strip_color"])  # один цвет на всё, None — по уровню расхода
        blocks = self.cfg["strip_view"] == "blocks"
        name = "Consolas" if blocks else "Segoe UI"
        font, bold = (name, 8), (name, 8, "bold")
        rows = [w for w in d.windows if w.kind in ("five_hour", "seven_day")]
        if not rows:
            text = "Нужен вход, нажми сюда" if d.auth_error else "Лимиты: нет данных"
            c.create_text(W / 2, height / 2, text=text, fill=AMBER if d.auth_error and not one else pal["dim"], font=font)
        for i, w in enumerate(rows):
            y = height * (2 * i + 1) / (2 * len(rows))
            col = self._tint(one or core.color_for(max(w.percent, 0), w.severity, ACCENTS[self.cfg["accent"]]))
            c.create_text(px(8), y, anchor="w", text=core.short_label(w.kind),
                          fill=RED if d.error and not one else self._tint(pal["fg"]), font=font)
            if blocks:
                self._blocks(px(35), y, w.percent, col)
            else:
                self._bar(px(36), y - px(2), px(92), px(4), w.percent, col)
            c.create_text(px(128), y, anchor="e", text=f"{max(w.percent, 0):.0f}%", fill=col, font=bold)
            c.create_text(W - px(8), y, anchor="e", text=self._reset_text(w, now), fill=self._tint(pal["dim"]), font=font)

    def _draw_history(self, visible, y: int, now: float) -> int:
        """Маленькие графики расхода рядом; высота поля — от 0 до 100%."""
        if not self.cfg["show_history"]:
            return y
        charts = []
        for w in visible:
            if w.kind in HISTORY_CHARTS:
                title, span = HISTORY_CHARTS[w.kind]
                lines = core.history_lines(self.hist, w.kind, now - span, now)
                if lines:
                    charts.append((title, lines))
        if not charts:
            return y
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        gap, height, top = px(12), px(26), y + px(10)
        width = (W - 2 * PAD - gap * (len(charts) - 1)) / len(charts)
        color = self._tint(ACCENTS[self.cfg["accent"]])
        for i, (title, lines) in enumerate(charts):
            x, bottom = PAD + i * (width + gap), top + height
            c.create_text(x, y - px(6), anchor="nw", text=title, fill=pal["dim"], font=self.font(8))
            c.create_rectangle(x, top, x + width, bottom, fill=core.mix(pal["track"], pal["bg"], 0.5), outline="")
            for line in lines:
                pts = [(x + t * width, bottom - pct / 100 * height) for t, pct in line]
                if pts[-1][0] - pts[0][0] < px(2):  # один замер или короткий отрезок: иначе его не видно
                    pts = [(pts[-1][0] - px(2), pts[-1][1]), pts[-1]]
                c.create_polygon((pts[0][0], bottom), *pts, (pts[-1][0], bottom), outline="",
                                 fill=core.mix(color, pal["bg"], 0.65))
                c.create_line(*pts, fill=color, width=max(px(1.5), 1))
        return y + px(48)

    def _draw_shares(self, y: int, title: str, shares: list, colors: dict) -> int:
        """Полоска из долей с подписью под ней."""
        c, pal, px, W, PAD = self.canvas, self.pal, self.px, self._W, self._PAD
        total = sum(max(r.percent, 0) for r in shares)
        if total <= 0:
            return y
        inner = W - 2 * PAD
        c.create_text(PAD, y - px(6), anchor="nw", text=title, fill=pal["dim"], font=self.font(8))
        by, x = y + px(10), PAD
        for r in shares:
            if r.percent <= 0:
                continue
            seg = inner * r.percent / total
            c.create_rectangle(x, by, x + seg, by + px(6), outline="",
                               fill=self._tint(colors.get(r.key, "#8a8a8a")))
            x += seg
        legend = " · ".join(f"{r.name} {f'{r.percent:.0f}' if r.percent >= 1 else '<1'}%" for r in shares if r.percent > 0)
        c.create_text(PAD, by + px(9), anchor="nw", width=inner, text=legend,
                      fill=self._tint(pal["fg"]), font=self.font(8))
        return y + px(46)

    def _has_session(self, now: float) -> bool:
        return bool(self.cfg["show_session"] and self.data.sessions)

    def _draw_session(self, y: int, now: float) -> int:
        """Карточка последней сессии Claude Code: модель, стоимость, время, контекст, кэш, подсказка."""
        d, c, pal, px, W, PAD = self.data, self.canvas, self.pal, self.px, self._W, self._PAD
        s = d.sessions[0]
        title = "Сессия" + (f" · {s.model}" if s.model else "") + (f" · {s.folder}" if s.folder else "")
        c.create_text(PAD, y - px(6), anchor="nw", width=W - 2 * PAD - px(90), text=title,
                      fill=pal["dim"], font=self.font(8))
        right = " · ".join(t for t in (f"${s.cost_usd:.2f}" if s.cost_usd is not None else "",
                                       core.format_duration(s.duration_ms)) if t)
        if right:
            c.create_text(W - PAD, y - px(6), anchor="ne", text=right, fill=self._tint(pal["fg"]),
                          font=self.font(8))
        y += px(12)
        if s.context_percent is not None:
            col = self._tint(core.color_for(s.context_percent, None, ACCENTS[self.cfg["accent"]]))
            self._bar(PAD, y, W - PAD, px(4), s.context_percent, col)
            line = f"Контекст {s.context_percent:.0f}%"
            if s.cache_percent is not None:
                line += f" · кэш {s.cache_percent:.0f}%"
            c.create_text(PAD, y + px(7), anchor="nw", text=line, fill=pal["dim"], font=self.font(8))
            y += px(24)
            hint = core.compact_hint(s.context_percent)
            if hint:
                c.create_text(PAD, y - px(4), anchor="nw", width=W - 2 * PAD, text=hint,
                              fill=self._tint(AMBER), font=self.font(8))
                y += px(14)
        more = len(d.sessions) - 1
        if more > 0:
            c.create_text(PAD, y - px(4), anchor="nw", text=f"Ещё сессий: {more}", fill=pal["dim"],
                          font=self.font(8))
            y += px(14)
        return y + px(2)

    def _draw_context(self, y: int) -> int:
        d, c, pal, px, PAD = self.data, self.canvas, self.pal, self.px, self._PAD
        if d.context_percent is None:
            return y
        c.create_text(PAD, y - px(6), anchor="nw", text=f"Контекст сессии {d.context_percent:.0f}%",
                      fill=pal["dim"], font=self.font(8))
        return y + px(16)

    def _draw_note(self, y: int, now: float) -> int:
        d, c, pal, px, PAD, W = self.data, self.canvas, self.pal, self.px, self._PAD, self._W
        note = d.error
        if not note and self.cfg["mode"] == "file" and d.updated_at and now - d.updated_at > STALE_SECONDS:
            note = f"Данные от {time.strftime('%H:%M', time.localtime(d.updated_at))}"
        if note:
            c.create_text(PAD, y - px(4), anchor="nw", width=W - 2 * PAD, text=note,
                          fill=AMBER if d.error else pal["dim"], font=self.font(8))
            y += px(14) * (1 + len(note) // 38)
        if d.auth_error and self.cfg["mode"] == "live":
            y = self._draw_login_button(y)
        elif self.login_msg and now - self.login_msg_at < 60:
            c.create_text(PAD, y - px(2), anchor="nw", width=W - 2 * PAD, text=self.login_msg,
                          fill=pal["dim"], font=self.font(8))
            y += px(14)
        return y

    def _draw_login_button(self, y: int) -> int:
        c, pal, px, PAD, W = self.canvas, self.pal, self.px, self._PAD, self._W
        accent = ACCENTS[self.cfg["accent"]]
        label = "Обновляю вход…" if self.login_busy else "Обновить вход"
        x1, y1, x2, y2 = PAD, y + px(2), W - PAD, y + px(28)
        c.create_rectangle(x1, y1, x2, y2, outline=pal["dim"] if self.login_busy else accent, width=1,
                           fill=pal["track"])
        c.create_text((x1 + x2) / 2, (y1 + y2) / 2, text=label, font=self.font(9, True),
                      fill=pal["dim"] if self.login_busy else accent)
        if not self.login_busy:
            self._buttons.append((x1, y1, x2, y2, lambda: self.start_login(manual=True)))
        y = y2 + px(4)
        recent = self.login_msg and time.time() - self.login_msg_at < 60 and not self.login_busy
        if recent:
            c.create_text(PAD, y, anchor="nw", width=W - 2 * PAD, text=self.login_msg,
                          fill=pal["dim"], font=self.font(8))
            y += px(14) * (1 + len(self.login_msg) // 38)
        return y

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    Widget().run()
