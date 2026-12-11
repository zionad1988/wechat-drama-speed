# -*- coding: utf-8 -*-
"""绿泡泡短剧倍速 - PC 微信小程序视频倍速控制器"""

import ctypes
import ctypes.wintypes as wintypes
import hashlib
import io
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
ASSETS_DIR = os.path.join(ROOT, "assets")
AVATARS_DIR = os.path.join(DATA_DIR, "avatars")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
PROFILES_PATH = os.path.join(DATA_DIR, "profiles.json")
ICO_PATH = os.path.join(ASSETS_DIR, "app.ico")
PNG_PATH = os.path.join(ASSETS_DIR, "app.png")
HTTP_BASE = "http://127.0.0.1:62010"
BRIDGE_VERSION = 12
RATE_MIN, RATE_MAX = 0.01, 10.0
DEFAULT_RATE = 1.0
DEFAULT_LOOP = True
DEFAULT_MUTE = True
DEFAULT_POPCORN_LIMIT = 38000
POPCORN_LIMIT_MIN, POPCORN_LIMIT_MAX = 1, 100000000
AVATAR_SIZE = 16
FINE_STEP = 0.01
HOTKEY_STEP = 0.1
ATTACH_GRACE = 4.5

os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(AVATARS_DIR, exist_ok=True)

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


def load_profiles():
    try:
        with open(PROFILES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("accounts"), list):
            return data
    except Exception:
        pass
    return {"accounts": []}


def save_profiles(data):
    tmp_path = PROFILES_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, PROFILES_PATH)
    except Exception as e:
        log("save_profiles error:", e)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def _avatar_file_for_url(url):
    digest = hashlib.sha1(str(url).encode("utf-8")).hexdigest()[:16]
    return digest + ".png"


def _convert_image_to_png_thumb(src_bytes, dest_png_path, size=AVATAR_SIZE):
    if not src_bytes:
        return False
    os.makedirs(os.path.dirname(dest_png_path), exist_ok=True)
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(src_bytes)).convert("RGBA")
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        im = im.resize((size, size), resample)
        tmp_out = dest_png_path + ".tmp.png"
        im.save(tmp_out, format="PNG")
        os.replace(tmp_out, dest_png_path)
        return True
    except ImportError:
        pass
    except Exception as e:
        log("PIL avatar convert error:", e)

    if os.name == "nt":
        tmp_raw = dest_png_path + ".raw"
        tmp_out = dest_png_path + ".tmp.png"
        token = ctypes.c_size_t(0)
        src_img = ctypes.c_void_p()
        dst_bmp = ctypes.c_void_p()
        gfx = ctypes.c_void_p()
        gp = None
        try:
            with open(tmp_raw, "wb") as f:
                f.write(src_bytes)

            class GdiplusStartupInput(ctypes.Structure):
                _fields_ = [
                    ("GdiplusVersion", ctypes.c_uint32),
                    ("DebugEventCallback", ctypes.c_void_p),
                    ("SuppressBackgroundThreads", ctypes.c_int32),
                    ("SuppressExternalCodecs", ctypes.c_int32),
                ]

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.c_uint32),
                    ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16),
                    ("Data4", ctypes.c_uint8 * 8),
                ]

            gp = ctypes.WinDLL("gdiplus")
            gp.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p]
            gp.GdiplusStartup.restype = ctypes.c_int
            gp.GdiplusShutdown.argtypes = [ctypes.c_size_t]
            gp.GdiplusShutdown.restype = None
            gp.GdipLoadImageFromFile.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
            gp.GdipLoadImageFromFile.restype = ctypes.c_int
            gp.GdipCreateBitmapFromScan0.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            gp.GdipCreateBitmapFromScan0.restype = ctypes.c_int
            gp.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            gp.GdipGetImageGraphicsContext.restype = ctypes.c_int
            gp.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            gp.GdipSetInterpolationMode.restype = ctypes.c_int
            gp.GdipSetPixelOffsetMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            gp.GdipSetPixelOffsetMode.restype = ctypes.c_int
            gp.GdipDrawImageRectI.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            gp.GdipDrawImageRectI.restype = ctypes.c_int
            gp.GdipSaveImageToFile.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(GUID), ctypes.c_void_p]
            gp.GdipSaveImageToFile.restype = ctypes.c_int
            gp.GdipDeleteGraphics.argtypes = [ctypes.c_void_p]
            gp.GdipDeleteGraphics.restype = ctypes.c_int
            gp.GdipDisposeImage.argtypes = [ctypes.c_void_p]
            gp.GdipDisposeImage.restype = ctypes.c_int

            startup = GdiplusStartupInput(1, None, 0, 0)
            if gp.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup), None) != 0:
                return False
            if gp.GdipLoadImageFromFile(tmp_raw, ctypes.byref(src_img)) != 0 or not src_img.value:
                return False
            if gp.GdipCreateBitmapFromScan0(size, size, 0, 0x26200A, None, ctypes.byref(dst_bmp)) != 0 or not dst_bmp.value:
                return False
            if gp.GdipGetImageGraphicsContext(dst_bmp, ctypes.byref(gfx)) != 0 or not gfx.value:
                return False
            gp.GdipSetInterpolationMode(gfx, 7)
            gp.GdipSetPixelOffsetMode(gfx, 4)
            if gp.GdipDrawImageRectI(gfx, src_img, 0, 0, size, size) != 0:
                return False
            png_clsid = GUID(0x557CF406, 0x1A04, 0x11D3, (ctypes.c_uint8 * 8)(0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))
            if gp.GdipSaveImageToFile(dst_bmp, tmp_out, ctypes.byref(png_clsid), None) != 0:
                return False
            os.replace(tmp_out, dest_png_path)
            return True
        except Exception as e:
            log("gdiplus avatar convert error:", e)
        finally:
            if gp is not None:
                if gfx.value:
                    try:
                        gp.GdipDeleteGraphics(gfx)
                    except Exception:
                        pass
                if dst_bmp.value:
                    try:
                        gp.GdipDisposeImage(dst_bmp)
                    except Exception:
                        pass
                if src_img.value:
                    try:
                        gp.GdipDisposeImage(src_img)
                    except Exception:
                        pass
                if token.value:
                    try:
                        gp.GdiplusShutdown(token.value)
                    except Exception:
                        pass
            for p in (tmp_raw, tmp_out):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass

    if src_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        tmp_out = dest_png_path + ".tmp.png"
        try:
            with open(tmp_out, "wb") as f:
                f.write(src_bytes)
            os.replace(tmp_out, dest_png_path)
            return True
        except Exception as e:
            log("raw png fallback error:", e)
            try:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
            except Exception:
                pass
    return False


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


def clamp_popcorn_limit(value, fallback=DEFAULT_POPCORN_LIMIT):
    try:
        n = float(value)
    except Exception:
        return fallback
    if n != n or n in (float("inf"), float("-inf")):
        return fallback
    return max(POPCORN_LIMIT_MIN, min(POPCORN_LIMIT_MAX, int(n)))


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

    def start(self, init_rate=None, init_loop=None, init_mute=None, init_popcorn_limit=None):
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
        if init_popcorn_limit is not None:
            env["GB_INIT_POPCORN_LIMIT"] = str(init_popcorn_limit)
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

    @staticmethod
    def _is_valid_offset_config(cfg):
        if not isinstance(cfg, dict) or not cfg.get("LoadStartHookOffset"):
            return False
        if cfg.get("ClassicDevtoolsOffset"):
            return True
        mini = cfg.get("MiniAppConfigStructOffsets")
        if isinstance(mini, dict):
            return mini.get("AppIdOffset") is not None
        return True

    def load_config_for(self, session, version):
        if version <= 0:
            raise RuntimeError("无法识别 WMPF 版本")
        path = os.path.join(ROOT, "frida", "addresses.%d.json" % version)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if self._is_valid_offset_config(cfg):
                    cfg["Version"] = version
                    return cfg
                log("outdated offset cache (missing AppIdOffset), regenerating:", path)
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
        self.popcorn_limit = clamp_popcorn_limit(
            self.cfg.get("popcorn_limit", DEFAULT_POPCORN_LIMIT), DEFAULT_POPCORN_LIMIT
        )
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.status_busy = False
        self._rate_gen = 0
        self._loop_gen = 0
        self._mute_gen = 0
        self._popcorn_limit_gen = 0
        self._initial_rate_pending = False
        self._initial_loop_pending = False
        self._initial_mute_pending = False
        self._initial_popcorn_limit_pending = False
        self._closing = False
        self._notice_until = 0.0
        self._notice_sticky = False
        self.script_state = "starting"
        self._bridge_down = False
        self._window_open = False
        self._window_checked = False
        self._fg_windows = 0
        self._bg_windows = 0
        self._window_since = None
        self._ready_at = None
        self._open_when_ready = None
        self._restart_needed = False
        self.last_status = {
            "connected": False, "miniapps": 0, "videos": 0,
            "rate": self.rate, "loop": self.loop, "mute": self.mute,
            "popcornLimit": self.popcorn_limit, "windows": [],
        }
        self.rate_buttons = {}
        self._drag_offset = None
        self._drag_start_pos = None
        self._limit_drag_start_pos = None
        self.profiles_data = load_profiles()
        self.manual_profiles = {}
        self._avatar_fetching = {}
        self._tk_avatars = {}
        self._slot_meta = {}
        self._profile_dialog = None
        self._limit_dialog = None

        self.bridge = BridgeServer()
        self.injector = Injector(self.events, self.stop_event)

        self.build_ui()
        self.restore_position()

        if not self.bridge.start(
            init_rate=self.rate,
            init_loop=self.loop,
            init_mute=self.mute,
            init_popcorn_limit=self.popcorn_limit,
        ):
            messagebox.showerror("绿泡泡短剧倍速", "后台服务启动失败。\n请确认已安装 Node.js，并查看 logs/bridge.log。")
        else:
            self._initial_rate_pending = True
            self._initial_loop_pending = True
            self._initial_mute_pending = True
            self._initial_popcorn_limit_pending = True
            self.apply_saved_rate()
            self.apply_saved_loop()
            self.apply_saved_mute()
            self.apply_saved_popcorn_limit()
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
        self._apply_window_icon(r)
        r.configure(bg=COLORS["bg"])
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        try:
            r.attributes("-alpha", 0.97)
        except Exception:
            pass
        self._win_width = 700
        self._win_height = None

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
        footer.pack(fill="x", padx=12, pady=(6, 0))
        self.detail_label = tk.Label(footer, text="", bg=COLORS["bg"], fg=COLORS["muted"],
                                     font=("Microsoft YaHei UI", 8), anchor="w")
        self.detail_label.pack(side="left")
        self.hotkey_label = tk.Label(footer, text="Ctrl+Alt+↑/↓ 每次 0.1 · Ctrl+Alt+0 重置", bg=COLORS["bg"],
                                     fg=COLORS["muted"], font=("Microsoft YaHei UI", 8))
        self.hotkey_label.pack(side="right")

        popcorn_bar = tk.Frame(r, bg=COLORS["bg"])
        popcorn_bar.pack(fill="x", padx=12, pady=(4, 4))
        self.popcorn_prefix_label = tk.Label(
            popcorn_bar, text="积分进度（%d分）" % self.popcorn_limit,
            bg=COLORS["bg"], fg=COLORS["muted"], cursor="hand2",
            font=("Microsoft YaHei UI", 8),
        )
        self.popcorn_prefix_label.pack(side="left", anchor="nw")
        self.popcorn_prefix_label.bind("<Button-1>", self._on_limit_press)
        self.popcorn_prefix_label.bind("<B1-Motion>", self.on_drag)
        self.popcorn_prefix_label.bind("<ButtonRelease-1>", self._on_limit_release)
        self.popcorn_prefix_label.bind("<Button-3>", lambda e: self._open_popcorn_limit_dialog())
        self.popcorn_slots_frame = tk.Frame(popcorn_bar, bg=COLORS["bg"])
        self.popcorn_slots_frame.pack(side="left", padx=(8, 0), fill="x", expand=True)
        self.popcorn_slot_labels = []
        self._ensure_popcorn_label_count(1)

        for widget in (r, header, title, hint, self.script_label, self.window_label, self.restart_label,
                       footer, popcorn_bar, self.popcorn_slots_frame):
            widget.bind("<Button-1>", self.start_drag)
            widget.bind("<B1-Motion>", self.on_drag)

        self.highlight_rate()
        self.update_loop_button()
        self.update_mute_button()
        self.update_popcorn_bar()

    def _apply_window_icon(self, root):
        if os.name == "nt" and os.path.exists(ICO_PATH):
            try:
                root.iconbitmap(default=ICO_PATH)
                return
            except Exception as e:
                log("iconbitmap failed:", e)
        if os.path.exists(PNG_PATH):
            try:
                self._icon_image = tk.PhotoImage(file=PNG_PATH)
                root.iconphoto(True, self._icon_image)
            except Exception as e:
                log("iconphoto failed:", e)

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
        return self._rate_gen, self._loop_gen, self._mute_gen, self._popcorn_limit_gen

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

    def apply_saved_popcorn_limit(self):
        self.set_popcorn_limit(self.popcorn_limit, save=False, clear_initial=True)

    def set_popcorn_limit(self, value, save=True, clear_initial=False):
        value = clamp_popcorn_limit(value, self.popcorn_limit)
        self._popcorn_limit_gen += 1
        gens = self._current_gens()
        self.popcorn_limit = value
        if isinstance(self.last_status, dict):
            self.last_status["popcornLimit"] = value
        self.update_popcorn_bar()
        if save:
            self.cfg["popcorn_limit"] = value
            save_config(self.cfg)
        threading.Thread(
            target=self._set_popcorn_limit_bg,
            args=(value, gens, clear_initial),
            daemon=True,
        ).start()

    def _set_popcorn_limit_bg(self, value, gens, clear_initial=False):
        try:
            result = api("/api/popcorn_limit", "POST", {"limit": value})
            self.events.put(("status", (*gens, result)))
        except Exception as e:
            log("set popcorn_limit failed:", e)
        finally:
            if clear_initial:
                self.events.put(("initial_popcorn_limit_done", None))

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
                elif kind == "initial_popcorn_limit_done":
                    self._initial_popcorn_limit_pending = False
                elif kind == "hotkey":
                    self.adjust(data)
                elif kind == "hotkey_status":
                    self.hotkey_label.configure(
                        text=("Ctrl+Alt+↑/↓ 每次 0.1 · Ctrl+Alt+0 重置" if data else "快捷键注册失败（可能被其他软件占用）"))
                elif kind == "status" and data:
                    self._bridge_down = False
                    r_gen, l_gen, m_gen, p_gen, status = data
                    self.apply_status(r_gen, l_gen, m_gen, p_gen, status)
                elif kind == "avatar_ready" and data:
                    url, nickname, png_path = data
                    self._avatar_fetching.pop(url, None)
                    self._tk_avatars.pop(png_path, None)
                    self._upsert_cached_profile(nickname, url, os.path.basename(png_path))
                    self.update_popcorn_bar()
                elif kind == "bridge_down":
                    self._bridge_down = True
                    self.state_label.configure(text="后台服务未运行", fg="#ff8a80")
                    if time.monotonic() >= self._notice_until and not self._notice_sticky:
                        self.detail_label.configure(text="请重新启动插件", fg=COLORS["muted"])
                    self.update_popcorn_bar({"windows": []})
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
        fg_rects, bg_count = inspect_drama_windows()
        fg_count = len(fg_rects)
        open_now = (fg_count + bg_count) > 0
        now = time.monotonic()
        if open_now:
            if self._window_since is None:
                self._window_since = now
        else:
            self._window_since = None
            if self._open_when_ready:
                self._open_when_ready = False
        self._fg_windows = fg_count
        self._bg_windows = bg_count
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
            window_text = format_drama_window_status(self._fg_windows, self._bg_windows)
            restart_text, restart_fg, self._restart_needed = self._restart_decision()
            window_fg = COLORS["green"] if self.last_status.get("connected") else (
                "#ff8a80" if self._restart_needed else "#ffd166"
            )
        else:
            window_text, window_fg = format_drama_window_status(0, 0), COLORS["muted"]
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

    def apply_status(self, r_gen, l_gen, m_gen, p_gen, status):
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
        if "popcornLimit" in status:
            server_limit = clamp_popcorn_limit(status.get("popcornLimit", self.popcorn_limit), self.popcorn_limit)
            if p_gen == self._popcorn_limit_gen and not self._initial_popcorn_limit_pending and server_limit != self.popcorn_limit:
                self.popcorn_limit = server_limit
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
        self._sync_window_profiles(status)
        self.update_popcorn_bar(status)
        self.update_status_line()
        if not status.get("connected") and show_routine_detail and not self._bridge_down:
            fg = "#ffd166" if self._restart_needed else COLORS["muted"]
            self.detail_label.configure(text=self._waiting_detail(), fg=fg)

    def _avatar_path_for_url(self, url):
        if not url:
            return None
        path = os.path.join(AVATARS_DIR, _avatar_file_for_url(url))
        return path if os.path.exists(path) else None

    def _upsert_cached_profile(self, nickname, avatar_url, avatar_file=None):
        nick = str(nickname or "").strip()
        url = str(avatar_url or "").strip()
        if not nick and not url:
            return
        accounts = self.profiles_data.setdefault("accounts", [])
        target = None
        for acc in accounts:
            if not isinstance(acc, dict):
                continue
            if url and acc.get("avatarUrl") == url:
                target = acc
                break
            if nick and acc.get("nickname") == nick:
                target = acc
                break
        changed = False
        if target is None:
            target = {
                "nickname": nick,
                "avatarUrl": url,
                "avatarFile": avatar_file or (_avatar_file_for_url(url) if url else ""),
                "updatedAt": int(time.time()),
            }
            accounts.insert(0, target)
            changed = True
        else:
            if nick and target.get("nickname") != nick:
                target["nickname"] = nick
                changed = True
            if url and target.get("avatarUrl") != url:
                target["avatarUrl"] = url
                changed = True
            if avatar_file and target.get("avatarFile") != avatar_file:
                target["avatarFile"] = avatar_file
                changed = True
            if changed:
                target["updatedAt"] = int(time.time())
        if changed:
            save_profiles(self.profiles_data)

    def _sync_window_profiles(self, status):
        windows = status.get("windows") if isinstance(status.get("windows"), list) else []
        now = time.monotonic()
        for w in windows:
            if not isinstance(w, dict):
                continue
            nick = str(w.get("userNickname") or "").strip()
            url = str(w.get("userAvatarUrl") or "").strip()
            if not nick and not url:
                continue
            avatar_file = _avatar_file_for_url(url) if url else ""
            avatar_path = os.path.join(AVATARS_DIR, avatar_file) if avatar_file else ""
            existing = avatar_path and os.path.exists(avatar_path)
            self._upsert_cached_profile(nick, url, avatar_file if existing else None)
            if url and not existing:
                retry_at = self._avatar_fetching.get(url)
                if retry_at is None or (retry_at > 0 and now >= retry_at):
                    self._avatar_fetching[url] = 0.0
                    threading.Thread(target=self._fetch_avatar_bg, args=(url, nick, avatar_path), daemon=True).start()

    def _fetch_avatar_bg(self, url, nickname, dest_path):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                raw = resp.read(2 * 1024 * 1024)
            if _convert_image_to_png_thumb(raw, dest_path, size=AVATAR_SIZE):
                self.events.put(("avatar_ready", (url, nickname, dest_path)))
                return
        except Exception as e:
            log("fetch avatar failed:", e)
        self._avatar_fetching[url] = time.monotonic() + 30.0

    def _get_tk_avatar(self, avatar_path):
        if not avatar_path or not os.path.exists(avatar_path):
            return None
        cached = self._tk_avatars.get(avatar_path)
        if cached is not None:
            return cached
        try:
            img = tk.PhotoImage(file=avatar_path)
            w = max(1, int(img.width()))
            if w > 24:
                step = max(2, round(w / AVATAR_SIZE))
                img = img.subsample(step, step)
            self._tk_avatars[avatar_path] = img
            return img
        except Exception as e:
            log("load tk avatar failed:", avatar_path, e)
            return None

    def _on_limit_press(self, event):
        self._limit_drag_start_pos = (event.x_root, event.y_root)
        self.start_drag(event)

    def _on_limit_release(self, event):
        start = self._limit_drag_start_pos
        self._limit_drag_start_pos = None
        if not start:
            return
        if abs(event.x_root - start[0]) <= 4 and abs(event.y_root - start[1]) <= 4:
            self._open_popcorn_limit_dialog()

    def _on_slot_press(self, event):
        self._drag_start_pos = (event.x_root, event.y_root)
        self.start_drag(event)

    def _on_slot_release(self, event, idx):
        start = self._drag_start_pos
        self._drag_start_pos = None
        if not start:
            return
        if abs(event.x_root - start[0]) <= 4 and abs(event.y_root - start[1]) <= 4:
            self._open_window_profile_dialog(idx)

    def _fit_window_height(self):
        try:
            self.root.update_idletasks()
            req_h = max(1, int(self.root.winfo_reqheight()))
        except Exception:
            return
        if getattr(self, "_win_height", None) == req_h:
            return
        self._win_height = req_h
        width = getattr(self, "_win_width", 700)
        try:
            self.root.geometry("%dx%d" % (width, req_h))
        except Exception:
            pass

    def _ensure_popcorn_label_count(self, count):
        while len(self.popcorn_slot_labels) < count:
            idx = len(self.popcorn_slot_labels)
            lbl = tk.Label(
                self.popcorn_slots_frame,
                text="",
                bg=COLORS["bg"],
                fg=COLORS["muted"],
                font=("Microsoft YaHei UI", 8),
            )
            lbl.bind("<Button-1>", self._on_slot_press)
            lbl.bind("<B1-Motion>", self.on_drag)
            lbl.bind("<ButtonRelease-1>", lambda e, i=idx: self._on_slot_release(e, i))
            lbl.bind("<Button-3>", lambda e, i=idx: self._open_window_profile_dialog(i))
            self.popcorn_slot_labels.append(lbl)
        last_row = max(0, (count - 1) // 2)
        for idx, lbl in enumerate(self.popcorn_slot_labels):
            if idx < count:
                row = idx // 2
                pad_y = (0, 2) if row < last_row else (0, 0)
                lbl.grid(row=row, column=idx % 2, sticky="w", padx=(0, 12), pady=pad_y)
            else:
                lbl.grid_forget()

    def _resolve_window_identity(self, w, num):
        wid = w.get("id") or ("slot-%d" % num)
        manual = self.manual_profiles.get(wid)
        if isinstance(manual, dict):
            name = str(manual.get("nickname") or "").strip() or ("窗口%d" % num)
            avatar_path = manual.get("avatarPath")
            if avatar_path and not os.path.exists(avatar_path):
                avatar_path = None
            return wid, name, avatar_path
        nick = str(w.get("userNickname") or "").strip()
        url = str(w.get("userAvatarUrl") or "").strip()
        if nick or url:
            return wid, (nick or ("窗口%d" % num)), self._avatar_path_for_url(url)
        return wid, ("窗口%d" % num), None

    def update_popcorn_bar(self, status=None):
        if not hasattr(self, "popcorn_slot_labels"):
            return
        st = status if isinstance(status, dict) else self.last_status
        windows = st.get("windows") if isinstance(st.get("windows"), list) else []
        limit = clamp_popcorn_limit(
            st.get("popcornLimit", self.popcorn_limit) if isinstance(st, dict) else self.popcorn_limit,
            self.popcorn_limit,
        )
        if hasattr(self, "popcorn_prefix_label"):
            self.popcorn_prefix_label.configure(text="积分进度（%d分）" % limit)
        self._slot_meta = {}
        if self._bridge_down or not windows:
            self._ensure_popcorn_label_count(1)
            msg = "未连接" if self._bridge_down else "暂无短剧窗口"
            lbl = self.popcorn_slot_labels[0]
            lbl.configure(image="", compound="none", text=msg, fg=COLORS["muted"], cursor="")
            lbl._img_ref = None
            self._fit_window_height()
            return
        self._ensure_popcorn_label_count(len(windows))
        for idx, w in enumerate(windows):
            lbl = self.popcorn_slot_labels[idx]
            num = idx + 1
            if not isinstance(w, dict):
                lbl.configure(image="", compound="none", text="窗口%d：待播放" % num, fg=COLORS["muted"], cursor="")
                lbl._img_ref = None
                continue
            wid, display_name, avatar_path = self._resolve_window_identity(w, num)
            self._slot_meta[idx] = (wid, num, display_name, avatar_path)
            short_name = display_name if len(display_name) <= 10 else (display_name[:9] + "…")
            if w.get("popcorn") is None:
                if int(w.get("videos") or 0) > 0:
                    text = '%s：非“微信支付提现笔笔省”渠道' % short_name
                    fg = "#ffd166"
                else:
                    text = "%s：待播放" % short_name
                    fg = COLORS["muted"]
            else:
                score = int(w["popcorn"])
                pct = (score / float(limit)) * 100.0
                playing = int(w.get("playing") or 0)
                if w.get("pausedByLimit"):
                    state_txt = "已暂停"
                    fg = "#ffd166"
                elif playing > 0:
                    state_txt = "播放中"
                    fg = COLORS["green"]
                else:
                    state_txt = "已暂停"
                    fg = COLORS["muted"]
                text = "%s：%d / %.2f%%（%s）" % (short_name, score, pct, state_txt)
            photo = self._get_tk_avatar(avatar_path)
            if photo is not None:
                lbl.configure(image=photo, compound="left", text=" " + text, fg=fg, cursor="hand2")
                lbl._img_ref = photo
            else:
                lbl.configure(image="", compound="none", text=text, fg=fg, cursor="hand2")
                lbl._img_ref = None
        self._fit_window_height()

    def _close_limit_dialog(self):
        dlg = getattr(self, "_limit_dialog", None)
        if dlg is not None:
            try:
                dlg.destroy()
            except Exception:
                pass
            self._limit_dialog = None

    def _open_popcorn_limit_dialog(self):
        self._close_limit_dialog()
        self._close_profile_dialog()

        dlg = tk.Toplevel(self.root)
        self._limit_dialog = dlg
        dlg.title("修改目标积分")
        dlg.configure(bg=COLORS["bg"])
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.protocol("WM_DELETE_WINDOW", self._close_limit_dialog)

        width, height = 280, 118
        try:
            x = self.root.winfo_x() + 18
            y = max(20, self.root.winfo_y() + 40)
            dlg.geometry("%dx%d+%d+%d" % (width, height, x, y))
        except Exception:
            dlg.geometry("%dx%d" % (width, height))

        tk.Label(dlg, text="目标爆米花积分（达到后自动暂停）：", bg=COLORS["bg"], fg=COLORS["text"],
                 font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", padx=12, pady=(10, 4))

        limit_var = tk.StringVar(value=str(self.popcorn_limit))
        entry = tk.Entry(dlg, textvariable=limit_var, bg=COLORS["panel"], fg=COLORS["green"],
                         insertbackground=COLORS["green"], relief="flat", bd=4,
                         font=("Consolas", 12, "bold"))
        entry.pack(fill="x", padx=12)
        entry.focus_set()
        entry.select_range(0, "end")

        def apply_limit(event=None):
            raw = limit_var.get().strip()
            try:
                val = int(float(raw))
                if val < POPCORN_LIMIT_MIN or val > POPCORN_LIMIT_MAX:
                    raise ValueError("out of range")
            except Exception:
                limit_var.set(str(self.popcorn_limit))
                entry.select_range(0, "end")
                return "break"
            self._close_limit_dialog()
            self.set_popcorn_limit(val, save=True)
            return "break"

        def reset_default():
            self._close_limit_dialog()
            self.set_popcorn_limit(DEFAULT_POPCORN_LIMIT, save=True)

        btn_row = tk.Frame(dlg, bg=COLORS["bg"])
        btn_row.pack(fill="x", padx=12, pady=(10, 10))
        self.make_button(btn_row, "确定", apply_limit, width=7).pack(side="left")
        self.make_button(btn_row, "默认 %d" % DEFAULT_POPCORN_LIMIT, reset_default, width=10).pack(side="left", padx=(6, 0))
        self.make_button(btn_row, "取消", self._close_limit_dialog, width=6).pack(side="right")

        entry.bind("<Return>", apply_limit)
        entry.bind("<KP_Enter>", apply_limit)
        dlg.bind("<Escape>", lambda e: self._close_limit_dialog())

    def _close_profile_dialog(self):
        dlg = getattr(self, "_profile_dialog", None)
        if dlg is not None:
            try:
                dlg.destroy()
            except Exception:
                pass
            self._profile_dialog = None

    def _open_window_profile_dialog(self, idx):
        meta = self._slot_meta.get(idx)
        if not meta:
            return
        wid, num, current_name, current_avatar = meta
        self._close_limit_dialog()
        self._close_profile_dialog()

        dlg = tk.Toplevel(self.root)
        self._profile_dialog = dlg
        dlg.title("设置窗口%d备注" % num)
        dlg.configure(bg=COLORS["bg"])
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.protocol("WM_DELETE_WINDOW", self._close_profile_dialog)

        accounts = [
            a for a in (self.profiles_data.get("accounts") or [])
            if isinstance(a, dict) and (a.get("nickname") or a.get("avatarFile"))
        ]
        width = 300
        height = 115 + (min(4, len(accounts)) * 28 + 24 if accounts else 0)
        try:
            x = self.root.winfo_x() + 18
            y = max(20, self.root.winfo_y() + 40)
            dlg.geometry("%dx%d+%d+%d" % (width, height, x, y))
        except Exception:
            dlg.geometry("%dx%d" % (width, height))

        tk.Label(dlg, text="窗口%d显示名称（可留空恢复默认）：" % num, bg=COLORS["bg"], fg=COLORS["text"],
                 font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", padx=12, pady=(10, 4))

        default_val = "" if current_name == ("窗口%d" % num) else current_name
        name_var = tk.StringVar(value=default_val)
        entry = tk.Entry(dlg, textvariable=name_var, bg=COLORS["panel"], fg=COLORS["text"],
                         insertbackground=COLORS["green"], relief="flat", bd=4,
                         font=("Microsoft YaHei UI", 10))
        entry.pack(fill="x", padx=12)
        entry.focus_set()
        entry.select_range(0, "end")

        def apply_custom(event=None):
            val = name_var.get().strip()
            if not val:
                self.manual_profiles.pop(wid, None)
            else:
                matched_avatar = current_avatar
                for acc in accounts:
                    if acc.get("nickname") == val and acc.get("avatarFile"):
                        cand = os.path.join(AVATARS_DIR, acc["avatarFile"])
                        if os.path.exists(cand):
                            matched_avatar = cand
                            break
                self.manual_profiles[wid] = {"nickname": val, "avatarPath": matched_avatar}
            self._close_profile_dialog()
            self.update_popcorn_bar()
            return "break"

        def reset_default():
            self.manual_profiles.pop(wid, None)
            self._close_profile_dialog()
            self.update_popcorn_bar()

        if accounts:
            tk.Label(dlg, text="已缓存账号（点击直接绑定）：", bg=COLORS["bg"], fg=COLORS["muted"],
                     font=("Microsoft YaHei UI", 8), anchor="w").pack(fill="x", padx=12, pady=(8, 2))
            for acc in accounts[:4]:
                acc_nick = str(acc.get("nickname") or "未命名").strip()
                acc_file = acc.get("avatarFile")
                acc_path = os.path.join(AVATARS_DIR, acc_file) if acc_file else None
                acc_photo = self._get_tk_avatar(acc_path)

                def bind_acc(n=acc_nick, p=acc_path):
                    self.manual_profiles[wid] = {"nickname": n, "avatarPath": p}
                    self._close_profile_dialog()
                    self.update_popcorn_bar()

                btn_kw = {
                    "text": (" " + acc_nick) if acc_photo else acc_nick,
                    "command": bind_acc,
                    "anchor": "w",
                    "bg": COLORS["panel"],
                    "fg": COLORS["text"],
                    "activebackground": COLORS["active"],
                    "activeforeground": "#ffffff",
                    "relief": "flat",
                    "bd": 0,
                    "highlightthickness": 0,
                    "cursor": "hand2",
                    "font": ("Microsoft YaHei UI", 8),
                    "padx": 8,
                }
                if acc_photo is not None:
                    btn_kw["image"] = acc_photo
                    btn_kw["compound"] = "left"
                b = tk.Button(dlg, **btn_kw)
                b._img_ref = acc_photo
                b.pack(fill="x", padx=12, pady=1)

        btn_row = tk.Frame(dlg, bg=COLORS["bg"])
        btn_row.pack(fill="x", padx=12, pady=(10, 10))
        self.make_button(btn_row, "确定", apply_custom, width=7).pack(side="left")
        self.make_button(btn_row, "恢复默认", reset_default, width=8).pack(side="left", padx=(6, 0))
        self.make_button(btn_row, "取消", self._close_profile_dialog, width=6).pack(side="right")

        entry.bind("<Return>", apply_custom)
        entry.bind("<KP_Enter>", apply_custom)
        dlg.bind("<Escape>", lambda e: self._close_profile_dialog())

    def on_close(self):
        if self._closing:
            return
        self._closing = True
        self._close_limit_dialog()
        self._close_profile_dialog()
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


def format_drama_window_status(fg_count, bg_count):
    fg = max(0, int(fg_count or 0))
    bg = max(0, int(bg_count or 0))
    if fg > 0 and bg > 0:
        return "短剧窗口：前台%d个，后台%d个" % (fg, bg)
    if fg > 0:
        return "短剧窗口：前台%d个" % fg
    if bg > 0:
        return "短剧窗口：后台%d个" % bg
    return "短剧窗口：未打开"


def inspect_drama_windows():
    if os.name != "nt":
        return [], 0
    try:
        import win32gui
    except Exception:
        return [], 0
    try:
        import win32process
        import psutil
    except Exception:
        win32process = None
        psutil = None
    try:
        fg_rects = []
        bg_count = 0

        def cb(hwnd, _):
            nonlocal bg_count
            if not win32gui.IsWindowVisible(hwnd):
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
            if win32gui.IsIconic(hwnd):
                bg_count += 1
                return
            rect = win32gui.GetWindowRect(hwnd)
            left, top, right, bottom = rect
            if right > left and bottom > top and left > -10000 and top > -10000:
                fg_rects.append(rect)

        win32gui.EnumWindows(cb, None)
        return fg_rects, bg_count
    except Exception:
        return [], 0


def find_drama_window():
    fg_rects, _bg_count = inspect_drama_windows()
    return fg_rects[0] if fg_rects else None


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


def _set_windows_app_id():
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GreenBubbleDramaSpeed.ControlBar")
    except Exception:
        pass


def main():
    if "--check-elevation" in sys.argv[1:]:
        raise SystemExit(2 if needs_elevation_for_wechat() else 0)
    if not _ensure_single_instance():
        return
    _set_windows_app_id()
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
