"""Дымовой тест окна на поддельном tkinter: ловит опечатки и ошибки логики, но не проверяет вид."""
import itertools
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

import limits_core as core


class Dummy:
    """Принимает любые вызовы; create_* считает."""
    def __init__(self, *a, **k):
        self.calls = []
        self._id = itertools.count(1)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*a, **k):
            self.calls.append((name, a, k))
            if name == "winfo_fpixels":
                return 144.0  # 150% масштаб
            if name in ("winfo_reqwidth", "winfo_width"):
                return 270
            if name in ("winfo_reqheight", "winfo_height"):
                return 150
            if name in ("winfo_screenwidth",):
                return 1920
            if name in ("winfo_screenheight",):
                return 1080
            if name in ("winfo_x", "winfo_y"):
                return 10
            if name == "after":
                return "job"
            return next(self._id)
        return call


class Var:
    def __init__(self, value=None):
        self.v = value

    def get(self):
        return self.v

    def set(self, v):
        self.v = v


fake = types.ModuleType("tkinter")
for cls in ("Tk", "Canvas", "Menu", "Toplevel", "Text", "Button", "Label"):
    setattr(fake, cls, Dummy)
fake.StringVar, fake.BooleanVar = Var, Var
fake.TclError = type("TclError", (Exception,), {})
msg = types.ModuleType("tkinter.messagebox")
msg.askokcancel = msg.showerror = lambda *a, **k: True
fake.messagebox = msg
sys.modules["tkinter"], sys.modules["tkinter.messagebox"] = fake, msg

import limits_widget as lw  # noqa: E402

core.PROJECTS = Path("нет такой папки")  # настоящие логи в тестах не читаем
NOW = time.time()
DATA = core.Data(
    [core.Window("five_hour", 57, NOW + 3 * 3600), core.Window("seven_day", 95, NOW + 6 * 86400, "normal"),
     core.Window("iguana_necktie", 100, NOW + 24 * 86400, None, 100.28, 100.0)],
    context_percent=18, updated_at=NOW,
    breakdown=[core.Share("claude_code", "Code", 17), core.Share("cowork", "Cowork", 83)],
    sessions=[core.Session("a", "Opus 4", 1.234, 3_900_000, 93, 87.0, "proj", NOW),
              core.Session("b", "Haiku", 0.01, 60000, 10, None, None, NOW - 50)])


class Smoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        lw.CONFIG = Path(self.tmp.name) / "cfg.json"
        core.SNAPSHOT = Path(self.tmp.name) / "none.json"
        core.HISTORY = Path(self.tmp.name) / "hist.jsonl"
        self.w = lw.Widget()

    def tearDown(self):
        self.tmp.cleanup()

    def texts(self):
        return [k.get("text", "") for n, a, k in self.w.canvas.calls if n == "create_text"]

    def test_all_option_combinations_render(self):
        self.w.cfg["shown_extra"] = ["iguana_necktie"]
        for view, size, theme, compact, hover, rounded, stale in itertools.product(
                ("bars", "rings"), ("S", "M", "L"), ("dark", "light"), (False, True), (False, True),
                (False, True), (False, True)):
            self.w.cfg.update(view=view, size=size, theme=theme, compact=compact, rounded=rounded)
            self.w.hovering = hover
            self.w.data = DATA if not stale else core.Data(DATA.windows, 18, NOW - 999, "Нет связи",
                                                           breakdown=DATA.breakdown)
            self.w.pulse_on = stale
            self.w._resolve_theme()
            self.w.canvas.calls.clear()
            self.w.render()
            self.assertTrue(self.w.canvas.calls, (view, size, theme, compact, hover, rounded))

    def test_session_card(self):
        self.w.data = DATA
        self.w.cfg["show_session"] = True
        self.w.canvas.calls.clear(); self.w.render()
        t = " | ".join(self.texts())
        for part in ("Opus 4", "proj", "$1.23", "1 ч 05 мин", "Контекст 93%", "кэш 87%", "/compact", "Ещё сессий: 1"):
            self.assertIn(part, t)
        self.w.cfg["show_session"] = False
        self.w.canvas.calls.clear(); self.w.render()
        t = " | ".join(self.texts())
        self.assertNotIn("Opus 4", t); self.assertIn("Контекст сессии 18%", t)

    def test_model_shares(self):
        self.w.data = DATA
        self.w.model_results.put([core.Share("opus", "Opus", 99.7), core.Share("haiku", "Haiku", 0.3)])
        self.w._poll_results()
        self.assertIn("Opus 100% · Haiku <1%", self.texts())
        self.w.cfg["show_models"] = False
        self.w.canvas.calls.clear(); self.w.render()
        self.assertNotIn("Opus 100% · Haiku <1%", self.texts())

    def test_history_chart(self):
        def title_shown():
            self.w.canvas.calls.clear(); self.w.render()
            return [t for t in self.texts() if " · за " in t]
        self.w.data = DATA
        self.assertEqual(title_shown(), [])  # истории ещё нет: места не занимаем
        self.w.results.put(DATA)
        self.w._poll_results()
        for self.w.cfg["view"] in ("bars", "rings"):
            self.assertEqual(title_shown(), ["5 часов · за сутки", "Неделя · за 7 дней"])
        self.w.cfg["hidden"] = ["seven_day"]
        self.assertEqual(title_shown(), ["5 часов · за сутки"])
        self.w.cfg["show_history"] = False
        self.assertEqual(title_shown(), [])

    def test_history_loaded_at_start_and_trimmed(self):
        core.append_history({"t": NOW - lw.HISTORY_SPAN + 100, "w": {"five_hour": [5, None]}})
        w = lw.Widget()
        self.assertEqual(len(w.hist), 1)
        w._record_history(core.Data(DATA.windows, updated_at=NOW + 1000))
        self.assertEqual([r["t"] for r in w.hist], [round(NOW + 1000, 1)])

    def test_empty_and_error_states(self):
        for d in (core.Data(), core.Data(error="x"), core.Data([], None, None, "нет данных")):
            for view in ("bars", "rings"):
                for compact in (False, True):
                    self.w.cfg.update(view=view, compact=compact)
                    self.w.data = d
                    self.w.render()

    def test_bars_show_values_and_reset(self):
        self.w.cfg.update(view="bars", compact=False, reset_abs=False)
        self.w.data = DATA
        self.w.canvas.calls.clear()
        self.w.render()
        joined = " | ".join(self.texts())
        self.assertIn("57%", joined)
        self.assertIn("Неделя по продуктам", joined)
        self.assertNotIn("$100", joined)  # незнакомое окно скрыто по умолчанию

    def test_dollar_window_when_enabled(self):
        self.w.cfg["shown_extra"] = ["iguana_necktie"]
        self.w.data = DATA
        self.w.canvas.calls.clear()
        self.w.render()
        self.assertIn("$100 / $100", " | ".join(self.texts()))

    def test_pace_marker_and_forecast(self):
        fast = core.Data([core.Window("five_hour", 60, time.time() + 4 * 3600)], updated_at=time.time())
        self.w.data = fast
        for view in ("bars", "rings"):
            self.w.cfg.update(view=view, compact=False, pace=True)
            self.w.canvas.calls.clear()
            self.w.render()
            lines = [n for n, a, k in self.w.canvas.calls if n == "create_line"]
            self.assertTrue(lines, view)
        self.w.cfg["view"] = "bars"
        self.w.render()
        self.assertIn("кончится", " | ".join(self.texts()))
        self.w.cfg["pace"] = False
        self.w.canvas.calls.clear()
        self.w.render()
        self.assertNotIn("кончится", " | ".join(self.texts()))

    def test_poll_writes_history_once_per_snapshot(self):
        self.w.cfg["history"] = True
        for res in (DATA, DATA, core.Data(error="Нет связи")):
            self.w.results.put(res)
        self.w._poll_results()
        self.assertEqual(len(core.read_history(core.HISTORY)), 1)
        self.w.cfg["history"] = False
        self.w.results.put(core.Data(DATA.windows, updated_at=NOW + 5000))
        self.w._poll_results()
        self.assertEqual(len(core.read_history(core.HISTORY)), 1)

    def test_alerts_show_toast_once(self):
        shown = []
        self.w.show_toast = shown.append
        self.w.cfg["notify"] = True
        for pct in (50, 85, 86):
            self.w.results.put(core.Data([core.Window("five_hour", pct, NOW + 3600)], updated_at=NOW + pct))
            self.w._poll_results()
        self.assertEqual(shown, [["5 часов: израсходовано 85%"]])
        self.w.cfg["notify"] = False
        self.w.results.put(core.Data([core.Window("five_hour", 95, NOW + 3600)], updated_at=NOW + 95))
        self.w._poll_results()
        self.assertEqual(len(shown), 1)

    def test_toast_opens_and_closes(self):
        self.w.show_toast(["Неделя: израсходовано 90%"])
        first = self.w.toast
        self.assertIsNotNone(first)
        self.w.show_toast(["второе"])  # новое заменяет старое
        self.w._close_toast(first)  # таймер старого не закрывает новое
        self.assertIsNotNone(self.w.toast)
        self.w._close_toast()
        self.assertIsNone(self.w.toast)

    def test_click_toggles_reset_format_and_drag_does_not(self):
        e = types.SimpleNamespace(x_root=100, y_root=100)
        before = self.w.cfg["reset_abs"]
        self.w._press_start(e)
        self.w._press_end(e)
        self.assertNotEqual(before, self.w.cfg["reset_abs"])
        mid = self.w.cfg["reset_abs"]
        self.w._press_start(e)
        self.w._drag_move(types.SimpleNamespace(x_root=160, y_root=140))
        self.w._press_end(e)
        self.assertEqual(mid, self.w.cfg["reset_abs"])

    def test_menu_actions(self):
        for key in ("compact", "pace", "history", "notify", "pulse", "snap", "ghost", "rounded", "topmost", "reset_abs", "show_breakdown", "show_session", "show_history", "show_models"):
            self.w._vars[key].set(not self.w.cfg[key])
            self.w._toggled(key)
        for key, value in (("view", "rings"), ("size", "L"), ("theme", "light"), ("accent", "Синий"),
                           ("alpha", "75")):
            self.w._vars[key].set(value)
            self.w._radio_changed(key)
        self.assertEqual(self.w.cfg["alpha"], 0.75)
        self.w.data = DATA
        self.w._rebuild_filter_menu()
        self.assertEqual(set(self.w._filter_vars), {"five_hour", "seven_day", "iguana_necktie"})
        self.w._filter_vars["five_hour"].set(False)
        self.w._filter_vars["iguana_necktie"].set(True)
        self.w._filter_changed()
        self.assertEqual(self.w.cfg["hidden"], ["five_hour"])
        self.assertEqual(self.w.cfg["shown_extra"], ["iguana_necktie"])
        self.w.show_raw()

    def test_snap_and_enter_leave(self):
        self.w._snap()
        self.w._enter(None)
        self.assertTrue(self.w.hovering)
        self.w._leave(None)
        self.w._collapse()
        self.assertFalse(self.w.hovering)


@unittest.skipUnless(sys.platform == "win32", "реестр есть только в Windows")
class Autostart(unittest.TestCase):
    tearDown = Smoke.tearDown

    def setUp(self):
        saved = lw.RUN_KEY
        lw.RUN_KEY = r"Software\ClaudeLimitsWidgetTest"  # настоящий автозапуск не трогаем
        self.addCleanup(setattr, lw, "RUN_KEY", saved)
        import winreg
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, lw.RUN_KEY).Close()
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, lw.RUN_KEY)
        Smoke.setUp(self)

    def test_menu_switches_registry_entry(self):
        self.assertFalse(self.w.autostart_var.get())
        for on in (True, False, False):  # повторное выключение не падает
            self.w.autostart_var.set(on)
            self.w._autostart_toggled()
            self.assertEqual((lw.autostart_enabled(), self.w.autostart_var.get()), (on, on))

    def test_checkbox_returns_when_registry_refuses(self):
        saved = lw.set_autostart
        self.addCleanup(setattr, lw, "set_autostart", saved)

        def refuse(_on):
            raise PermissionError("нет доступа")
        lw.set_autostart = refuse
        self.w.autostart_var.set(True)
        self.w._autostart_toggled()
        self.assertFalse(self.w.autostart_var.get())


class Taskbar(unittest.TestCase):
    tearDown, texts = Smoke.tearDown, Smoke.texts
    BAR = (1, (0, 1392, 2560, 1440), 2339, True, 1985)

    def setUp(self):
        Smoke.setUp(self)
        self.info, self.attached = self.BAR, []
        saved = lw.taskbar_info, lw.attach_to_taskbar
        self.addCleanup(lambda: (setattr(lw, "taskbar_info", saved[0]), setattr(lw, "attach_to_taskbar", saved[1])))
        lw.taskbar_info = lambda: self.info
        lw.attach_to_taskbar = lambda _id, bar, visible=True: self.attached.append((bar, visible))
        self.w.data = DATA

    def switch(self, on):
        self.w.cfg["taskbar"] = on
        self.w._taskbar_toggled()

    def geo(self):
        return [a[0] for n, a, k in self.w.root.calls if n == "geometry"][-1]

    def drawn(self):
        self.w.canvas.calls.clear(); self.w.render()
        return self.texts()

    def test_two_rows_next_to_tray(self):
        self.w.cfg["hidden"] = ["seven_day"]  # фильтр большого вида строки не прячет
        self.switch(True)
        self.assertEqual([t for t in self.drawn() if t in ("5 ч", "Нед", "57%", "95%")], ["5 ч", "57%", "Нед", "95%"])
        self.assertLess(int(self.geo().split("+")[1]) + 270, 2339)

    def test_no_pulse(self):
        self.switch(True)
        self.w.cfg["pulse"] = True
        frames = []
        for self.w.pulse_on in (False, True):
            self.w.canvas.calls.clear(); self.w.render()
            frames.append([k.get("fill") for n, a, k in self.w.canvas.calls])
        self.assertEqual(*frames)

    def test_click_expands_and_collapses(self):
        self.switch(True)
        e, before = types.SimpleNamespace(x_root=5, y_root=5), self.w.cfg["reset_abs"]
        for title_shown in (True, False):
            self.w._press_start(e); self.w._press_end(e)
            self.assertEqual("Claude · лимиты" in self.drawn(), title_shown)
        self.assertEqual(self.w.cfg["reset_abs"], before)

    def test_follows_tray_hides_in_fullscreen_and_survives_explorer_restart(self):
        self.switch(True)
        n = len(self.attached)
        self.w._dock()
        self.assertEqual(len(self.attached), n)  # без изменений окно не дёргаем
        x = self.geo()
        self.info = (1, self.BAR[1], 2300, True, 0); self.w._dock()
        self.assertNotEqual(self.geo(), x)
        self.info = (1, self.BAR[1], 2300, False, 0); self.w._dock()
        self.assertEqual(self.attached[-1], (1, False))
        self.info = None; self.w._dock()
        self.info = (2, self.BAR[1], 2300, True, 0); self.w._dock()
        self.assertEqual(self.attached[-1], (2, True))

    def test_switch_off_restores_window(self):
        self.w.cfg.update(x=100, y=100)
        self.switch(True); self.switch(False)
        self.assertEqual(self.attached[-1], (None, True))
        self.assertIsNone(self.w.bar)
        self.assertIn("Claude · лимиты", self.drawn())

    def test_collapses_to_symbol_when_icons_reach_it(self):
        self.switch(True)
        self.assertIn("57%", self.drawn())
        self.info = self.BAR[:4] + (2100,); self.w._dock()
        self.assertEqual(self.drawn(), [])  # только символ, без текста
        self.assertTrue([n for n, a, k in self.w.canvas.calls if n == "create_line"])
        e = types.SimpleNamespace(x_root=5, y_root=5)
        self.w._press_start(e); self.w._press_end(e)
        self.assertIn("Claude · лимиты", self.drawn())
        self.w._press_start(e); self.w._press_end(e)
        self.assertEqual(self.drawn(), [])
        self.info = self.BAR; self.w._dock()
        self.assertIn("57%", self.drawn())

    def test_background_is_transparent_only_on_the_taskbar(self):
        def fills():
            self.w.canvas.calls.clear(); self.w.render()
            return {k["fill"] for n, a, k in self.w.canvas.calls if n in ("create_polygon", "create_rectangle")}
        self.w.cfg["rounded"] = False
        self.switch(True)
        fills()
        self.assertIn(self.w._chrome, [p["bg"] for p in lw.STRIP_PALETTES.values()])
        self.assertFalse(fills() & {p["bg"] for p in lw.PALETTES.values()})
        self.assertIsNotNone(self.w.catcher)
        self.switch(False)
        self.assertIn(self.w.pal["bg"], fills())
        self.assertEqual((self.w._chrome, self.w.catcher), (None, None))

    def test_blocks_view(self):
        self.switch(True)
        self.w.cfg["strip_view"] = "blocks"
        for pct, filled in ((0, 0), (0.3, 0), (2, 1), (10, 1), (12, 1), (57, 3), (100, 5)):
            self.w.data = core.Data([core.Window("five_hour", pct, NOW + 3600)], updated_at=NOW)
            self.assertIn(f"{pct:.0f}%", self.drawn())
            shapes = [k["fill"] for n, a, k in self.w.canvas.calls if n == "create_polygon"]
            self.assertEqual((len(shapes), sum(map(bool, shapes))), (5, filled))

    def test_single_color(self):
        self.switch(True)
        self.w._vars["strip_color"] = Var("Белый")
        self.w._radio_changed("strip_color")
        self.w.canvas.calls.clear(); self.w.render()
        self.assertEqual({k["fill"] for n, a, k in self.w.canvas.calls if n == "create_text"}, {"#ffffff"})
        lw.save_config({**self.w.cfg, "strip_color": "нет такого"})
        self.assertEqual(lw.load_config()["strip_color"], "level")

    def test_no_data_and_login(self):
        self.switch(True)
        self.w.data = core.Data(error="x")
        self.assertEqual(self.drawn(), ["Лимиты: нет данных"])
        self.w.data = core.Data(error="x", auth_error=True)
        self.assertIn("Нужен вход", self.drawn()[0])


class LoginButton(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        lw.CONFIG = Path(self.tmp.name) / "cfg.json"
        core.SNAPSHOT = Path(self.tmp.name) / "none.json"
        core.HISTORY = Path(self.tmp.name) / "hist.jsonl"
        self.calls = []
        self._saved = core.refresh_login
        core.refresh_login = lambda: (self.calls.append(1) or (True, "Вход обновлён"))
        self.w = lw.Widget()
        self.w.cfg.update(mode="live", auto_login=False)
        self.w.data = core.Data(error="Токен истёк. Запусти claude, он обновит его.", auth_error=True)

    def tearDown(self):
        core.refresh_login = self._saved
        self.tmp.cleanup()

    def wait_login(self):
        for _ in range(100):
            try:
                self.w._login_done(*self.w.login_results.get(timeout=0.05))
                return
            except Exception:
                pass
        self.fail("login did not finish")

    def test_button_drawn_and_clickable(self):
        self.w.render()
        self.assertEqual(len(self.w._buttons), 1)
        x1, y1, x2, y2, _ = self.w._buttons[0]
        click = types.SimpleNamespace(x=(x1 + x2) // 2, y=(y1 + y2) // 2, x_root=0, y_root=0)
        self.w._press_start(click)
        self.w._press_end(click)
        self.assertTrue(self.w.login_busy)
        self.wait_login()
        self.assertEqual(self.calls, [1])
        self.assertFalse(self.w.login_busy)
        self.assertEqual(self.w.login_fails, 0)
        self.w.render()  # во время «Обновляю…» кнопка не кликабельна
        self.assertIn("Вход обновлён", " | ".join(k.get("text", "") for n, a, k in self.w.canvas.calls
                                                  if n == "create_text"))

    def test_no_button_without_auth_error_or_in_file_mode(self):
        self.w.data = core.Data(error="x")
        self.w.render()
        self.assertEqual(self.w._buttons, [])
        self.w.data = core.Data(error="Токен истёк", auth_error=True)
        self.w.cfg["mode"] = "file"
        self.w.render()
        self.assertEqual(self.w._buttons, [])

    def test_auto_login_respects_switch_cooldown_and_fail_limit(self):
        self.w.cfg["auto_login"] = True
        self.w.last_login_try = 0
        self.w._maybe_auto_login()
        self.assertTrue(self.w.login_busy)
        self.wait_login()
        self.w._maybe_auto_login()  # кулдаун: сразу снова нельзя
        self.assertFalse(self.w.login_busy)
        self.w.last_login_try = 0
        self.w.login_fails = lw.AUTO_LOGIN_MAX_FAILS
        self.w._maybe_auto_login()  # лимит неудач
        self.assertFalse(self.w.login_busy)
        self.w.cfg["auto_login"] = False
        self.w.login_fails = 0
        self.w._maybe_auto_login()  # выключено
        self.assertFalse(self.w.login_busy)

    def test_failed_login_counts(self):
        core.refresh_login = lambda: (False, "Токен не обновился")
        self.w.start_login(manual=False)
        self.wait_login()
        self.assertEqual(self.w.login_fails, 1)
        self.w.start_login(manual=True)  # ручной запуск сбрасывает счётчик
        self.assertEqual(self.w.login_fails, 0)
        self.wait_login()


class Monitors(unittest.TestCase):
    PRIMARY = (0, 0, 1920, 1040)
    RIGHT = (1920, 0, 3840, 1040)
    LEFT = (-1920, 0, 0, 1040)
    ABOVE = (0, -1080, 1920, 0)

    def test_pick_monitor(self):
        rects = [self.PRIMARY, self.RIGHT]
        self.assertEqual(lw.pick_monitor(rects, 100, 100), self.PRIMARY)
        self.assertEqual(lw.pick_monitor(rects, 2500, 500), self.RIGHT)
        self.assertEqual(lw.pick_monitor(rects, 5000, 500), self.RIGHT)  # вне экранов: ближайший
        self.assertEqual(lw.pick_monitor([self.PRIMARY, self.LEFT], -50, 10), self.LEFT)

    def test_snap_uses_the_monitor_the_window_is_on(self):
        # окно у левого края ВТОРОГО монитора прилипает к его краю, а не к краю основного
        x, y = lw.snap_position(1930, 500, 270, 150, self.RIGHT, 8, 22)
        self.assertEqual((x, y), (1928, 500))
        # у правого края второго монитора
        x, y = lw.snap_position(3840 - 270 - 5, 500, 270, 150, self.RIGHT, 8, 22)
        self.assertEqual(x, 3840 - 270 - 8)
        # у верха и низа
        self.assertEqual(lw.snap_position(2500, 10, 270, 150, self.RIGHT, 8, 22)[1], 8)
        self.assertEqual(lw.snap_position(2500, 1040 - 150 - 3, 270, 150, self.RIGHT, 8, 22)[1], 1040 - 150 - 8)
        # посреди экрана не трогаем
        self.assertEqual(lw.snap_position(2500, 500, 270, 150, self.RIGHT, 8, 22), (2500, 500))
        # монитор слева от основного: отрицательные координаты
        self.assertEqual(lw.snap_position(-1915, 300, 270, 150, self.LEFT, 8, 22), (-1912, 300))

    def test_clamp_keeps_second_monitor_position(self):
        rects = [self.PRIMARY, self.RIGHT, self.LEFT, self.ABOVE]
        for pos in [(2500, 300), (-1500, 400), (800, -700), (100, 100)]:
            self.assertEqual(lw.clamp_into(*pos, 270, 150, rects), pos)

    def test_clamp_moves_window_when_monitor_is_gone(self):
        # второй монитор отключили: окно возвращается на оставшийся, целиком в его пределах
        x, y = lw.clamp_into(2500, 300, 270, 150, [self.PRIMARY])
        self.assertTrue(0 <= x <= 1920 - 270 and 0 <= y <= 1040 - 150)
        x, y = lw.clamp_into(-1500, 300, 270, 150, [self.PRIMARY])
        self.assertEqual(x, 0)

    def test_widget_keeps_position_on_second_monitor(self):
        tmp = tempfile.TemporaryDirectory()
        lw.CONFIG = Path(tmp.name) / "cfg.json"
        core.SNAPSHOT = Path(tmp.name) / "none.json"
        core.HISTORY = Path(tmp.name) / "hist.jsonl"
        saved = lw.monitor_rects
        lw.monitor_rects = lambda: [self.PRIMARY, self.RIGHT]
        try:
            w = lw.Widget()
            w.cfg.update(x=2500, y=300, snap=True)
            w._place()
            geo = [a[0] for n, a, k in w.root.calls if n == "geometry"][-1]
            self.assertEqual(geo, "+2500+300")
        finally:
            lw.monitor_rects = saved
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
