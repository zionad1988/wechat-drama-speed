# -*- coding: utf-8 -*-
"""绿泡泡短剧倍速 - PC 微信小程序视频倍速控制器"""

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

import tkinter as tk
from tkinter import messagebox

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT, "logs")
DATA_DIR = os.path.join(ROOT, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
HTTP_BASE = "http://127.0.0.1:62010"
BRIDGE_VERSION = 7
RATE_MIN, RATE_MAX = 0.01, 10.0
DEFAULT_RATE = 1.0
DEFAULT_LOOP = True
DEFAULT_MUTE = True
FINE_STEP = 0.01
HOTKEY_STEP = 0.1
ATTACH_GRACE = 4.5

os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

_log_lock = threading.Lock()
_log_file = None


def _rotate_log_if_large(path, max_bytes=2 * 1024 * 1024):
    try:
        if os.path.exists(path) and os.path.getsize(path) >= max_bytes:
            backup = path + ".1"
            os.replace(path, backup)
    except Exception:
        pass


def log(*args):
    global _log_file
    text = time.strftime("%H:%M:%S ") + " ".join(str(a) for a in args)
    with _log_lock:
        try:
            if _log_file is None:
                path = os.path.join(LOG_DIR, "app.log")
                _rotate_log_if_large(path)
                _log_file = open(path, "a", encoding="utf-8", errors="replace")
            _log_file.write(text + "\n")
            _log_file.flush()
        except Exception:
            pass


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    tmp_path = CONFIG_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
    except Exception as e:
        log("save_config error:", e)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def is_admin():
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def needs_elevation_for_wechat():
    """Return True if non-admin and any Weixin/WeChatAppEx process denies inject access."""
    if os.name != "nt" or is_admin():
        return False
    try:
        import psutil
    except Exception:
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name not in ("weixin.exe", "wechat.exe", "wechatappex.exe"):
                continue
            exe = (p.info.get("exe") or "").lower()
            if "wxwork" in exe:
                continue
            h = k32.OpenProcess(0x043A, False, int(p.info["pid"]))
            if h:
                k32.CloseHandle(h)
            elif ctypes.get_last_error() == 5:
                return True
        except Exception:
            pass
    return False


def clamp_rate(value, fallback=DEFAULT_RATE):
    try:
        n = float(value)
    except Exception:
        return fallback
    if n != n or n in (float("inf"), float("-inf")):
        return fallback
    return round(max(RATE_MIN, min(RATE_MAX, n)), 4)


def api(path, method="GET", payload=None, timeout=4.5):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(HTTP_BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class BridgeServer:
    def __init__(self):
        self.proc = None
        self.external = False
        self.log_handle = None

    def health_info(self, timeout=0.5):
        try:
            return api("/api/health", timeout=timeout)
        except Exception:
            return None

    def healthy(self, timeout=0.5):
        return self.health_info(timeout=timeout) is not None

    def _stop_stale_bridge(self):
        try:
            import psutil
        except Exception:
            return False
        stopped = False
        target = os.path.normcase(os.path.join(ROOT, "server", "bridge.cjs"))
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (p.info.get("name") or "").lower()
                if not name.startswith("node"):
                    continue
                cmdline = " ".join(p.info.get("cmdline") or [])
                if target in os.path.normcase(cmdline):
                    log("stopping outdated bridge pid=", p.info["pid"])
                    p.terminate()
                    stopped = True
            except Exception:
                pass
        if not stopped:
            return False
        deadline = time.time() + 2.5
        while time.time() < deadline:
            if not self.healthy(0.2):
                return True
            time.sleep(0.1)
        return not self.healthy(0.2)

    def _close_log(self):
        if self.log_handle:
            try:
                self.log_handle.close()
            except Exception:
                pass
            self.log_handle = None

    def start(self, init_rate=None, init_loop=None, init_mute=None):
        info = self.health_info()
        if info is not None:
            if isinstance(info, dict) and info.get("version") == BRIDGE_VERSION:
                self.external = True
                log("bridge already running, reuse it")
                return True
            if not self._stop_stale_bridge():
                self.external = True
                log("outdated bridge running and could not replace, reuse it")
                return True
        node = shutil.which("node")
        if not node:
            for p in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
                if os.path.exists(p):
                    node = p
                    break
        if not node:
            log("node.exe not found")
            return False
        bridge_log = os.path.join(LOG_DIR, "bridge.log")
        _rotate_log_if_large(bridge_log)
        self.log_handle = open(bridge_log, "a", encoding="utf-8", errors="replace")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        env = os.environ.copy()
        if init_rate is not None:
            env["GB_INIT_RATE"] = str(init_rate)
        if init_loop is not None:
            env["GB_INIT_LOOP"] = "1" if init_loop else "0"
        if init_mute is not None:
            env["GB_INIT_MUTE"] = "1" if init_mute else "0"
        try:
            self.proc = subprocess.Popen(
                [node, os.path.join(ROOT, "server", "bridge.cjs")],
                cwd=ROOT,
                env=env,
                stdout=self.log_handle,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        except Exception as e:
            log("start bridge error:", e)
            self._close_log()
            return False
        deadline = time.time() + 8
        while time.time() < deadline:
            if self.healthy(0.4):
                log("bridge started pid=", self.proc.pid)
                return True
            if self.proc.poll() is not None:
                log("bridge exited code=", self.proc.returncode)
                self._close_log()
                return False
            time.sleep(0.25)
        log("bridge start timeout")
        self.stop()
        return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self._close_log()


class Injector(threading.Thread):
    """Watch WeChatAppEx main processes and load the WMPF debug hook into each."""

    def __init__(self, events, stop_event):
        super().__init__(daemon=True)
        self.events = events
        self.stop_event = stop_event
        self.sessions = {}  # pid -> (session, script)
        self.failed = {}    # pid -> (attempts, retry_at)
        self.frida = None
        self.psutil = None
        self._closed_hits = 0
        self._attach_block_until = 0.0

    def emit(self, kind, text):
        self.events.put((kind, text))

    def run(self):
        try:
            import frida
            import psutil
            self.frida = frida
            self.psutil = psutil
        except Exception as e:
            self.emit("inject_error", "缺少依赖: %s" % e)
            log("import frida/psutil failed:", e)
            return

        self.emit("inject", "注入器已启动")
        while not self.stop_event.is_set():
            try:
                # 新版微信进程名是 Weixin.exe，经典版是 WeChat.exe。
                main_pids = self.find_main_pids(("weixin.exe", "wechat.exe"))
                main_set = set(main_pids)
                for pid in list(self.failed.keys()):
                    if pid not in main_set:
                        self.failed.pop(pid, None)
                had_sessions = bool(self.sessions)
                for pid in list(self.sessions.keys()):
                    if pid not in main_set or not self.alive(pid):
                        self.detach(pid)
                if had_sessions and not self.sessions:
                    self.emit("inject_detached", None)
                now = time.time()
                if now < self._attach_block_until:
                    self.stop_event.wait(0.5)
                    continue
                for pid in main_pids:
                    if self.stop_event.is_set():
                        break
                    if pid in self.sessions:
                        continue
                    fail_info = self.failed.get(pid)
                    if fail_info and now < fail_info[1]:
                        continue
                    self.attach(pid)
            except Exception as e:
                log("injector loop error:", e)
            self.stop_event.wait(0.35 if not self.sessions else 1.2)
        for pid in list(self.sessions.keys()):
            self.detach(pid)

    def alive(self, pid):
        try:
            p = self.psutil.Process(pid)
            return p.is_running() and p.status() != self.psutil.STATUS_ZOMBIE
        except Exception:
            return False

    def find_main_pids(self, parents=("weixin.exe",)):
        """Return WeChatAppEx main process pids launched by the given host processes."""
        wanted = set(parents)
        procs = []
        names = {}
        for p in self.psutil.process_iter(["pid", "name", "ppid", "exe"]):
            try:
                names[p.info["pid"]] = p.info["name"]
                procs.append(p.info)
            except Exception:
                pass
        out = []
        for info in procs:
            if (info.get("name") or "").lower() != "wechatappex.exe":
                continue
            parent_name = (names.get(info.get("ppid")) or "").lower()
            exe = (info.get("exe") or "").lower()
            if parent_name not in wanted:
                continue
            if "wxwork" in exe:
                continue
            out.append(int(info["pid"]))
        return out

    def version_for(self, pid):
        exe = self.psutil.Process(pid).exe()
        tail = exe.split("RadiumWMPF", 1)[-1] if "RadiumWMPF" in exe else exe
        m = re.search(r"(\d+)", tail)
        return int(m.group(1)) if m else 0

    def load_config_for(self, session, version):
        if version <= 0:
            raise RuntimeError("无法识别 WMPF 版本")
        path = os.path.join(ROOT, "frida", "addresses.%d.json" % version)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if isinstance(cfg, dict) and cfg.get("LoadStartHookOffset"):
                    cfg["Version"] = version
                    return cfg
            except Exception as e:
                log("invalid offset cache, regenerating:", path, e)

        self.emit("inject_busy", "检测到新版本 WMPF %d，正在自动适配…" % version)
        detect_path = os.path.join(ROOT, "frida", "autodetect_win32.js")
        with open(detect_path, "r", encoding="utf-8") as f:
            detector = session.create_script(f.read())
        state = {"done": False}

        def on_msg(message, data):
            payload = message.get("payload") or {}
            if isinstance(payload, dict) and payload.get("type") == "wmpf-offsets":
                state["cfg"] = payload.get("config")
                state["done"] = True
            elif isinstance(payload, dict) and payload.get("type") == "wmpf-offsets-error":
                state["error"] = payload.get("error", "unknown")
                state["done"] = True
            elif message.get("type") == "error":
                state["error"] = message.get("description", "script error")
                state["done"] = True

        detector.on("message", on_msg)
        detector.load()
        deadline = time.time() + 180
        while not state["done"] and time.time() < deadline and not self.stop_event.is_set():
            self.stop_event.wait(0.3)
        try:
            detector.unload()
        except Exception:
            pass
        if self.stop_event.is_set():
            raise RuntimeError("已取消自动适配")
        if "error" in state:
            raise RuntimeError(state["error"])
        if "cfg" not in state:
            raise RuntimeError("自动适配超时")
        cfg = state["cfg"]
        cfg["Version"] = version
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return cfg

    def attach(self, pid):
        session = None
        try:
            version = self.version_for(pid)
            session = self.frida.get_local_device().attach(pid)
            cfg = self.load_config_for(session, version)
            with open(os.path.join(ROOT, "frida", "hook_nofilter.js"), "r", encoding="utf-8") as f:
                source = f.read().replace("@@CONFIG@@", json.dumps(cfg, ensure_ascii=False))
            script = session.create_script(source)
            hook_ready = threading.Event()
            hook_state = {"error": None}

            def on_msg(message, data):
                if message.get("type") == "error":
                    desc = message.get("description") or "script error"
                    log("frida error:", desc)
                    if not hook_ready.is_set():
                        hook_state["error"] = desc
                        hook_ready.set()
                else:
                    payload = message.get("payload")
                    if isinstance(payload, dict):
                        ptype = payload.get("type")
                        if ptype == "hook-ready":
                            hook_ready.set()
                            return
                        if ptype == "hook-error":
                            hook_state["error"] = payload.get("error", "hook error")
                            hook_ready.set()
                            return
                    if payload:
                        log("frida:", payload)

            script.on("message", on_msg)
            script.load()
            deadline = time.time() + 11.0
            while not hook_ready.is_set() and time.time() < deadline and not self.stop_event.is_set():
                self.stop_event.wait(0.05)
            if self.stop_event.is_set():
                raise RuntimeError("正在退出")
            if not hook_ready.is_set():
                raise RuntimeError("等待 WMPF 模块超时")
            if hook_state["error"]:
                raise RuntimeError(hook_state["error"])
            self.sessions[pid] = (session, script)
            self.failed.pop(pid, None)
            self._closed_hits = 0
            self._attach_block_until = 0.0
            self.emit("inject", "已注入微信进程 PID %d (WMPF %d)" % (pid, version))
            log("attached pid=", pid, "wmpf=", version)
        except Exception as e:
            log("attach failed pid=", pid, e)
            err_text = str(e)
            err_lower = err_text.lower()
            is_perm_err = (
                (self.psutil is not None and isinstance(e, self.psutil.AccessDenied))
                or "unable to access process" in err_lower
                or "access is denied" in err_lower
                or "permission" in err_lower
            )
            attempts = self.failed.get(pid, (0, 0.0))[0] + 1
            delay = 15.0 if is_perm_err else min(30.0, (2.0, 5.0, 15.0, 30.0)[min(attempts - 1, 3)])
            if "connection is closed" in err_lower:
                self._closed_hits += 1
                delay = min(90.0, 10.0 * (2 ** min(self._closed_hits - 1, 3)))
                self._attach_block_until = time.time() + min(15.0, 3.0 * self._closed_hits)
            self.failed[pid] = (attempts, time.time() + delay)
            if is_perm_err and not is_admin():
                self.emit("inject_perm", "微信以管理员权限运行，请关闭后右键「以管理员身份运行」启动.bat")
            elif is_perm_err:
                self.emit("inject_error", "注入被系统或安全软件拦截 (PID %d)，请加入白名单" % pid)
            else:
                self.emit("inject_error", "注入失败 (PID %d): %s" % (pid, err_text[:100]))
            try:
                if session is not None:
                    session.detach()
            except Exception:
                pass

    def detach(self, pid):
        item = self.sessions.pop(pid, None)
        if not item:
            return
        session, _script = item
        try:
            session.detach()
        except Exception:
            pass
        log("detached pid=", pid)


# ---------------- Windows global hotkeys ----------------

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
VK_UP, VK_DOWN, VK_0 = 0x26, 0x28, 0x30


class HotkeyThread(threading.Thread):
    def __init__(self, callback, status_cb):
        super().__init__(daemon=True)
        self.callback = callback
        self.status_cb = status_cb
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.thread_id = None

    def run(self):
        self.thread_id = ctypes.WinDLL("kernel32", use_last_error=True).GetCurrentThreadId()
        combos = [
            (1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_UP, lambda: self.callback(HOTKEY_STEP)),
            (2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_DOWN, lambda: self.callback(-HOTKEY_STEP)),
            (3, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_0, lambda: self.callback(0.0)),
        ]
        registered = []
        for hid, mods, vk, _ in combos:
            if self.user32.RegisterHotKey(None, hid, mods, vk):
                registered.append(hid)
        self.status_cb(len(registered) == len(combos))
        msg = wintypes.MSG()
        while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                hid = int(msg.wParam)
                for item_id, _mods, _vk, fn in combos:
                    if item_id == hid:
                        fn()
                        break
        for hid in registered:
            self.user32.UnregisterHotKey(None, hid)

    def stop(self):
        if self.thread_id:
            self.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)


# ---------------- Tk UI ----------------

COLORS = {
    "bg": "#1e1f22",
    "panel": "#26282d",
    "btn": "#2f323a",
    "btn_hover": "#3b3f49",
    "active": "#2f7d4f",
    "text": "#e8eaed",
    "muted": "#8f959e",
    "green": "#5ee08a",
}


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.rate = clamp_rate(self.cfg.get("rate", DEFAULT_RATE), DEFAULT_RATE)
        self.loop = bool(self.cfg.get("loop", DEFAULT_LOOP))
        self.mute = bool(self.cfg.get("mute", DEFAULT_MUTE))
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.status_busy = False
        self._rate_gen = 0
        self._loop_gen = 0
        self._mute_gen = 0
        self._initial_rate_pending = False
        self._initial_loop_pending = False
        self._initial_mute_pending = False
        self._closing = False
        self._notice_until = 0.0
        self._notice_sticky = False
        self.script_state = "starting"
        self._bridge_down = False
        self._window_open = False
        self._window_checked = False
        self._window_since = None
        self._ready_at = None
        self._open_when_ready = None
        self._restart_needed = False
        self.last_status = {
            "connected": False, "miniapps": 0, "videos": 0,
            "rate": self.rate, "loop": self.loop, "mute": self.mute,
        }
        self.rate_buttons = {}
        self._drag_offset = None

        self.bridge = BridgeServer()
        self.injector = Injector(self.events, self.stop_event)

        self.build_ui()
        self.restore_position()

        if not self.bridge.start(init_rate=self.rate, init_loop=self.loop, init_mute=self.mute):
            messagebox.showerror("绿泡泡短剧倍速", "后台服务启动失败。\n请确认已安装 Node.js，并查看 logs/bridge.log。")
        else:
            self._initial_rate_pending = True
            self._initial_loop_pending = True
            self._initial_mute_pending = True
            self.apply_saved_rate()
            self.apply_saved_loop()
            self.apply_saved_mute()
            self.injector.start()

        self.hotkeys = HotkeyThread(self.on_hotkey, self.on_hotkey_status)
        self.hotkeys.start()

        self.root.after(100, self.poll_events)
        self.root.after(200, self.poll_drama_window)
        self.root.after(500, self.refresh_status)

    # ---- UI ----
    def build_ui(self):
        r = self.root
        r.title("绿泡泡短剧倍速")
        r.configure(bg=COLORS["bg"])
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        r.attributes("-topmost", True)
        try:
            r.attributes("-alpha", 0.97)
        except Exception:
            pass
        width, height = 700, 240
        r.geometry("%dx%d" % (width, height))

        header = tk.Frame(r, bg=COLORS["bg"], height=30)
        header.pack(fill="x", padx=10, pady=(8, 0))
        title = tk.Label(header, text="绿泡泡短剧倍速", bg=COLORS["bg"], fg=COLORS["text"],
                         font=("Microsoft YaHei UI", 11, "bold"))
        title.pack(side="left")
        self.state_label = tk.Label(header, text="等待短剧窗口…", bg=COLORS["bg"], fg=COLORS["muted"],
                                    font=("Microsoft YaHei UI", 9))
        self.state_label.pack(side="left", padx=(12, 0))

        hint = tk.Frame(r, bg=COLORS["bg"])
        hint.pack(fill="x", padx=10, pady=(6, 0))
        self.script_label = tk.Label(hint, text="脚本：准备中", bg=COLORS["bg"], fg="#ffd166",
                                     font=("Microsoft YaHei UI", 9))
        self.script_label.pack(side="left")
        self.window_label = tk.Label(hint, text="短剧窗口：检测中", bg=COLORS["bg"], fg=COLORS["muted"],
                                     font=("Microsoft YaHei UI", 9))
        self.window_label.pack(side="left", padx=(18, 0))
        self.restart_label = tk.Label(hint, text="重启短剧：检测中", bg=COLORS["bg"], fg=COLORS["muted"],
                                      font=("Microsoft YaHei UI", 9))
        self.restart_label.pack(side="left", padx=(18, 0))

        self.loop_btn = tk.Button(
            header, text="", command=self.toggle_loop, width=12,
            bg=COLORS["btn"], fg=COLORS["text"],
            activebackground=COLORS["active"], activeforeground="#ffffff",
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Microsoft YaHei UI", 9),
        )
        self.loop_btn.pack(side="right", ipady=2)

        self.mute_btn = tk.Button(
            header, text="", command=self.toggle_mute, width=9,
            bg=COLORS["btn"], fg=COLORS["text"],
            activebackground=COLORS["active"], activeforeground="#ffffff",
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Microsoft YaHei UI", 9),
        )
        self.mute_btn.pack(side="right", padx=(0, 6), ipady=2)

        row = tk.Frame(r, bg=COLORS["bg"])
        row.pack(fill="x", padx=10, pady=(8, 0))

        self.minus_btn = self.make_button(row, "－0.01", lambda: self.adjust(-FINE_STEP), width=6)
        self.minus_btn.pack(side="left")

        self.rate_var = tk.StringVar(value=self.format_number(self.rate))
        self.rate_entry = tk.Entry(row, textvariable=self.rate_var, width=8, justify="center",
                                   bg=COLORS["panel"], fg=COLORS["green"], insertbackground=COLORS["green"],
                                   relief="flat", bd=0, font=("Consolas", 17, "bold"))
        self.rate_entry.pack(side="left", padx=(6, 0), ipady=3)
        self.rate_entry.bind("<Return>", self.apply_entry)
        self.rate_entry.bind("<KP_Enter>", self.apply_entry)
        self.rate_entry.bind("<FocusIn>", lambda e: self.rate_entry.select_range(0, "end"))
        self.rate_entry.bind("<FocusOut>", self.on_entry_focus_out)

        tk.Label(row, text="x", bg=COLORS["bg"], fg=COLORS["green"],
                 font=("Consolas", 13, "bold")).pack(side="left")

        self.plus_btn = self.make_button(row, "＋0.01", lambda: self.adjust(FINE_STEP), width=6)
        self.plus_btn.pack(side="left", padx=(6, 0))

        self.make_button(row, "重置 1x", lambda: self.set_rate(DEFAULT_RATE), width=7).pack(side="left", padx=(8, 0))

        tk.Label(row, text="范围 0.01x ~ 10x · 回车应用", bg=COLORS["bg"], fg=COLORS["muted"],
                 font=("Microsoft YaHei UI", 8)).pack(side="right")

        presets = tk.Frame(r, bg=COLORS["bg"])
        presets.pack(fill="x", padx=10, pady=(7, 0))
        preset_values = (0.01, 0.0625, 0.1, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0)
        for i, value in enumerate(preset_values):
            b = self.make_button(presets, self.format_rate(value), lambda v=value: self.set_rate(v), width=6)
            b.grid(row=i // 5, column=i % 5, padx=2, pady=2, sticky="ew")
            self.rate_buttons[value] = b
        for col in range(5):
            presets.grid_columnconfigure(col, weight=1)

        footer = tk.Frame(r, bg=COLORS["bg"])
        footer.pack(fill="x", padx=12, pady=(9, 0))
        self.detail_label = tk.Label(footer, text="", bg=COLORS["bg"], fg=COLORS["muted"],
                                     font=("Microsoft YaHei UI", 8), anchor="w")
        self.detail_label.pack(side="left")
        self.hotkey_label = tk.Label(footer, text="Ctrl+Alt+↑/↓ 每次 0.1 · Ctrl+Alt+0 重置", bg=COLORS["bg"],
                                     fg=COLORS["muted"], font=("Microsoft YaHei UI", 8))
        self.hotkey_label.pack(side="right")

        for widget in (r, header, title, hint, self.script_label, self.window_label, self.restart_label):
            widget.bind("<Button-1>", self.start_drag)
            widget.bind("<B1-Motion>", self.on_drag)

        self.highlight_rate()
        self.update_loop_button()
        self.update_mute_button()

    def make_button(self, parent, text, command, width=5):
        return tk.Button(parent, text=text, command=command, width=width, bg=COLORS["btn"], fg=COLORS["text"],
                         activebackground=COLORS["active"], activeforeground="#ffffff",
                         relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                         font=("Microsoft YaHei UI", 9))

    def format_rate(self, value):
        return ("%.4f" % float(value)).rstrip("0").rstrip(".") + "x"

    def highlight_rate(self, force_entry=False):
        for value, button in self.rate_buttons.items():
            if abs(float(value) - self.rate) < 0.001:
                button.configure(bg=COLORS["active"], fg="#ffffff", font=("Microsoft YaHei UI", 9, "bold"))
            else:
                button.configure(bg=COLORS["btn"], fg=COLORS["text"], font=("Microsoft YaHei UI", 9))
        try:
            if force_entry or self.root.focus_get() is not self.rate_entry:
                self.rate_var.set(self.format_number(self.rate))
        except Exception:
            self.rate_var.set(self.format_number(self.rate))

    def format_number(self, value):
        return ("%.4f" % float(value)).rstrip("0").rstrip(".")

    def on_entry_focus_out(self, event=None):
        self.rate_var.set(self.format_number(self.rate))

    def apply_entry(self, event=None):
        text = self.rate_var.get().strip().lower().rstrip("x")
        try:
            value = float(text)
            if value != value or value in (float("inf"), float("-inf")):
                raise ValueError("non-finite")
        except ValueError:
            self.rate_var.set(self.format_number(self.rate))
            self.root.focus_set()
            return "break"
        self.set_rate(value, force_entry=True)
        self.root.focus_set()
        return "break"

    def start_drag(self, event):
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def on_drag(self, event):
        if not self._drag_offset:
            return
        x = event.x_root - self._drag_offset[0]
        y = event.y_root - self._drag_offset[1]
        self.root.geometry("+%d+%d" % (x, y))

    def _virtual_screen_bounds(self):
        if os.name == "nt":
            try:
                u32 = ctypes.windll.user32
                vx = u32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
                vy = u32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
                vw = u32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
                vh = u32.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
                if vw > 0 and vh > 0:
                    return vx, vy, vx + vw, vy + vh
            except Exception:
                pass
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def restore_position(self):
        pos = self.cfg.get("position")
        if isinstance(pos, list) and len(pos) == 2:
            try:
                x, y = int(pos[0]), int(pos[1])
                vx1, vy1, vx2, vy2 = self._virtual_screen_bounds()
                if vx1 - 50 <= x <= vx2 - 100 and vy1 - 20 <= y <= vy2 - 50:
                    self.root.geometry("+%d+%d" % (x, y))
                    return
            except Exception:
                pass
        # default: right side of the first 绿泡泡短剧 window, or top-right of screen
        rect = find_drama_window()
        if rect:
            left, top, right, bottom = rect
            vx1, _vy1, vx2, _vy2 = self._virtual_screen_bounds()
            x = right + 12
            if x + 720 > vx2:
                x = max(vx1, left - 720)
            self.root.geometry("+%d+%d" % (x, top + 40))
        else:
            self.root.geometry("+%d+%d" % (self.root.winfo_screenwidth() - 740, 80))

    def save_position(self):
        try:
            self.cfg["position"] = [self.root.winfo_x(), self.root.winfo_y()]
            save_config(self.cfg)
        except Exception as e:
            log("save_position error:", e)

    # ---- actions ----
    def _current_gens(self):
        return self._rate_gen, self._loop_gen, self._mute_gen

    def _update_toggle_button(self, button, label, active):
        if active:
            button.configure(
                text="%s：开" % label,
                bg=COLORS["active"],
                fg="#ffffff",
                font=("Microsoft YaHei UI", 9, "bold"),
            )
        else:
            button.configure(
                text="%s：关" % label,
                bg=COLORS["btn"],
                fg=COLORS["text"],
                font=("Microsoft YaHei UI", 9),
            )

    def update_loop_button(self):
        self._update_toggle_button(self.loop_btn, "单集循环", self.loop)

    def update_mute_button(self):
        self._update_toggle_button(self.mute_btn, "静音", self.mute)

    def apply_saved_loop(self):
        self.set_loop(self.loop, save=False, clear_initial=True)

    def apply_saved_mute(self):
        self.set_mute(self.mute, save=False, clear_initial=True)

    def toggle_loop(self):
        self.set_loop(not self.loop, save=True)

    def toggle_mute(self):
        self.set_mute(not self.mute, save=True)

    def _set_flag(self, key, path, gen_attr, btn_updater, done_kind, value, save=True, clear_initial=False):
        value = bool(value)
        setattr(self, gen_attr, getattr(self, gen_attr) + 1)
        gens = self._current_gens()
        setattr(self, key, value)
        btn_updater()
        if save:
            self.cfg[key] = value
            save_config(self.cfg)
        threading.Thread(
            target=self._post_flag_bg,
            args=(path, {key: value}, gens, done_kind if clear_initial else None),
            daemon=True,
        ).start()

    def _post_flag_bg(self, path, payload, gens, done_kind=None):
        try:
            result = api(path, "POST", payload)
            self.events.put(("status", (*gens, result)))
        except Exception as e:
            log("post %s failed:" % path, e)
        finally:
            if done_kind:
                self.events.put((done_kind, None))

    def set_loop(self, value, save=True, clear_initial=False):
        self._set_flag("loop", "/api/loop", "_loop_gen", self.update_loop_button,
                       "initial_loop_done", value, save=save, clear_initial=clear_initial)

    def set_mute(self, value, save=True, clear_initial=False):
        self._set_flag("mute", "/api/mute", "_mute_gen", self.update_mute_button,
                       "initial_mute_done", value, save=save, clear_initial=clear_initial)

    def apply_saved_rate(self):
        self.set_rate(self.rate, save=False, clear_initial=True, force_entry=True)

    def set_rate(self, value, save=True, clear_initial=False, force_entry=True):
        value = clamp_rate(value, self.rate)
        self._rate_gen += 1
        gens = self._current_gens()
        self.rate = value
        self.highlight_rate(force_entry=force_entry)
        if save:
            self.cfg["rate"] = value
            save_config(self.cfg)
        threading.Thread(target=self._set_rate_bg, args=(value, gens, clear_initial), daemon=True).start()

    def _set_rate_bg(self, value, gens, clear_initial=False):
        try:
            result = api("/api/speed", "POST", {"rate": value})
            self.events.put(("status", (*gens, result)))
        except Exception as e:
            log("set rate failed:", e)
        finally:
            if clear_initial:
                self.events.put(("initial_rate_done", None))

    def adjust(self, delta):
        if delta == 0:
            self.set_rate(DEFAULT_RATE)
        else:
            self.set_rate(self.rate + delta)

    def on_hotkey(self, delta):
        self.events.put(("hotkey", delta))

    def on_hotkey_status(self, ok):
        self.events.put(("hotkey_status", ok))

    # ---- status polling ----
    def refresh_status(self):
        if not self.status_busy and not self._closing:
            self.status_busy = True
            gens = self._current_gens()
            threading.Thread(target=self._refresh_status_bg, args=(gens,), daemon=True).start()
        if not self._closing:
            self.root.after(1000, self.refresh_status)

    def _refresh_status_bg(self, gens):
        try:
            status = api("/api/status", timeout=1.2)
            self.events.put(("status", (*gens, status)))
        except Exception:
            self.events.put(("bridge_down", None))
        finally:
            self.status_busy = False

    def poll_events(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "initial_rate_done":
                    self._initial_rate_pending = False
                elif kind == "initial_loop_done":
                    self._initial_loop_pending = False
                elif kind == "initial_mute_done":
                    self._initial_mute_pending = False
                elif kind == "hotkey":
                    self.adjust(data)
                elif kind == "hotkey_status":
                    self.hotkey_label.configure(
                        text=("Ctrl+Alt+↑/↓ 每次 0.1 · Ctrl+Alt+0 重置" if data else "快捷键注册失败（可能被其他软件占用）"))
                elif kind == "status" and data:
                    self._bridge_down = False
                    r_gen, l_gen, m_gen, status = data
                    self.apply_status(r_gen, l_gen, m_gen, status)
                elif kind == "bridge_down":
                    self._bridge_down = True
                    self.state_label.configure(text="后台服务未运行", fg="#ff8a80")
                    if time.monotonic() >= self._notice_until and not self._notice_sticky:
                        self.detail_label.configure(text="请重新启动插件", fg=COLORS["muted"])
                    self.update_status_line()
                elif kind == "inject_busy":
                    self._notice_sticky = True
                    if self.script_state != "ready":
                        self.script_state = "adapting"
                    self.detail_label.configure(text=str(data), fg="#ffd166")
                    self.update_status_line()
                elif kind == "inject_perm":
                    self._notice_sticky = True
                    self.script_state = "error"
                    self._ready_at = None
                    self.state_label.configure(text="需要管理员权限", fg="#ff8a80")
                    self.detail_label.configure(text=str(data), fg="#ff8a80")
                    self.update_status_line()
                elif kind == "inject":
                    self._notice_sticky = False
                    self._notice_until = time.monotonic() + 3.5
                    text = str(data)
                    if text.startswith("已注入"):
                        first_ready = self._ready_at is None
                        self.script_state = "ready"
                        if first_ready or not self.last_status.get("connected"):
                            self._ready_at = time.monotonic()
                            if first_ready and self._window_checked:
                                self._open_when_ready = self._window_open
                    self.detail_label.configure(text=text, fg=COLORS["muted"])
                    self.update_status_line()
                elif kind == "inject_detached":
                    self.script_state = "starting"
                    self._ready_at = None
                    self._open_when_ready = None
                    self.update_status_line()
                elif kind == "inject_error":
                    self._notice_sticky = False
                    self._notice_until = time.monotonic() + 8.0
                    self.script_state = "error"
                    self._ready_at = None
                    self.detail_label.configure(text=str(data), fg="#ff8a80")
                    self.update_status_line()
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(100, self.poll_events)

    def poll_drama_window(self):
        open_now = find_drama_window() is not None
        now = time.monotonic()
        if open_now:
            if self._window_since is None:
                self._window_since = now
        else:
            self._window_since = None
            if self._open_when_ready:
                self._open_when_ready = False
        self._window_open = open_now
        self._window_checked = True
        if self.script_state == "ready" and self._open_when_ready is None:
            self._open_when_ready = open_now
        self.update_status_line()
        if not self.last_status.get("connected") and not self._bridge_down and not self._notice_sticky:
            if time.monotonic() >= self._notice_until:
                fg = "#ffd166" if self._restart_needed else COLORS["muted"]
                self.detail_label.configure(text=self._waiting_detail(), fg=fg)
        if not self._closing:
            self.root.after(800, self.poll_drama_window)

    def _restart_decision(self):
        if self.last_status.get("connected"):
            return "重启短剧：不需要", COLORS["green"], False
        if self.script_state == "error":
            return "重启短剧：先恢复脚本", "#ff8a80", False
        if self.script_state != "ready":
            return "重启短剧：等脚本就绪", "#ffd166", False
        if self._open_when_ready and self._window_open:
            return "重启短剧：需要，请关闭后重开", "#ff8a80", True
        now = time.monotonic()
        since = self._ready_at or now
        if self._window_since is not None:
            since = max(since, self._window_since)
        if now - since < ATTACH_GRACE:
            return "重启短剧：正在接入…", "#ffd166", False
        return "重启短剧：需要，请关闭后重开", "#ff8a80", True

    def _waiting_caption(self):
        if self.script_state == "error":
            return "脚本未就绪", "#ff8a80"
        if self.script_state == "adapting":
            return "脚本适配中…", "#ffd166"
        if self.script_state != "ready":
            return "脚本准备中…", "#ffd166"
        if self._restart_needed:
            return "短剧已打开 · 请关闭后重开", "#ff8a80"
        if self._window_open:
            return "短剧已打开 · 正在接入…", "#ffd166"
        return "等待短剧窗口…", COLORS["muted"]

    def _waiting_detail(self):
        if self.script_state == "error":
            return "脚本还没挂上，短剧窗口先不用重开"
        if self.script_state != "ready":
            return "脚本就绪后才能判断要不要重开短剧窗口"
        if self._restart_needed:
            return "调试通道要在短剧窗口打开时接入，请先关掉「绿泡泡短剧」再打开"
        if self._window_open:
            return "短剧窗口已打开，正在等待调试通道"
        return "在微信中打开「绿泡泡短剧」"

    def update_status_line(self):
        if not hasattr(self, "script_label"):
            return
        script_text, script_fg = {
            "ready": ("脚本：已就绪", COLORS["green"]),
            "adapting": ("脚本：适配中", "#ffd166"),
            "error": ("脚本：未就绪", "#ff8a80"),
        }.get(self.script_state, ("脚本：准备中", "#ffd166"))
        if not self._window_checked:
            window_text, window_fg = "短剧窗口：检测中", COLORS["muted"]
            restart_text, restart_fg = "重启短剧：检测中", COLORS["muted"]
            self._restart_needed = False
        elif self._window_open:
            window_text = "短剧窗口：已打开"
            restart_text, restart_fg, self._restart_needed = self._restart_decision()
            window_fg = COLORS["green"] if self.last_status.get("connected") else (
                "#ff8a80" if self._restart_needed else "#ffd166"
            )
        else:
            window_text, window_fg = "短剧窗口：未打开", COLORS["muted"]
            if self.script_state == "error":
                restart_text, restart_fg = "重启短剧：先恢复脚本", "#ff8a80"
            elif self.last_status.get("connected"):
                restart_text, restart_fg = "重启短剧：不需要", COLORS["green"]
            else:
                restart_text, restart_fg = "重启短剧：不需要", COLORS["green"]
            self._restart_needed = False
        self.script_label.configure(text=script_text, fg=script_fg)
        self.window_label.configure(text=window_text, fg=window_fg)
        self.restart_label.configure(text=restart_text, fg=restart_fg)
        if self._bridge_down or self._notice_sticky or self.last_status.get("connected"):
            return
        caption, color = self._waiting_caption()
        self.state_label.configure(text=caption, fg=color)

    def apply_status(self, r_gen, l_gen, m_gen, status):
        self.last_status = status
        server_rate = clamp_rate(status.get("rate", self.rate), self.rate)
        if r_gen == self._rate_gen and not self._initial_rate_pending and abs(server_rate - self.rate) > 0.001:
            self.rate = server_rate
            self.highlight_rate(force_entry=False)
        if "loop" in status:
            server_loop = bool(status.get("loop"))
            if l_gen == self._loop_gen and not self._initial_loop_pending and server_loop != self.loop:
                self.loop = server_loop
                self.update_loop_button()
        if "mute" in status:
            server_mute = bool(status.get("mute"))
            if m_gen == self._mute_gen and not self._initial_mute_pending and server_mute != self.mute:
                self.mute = server_mute
                self.update_mute_button()
        show_routine_detail = (not self._notice_sticky) and (time.monotonic() >= self._notice_until)
        if status.get("connected"):
            videos = int(status.get("videos", 0))
            if videos > 0:
                self.state_label.configure(text="已连接 · 视频 %d 个" % videos, fg=COLORS["green"])
            else:
                self.state_label.configure(text="已连接 · 等待视频…", fg="#ffd166")
            if show_routine_detail:
                flags = []
                if self.loop:
                    flags.append("单集循环中")
                if self.mute:
                    flags.append("已静音")
                if self.rate < 0.0625:
                    msg = "极慢模式：0.01–0.06x 使用逐帧慢放（无音频）"
                    if flags:
                        msg += " · " + " · ".join(flags)
                    self.detail_label.configure(text=msg, fg=COLORS["muted"])
                elif flags:
                    self.detail_label.configure(text=" · ".join(flags) + " · 切换剧集自动保持", fg=COLORS["muted"])
                else:
                    self.detail_label.configure(text="切换剧集自动保持倍速", fg=COLORS["muted"])
        self.update_status_line()
        if not status.get("connected") and show_routine_detail and not self._bridge_down:
            fg = "#ffd166" if self._restart_needed else COLORS["muted"]
            self.detail_label.configure(text=self._waiting_detail(), fg=fg)

    def on_close(self):
        if self._closing:
            return
        self._closing = True
        self.save_position()
        self.stop_event.set()
        try:
            self.hotkeys.stop()
        except Exception:
            pass
        try:
            if self.injector.is_alive():
                self.injector.join(timeout=1.5)
        except Exception:
            pass
        self.bridge.stop()
        self.root.destroy()


def find_drama_window():
    if os.name != "nt":
        return None
    try:
        import win32gui
    except Exception:
        return None
    try:
        import win32process
        import psutil
    except Exception:
        win32process = None
        psutil = None
    try:
        found = []

        def cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if "绿泡泡短剧" not in title or "倍速" in title:
                return
            if win32process is not None and psutil is not None:
                try:
                    _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if psutil.Process(pid).name().lower() != "wechatappex.exe":
                        return
                except Exception:
                    return
            else:
                try:
                    if not win32gui.GetClassName(hwnd).startswith("Chrome_WidgetWin"):
                        return
                except Exception:
                    return
            rect = win32gui.GetWindowRect(hwnd)
            left, top, right, bottom = rect
            if right > left and bottom > top and left > -10000 and top > -10000:
                found.append(rect)

        win32gui.EnumWindows(cb, None)
        return found[0] if found else None
    except Exception:
        return None


_instance_mutex = None


def _ensure_single_instance():
    global _instance_mutex
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, "GreenBubbleDramaSpeed_SingleInstance")
    if not handle:
        return True
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        try:
            hwnd = ctypes.windll.user32.FindWindowW(None, "绿泡泡短剧倍速")
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        return False
    _instance_mutex = handle
    return True


def main():
    if "--check-elevation" in sys.argv[1:]:
        raise SystemExit(2 if needs_elevation_for_wechat() else 0)
    if not _ensure_single_instance():
        return
    root = tk.Tk()
    app = App(root)
    try:
        root.mainloop()
    finally:
        app.stop_event.set()
        try:
            app.bridge.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
