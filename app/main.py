# -*- coding: utf-8 -*-
"""绿泡泡短剧助手 - PC 微信小程序视频倍速控制器"""

import ctypes
import ctypes.wintypes as wintypes
import hashlib
import io
import json
import os
import queue
import re
import shutil
import struct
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
BRAND_STAMP_PATH = os.path.join(DATA_DIR, "brand.json")
APP_NAME = "绿泡泡短剧助手"
ICO_PATH = os.path.join(ASSETS_DIR, "app.ico")
PNG_PATH = os.path.join(ASSETS_DIR, "app.png")
HTTP_BASE = "http://127.0.0.1:62010"
BRIDGE_VERSION = 25
RATE_MIN, RATE_MAX = 0.01, 10.0
DEFAULT_RATE = 1.0
DEFAULT_LOOP = True
DEFAULT_MUTE = True
DEFAULT_POPCORN_LIMIT = 38000
POPCORN_LIMIT_MIN, POPCORN_LIMIT_MAX = 1, 100000000
DEFAULT_SYNC_INTERVAL_MINUTES = 5
SYNC_INTERVAL_MIN, SYNC_INTERVAL_MAX = 1, 1440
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


# query | create thread | vm op/read/write — same rights Frida needs to attach
_INJECT_ACCESS = 0x043A
_QUERY_LIMITED = 0x1000
_TH32CS_SNAPPROCESS = 0x00000002
_WECHAT_HOSTS = ("weixin.exe", "wechat.exe")
_WECHAT_NAMES = _WECHAT_HOSTS + ("wechatappex.exe",)
_WM_SHOW_APP_NAME = "GreenBubbleDramaSpeed_Show"
WM_SYSCOMMAND = 0x0112
SC_MINIMIZE = 0xF020
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_TRAY = 0x8001
WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2
GA_ROOT = 2
GWLP_WNDPROC = -4
DRAG_CLICK_SLOP = 4

_k32 = None
_u32 = None
_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _kernel32():
    global _k32
    if _k32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HINSTANCE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.SetEvent.restype = wintypes.BOOL
        k32.ResetEvent.argtypes = [wintypes.HANDLE]
        k32.ResetEvent.restype = wintypes.BOOL
        k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k32.OpenEventW.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetCurrentThreadId.restype = wintypes.DWORD
        _k32 = k32
    return _k32


def _user32():
    global _u32
    if _u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetAncestor.restype = wintypes.HWND
        get_ptr = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
        set_ptr = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
        get_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
        get_ptr.restype = ctypes.c_void_p
        set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        set_ptr.restype = ctypes.c_void_p
        u._get_wnd_long_ptr = get_ptr
        u._set_wnd_long_ptr = set_ptr
        u.CallWindowProcW.argtypes = [
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        ]
        u.CallWindowProcW.restype = ctypes.c_ssize_t
        u.ReleaseCapture.argtypes = []
        u.ReleaseCapture.restype = wintypes.BOOL
        u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.SendMessageW.restype = ctypes.c_ssize_t
        u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u.RegisterWindowMessageW.restype = wintypes.UINT
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = wintypes.HWND
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.BringWindowToTop.restype = wintypes.BOOL
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.AttachThreadInput.restype = wintypes.BOOL
        u.ChangeWindowMessageFilterEx.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p]
        u.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
        u.GetShellWindow.argtypes = []
        u.GetShellWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostQuitMessage.restype = None
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindow.restype = wintypes.BOOL
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsIconic.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        _u32 = u
    return _u32


def _find_main_window(user32=None):
    u = user32 or _user32()
    hwnd = u.FindWindowW("TkTopLevel", APP_NAME)
    if hwnd:
        return int(hwnd)
    hwnd = u.FindWindowW(None, APP_NAME)
    return int(hwnd) if hwnd else 0


def _snapshot_processes(strict=False):
    """Return (pid, ppid, exe name) using one toolhelp snapshot."""
    if os.name != "nt":
        return []
    k32 = _kernel32()
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return None if strict else []
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    rows = []
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile.split("\x00", 1)[0].lower()
            rows.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), name))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return rows


def _process_image_path(pid):
    if os.name != "nt":
        return ""
    k32 = _kernel32()
    handle = k32.OpenProcess(_QUERY_LIMITED, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value
    finally:
        k32.CloseHandle(handle)


def _is_wxwork_process(pid):
    return "wxwork" in _process_image_path(pid).lower()


def needs_elevation_for_wechat():
    """Return True if non-admin and a WeChatAppEx main process denies inject access."""
    if os.name != "nt" or is_admin():
        return False
    k32 = _kernel32()
    rows = _snapshot_processes()
    names = {pid: name for pid, _ppid, name in rows}
    for pid, ppid, name in rows:
        if name != "wechatappex.exe":
            continue
        if names.get(ppid, "") not in _WECHAT_HOSTS:
            continue
        try:
            if _is_wxwork_process(pid):
                continue
            handle = k32.OpenProcess(_INJECT_ACCESS, False, int(pid))
            if handle:
                k32.CloseHandle(handle)
            elif ctypes.get_last_error() == 5:
                return True
        except Exception:
            pass
    return False


def _relaunch_elevated():
    """Ask Windows to start this script elevated. True when the request is accepted."""
    if os.name != "nt":
        return False
    script = os.path.abspath(__file__)
    params = '"%s"' % script
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(None, "runas", sys.executable, params, ROOT, 1)
    ok = rc is not None and int(rc) > 32
    if ok:
        log("relaunch elevated")
        try:
            print("已请求管理员权限，程序将在新窗口中运行。")
        except Exception:
            pass
    else:
        log("relaunch elevated cancelled rc=", rc)
    return ok


_TRAY_HOST_CLASS = "GreenBubbleDramaSpeedTrayHost"
_TRAY_HOST_TITLE = "GreenBubbleDramaSpeedTrayHost"
_TRAY_VISIBLE_EVENT = "Local\\GreenBubbleDramaSpeed_TrayVisible"
_TRAY_REQUEST_SHOW = "Local\\GreenBubbleDramaSpeed_RequestShow"
_TRAY_REQUEST_EXIT = "Local\\GreenBubbleDramaSpeed_RequestExit"
_TRAY_MSG_SHOW = "GreenBubbleDramaSpeed_TrayShow"
_TRAY_MSG_HIDE = "GreenBubbleDramaSpeed_TrayHide"
_TRAY_MSG_EXIT = "GreenBubbleDramaSpeed_TrayExit"
_tray_host_cb = None


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt_x", wintypes.LONG),
        ("pt_y", wintypes.LONG),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _enable_privilege(name):
    k32 = _kernel32()
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.OpenProcessToken.restype = wintypes.BOOL
    adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
    adv.LookupPrivilegeValueW.restype = wintypes.BOOL
    adv.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
    ]
    adv.AdjustTokenPrivileges.restype = wintypes.BOOL

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

    class TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]

    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(token)):
        return False
    try:
        luid = LUID()
        if not adv.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
            return False
        tp = TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Privileges[0].Luid = luid
        tp.Privileges[0].Attributes = 0x00000002
        if not adv.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None):
            return False
        return ctypes.get_last_error() == 0
    finally:
        k32.CloseHandle(token)


def _spawn_medium_process(command):
    """Start command outside the elevated process so Explorer will show its tray icon."""
    if _spawn_medium_via_explorer(command):
        return 1
    return _spawn_medium_via_token(command)


def _spawn_medium_via_explorer(command):
    try:
        import pythoncom
        import win32com.client
    except Exception as e:
        log("spawn tray host: com import failed:", e)
        return False
    pythoncom.CoInitialize()
    try:
        windows = win32com.client.Dispatch("{9BA05972-F6A8-11CF-A442-00A0C90A8F39}")
        shell = None
        for i in range(int(windows.Count)):
            try:
                item = windows.Item(i)
                if item and str(item.FullName).lower().endswith("explorer.exe"):
                    shell = item.Document.Application
                    break
            except Exception:
                continue
        if shell is None:
            try:
                desktop = windows.FindWindowSW(0, 0, 8, 0, 1)
                if desktop:
                    shell = desktop.Document.Application
            except Exception:
                shell = None
        if shell is None:
            log("spawn tray host: explorer shell missing")
            return False
        exe = _pythonw_for_exe(sys.executable)
        script = os.path.abspath(__file__)
        shell.ShellExecute(exe, '"%s" %s' % (script, command), ROOT, "open", 0)
        log("spawn tray host via explorer")
        return True
    except Exception as e:
        log("spawn tray host com failed:", e)
        return False
    finally:
        pythoncom.CoUninitialize()


def _spawn_medium_via_token(command):
    k32 = _kernel32()
    user32 = _user32()
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.OpenProcessToken.restype = wintypes.BOOL
    adv.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    adv.DuplicateTokenEx.restype = wintypes.BOOL
    adv.CreateProcessWithTokenW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    adv.CreateProcessWithTokenW.restype = wintypes.BOOL

    _enable_privilege("SeImpersonatePrivilege")
    _enable_privilege("SeIncreaseQuotaPrivilege")
    shell = user32.GetShellWindow()
    if not shell:
        log("spawn tray host: no shell window")
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(shell, ctypes.byref(pid))
    process = k32.OpenProcess(0x0400, False, int(pid.value))
    if not process:
        log("spawn tray host: open explorer failed err=", ctypes.get_last_error())
        return 0
    token = wintypes.HANDLE()
    dup = wintypes.HANDLE()
    try:
        if not adv.OpenProcessToken(process, 0x0002 | 0x0008, ctypes.byref(token)):
            log("spawn tray host: explorer token failed err=", ctypes.get_last_error())
            return 0
        if not adv.DuplicateTokenEx(token, 0x02000000, None, 2, 1, ctypes.byref(dup)):
            log("spawn tray host: duplicate token failed err=", ctypes.get_last_error())
            return 0
        exe = _pythonw_for_exe(sys.executable)
        script = os.path.abspath(__file__)
        cmdline = '"%s" "%s" %s' % (exe, script, command)
        buf = ctypes.create_unicode_buffer(cmdline)
        desktop = "winsta0\\default"
        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.lpDesktop = desktop
        pi = _PROCESS_INFORMATION()
        ok = adv.CreateProcessWithTokenW(
            dup, 0, exe, buf, 0x08000000, None, ROOT, ctypes.byref(si), ctypes.byref(pi),
        )
        if not ok:
            log("spawn tray host failed err=", ctypes.get_last_error())
            return 0
        child = int(pi.dwProcessId)
        log("spawn tray host pid=", child)
        k32.CloseHandle(pi.hProcess)
        k32.CloseHandle(pi.hThread)
        return child
    finally:
        if dup:
            k32.CloseHandle(dup)
        if token:
            k32.CloseHandle(token)
        k32.CloseHandle(process)


def _find_tray_host():
    hwnd = _user32().FindWindowW(_TRAY_HOST_CLASS, _TRAY_HOST_TITLE)
    return int(hwnd) if hwnd else 0


def _post_tray_host(kind):
    names = {"show": _TRAY_MSG_SHOW, "hide": _TRAY_MSG_HIDE, "exit": _TRAY_MSG_EXIT}
    hwnd = _find_tray_host()
    if not hwnd or kind not in names:
        return False
    user32 = _user32()
    msg = user32.RegisterWindowMessageW(names[kind])
    if not msg:
        return False
    return bool(user32.PostMessageW(hwnd, msg, 0, 0))


def _wait_tray_visible(timeout_ms=1500):
    k32 = _kernel32()
    handle = k32.OpenEventW(0x00100000, False, _TRAY_VISIBLE_EVENT)
    if not handle:
        log("open tray event failed err=", ctypes.get_last_error())
        return False
    try:
        return k32.WaitForSingleObject(handle, int(timeout_ms)) == 0
    finally:
        k32.CloseHandle(handle)


def _consume_tray_request(name):
    """True once after the medium-integrity tray host signals this event."""
    k32 = _kernel32()
    handle = k32.OpenEventW(0x00100002, False, name)
    if not handle:
        return False
    try:
        if k32.WaitForSingleObject(handle, 0) != 0:
            return False
        k32.ResetEvent(handle)
        return True
    finally:
        k32.CloseHandle(handle)


def _allow_lower_privilege_messages(hwnd):
    """Let the medium-integrity tray host post show/close into an elevated window."""
    if not hwnd:
        return
    user32 = _user32()
    show_msg = int(user32.RegisterWindowMessageW(_WM_SHOW_APP_NAME) or 0)
    for msg in (show_msg, 0x0010):
        if not msg:
            continue
        if not user32.ChangeWindowMessageFilterEx(int(hwnd), int(msg), 1, None):
            log("allow message failed msg=%s err=%s" % (msg, ctypes.get_last_error()))


def _bring_to_front(hwnd):
    if not hwnd:
        return
    user32 = _user32()
    kernel32 = _kernel32()
    hwnd = int(hwnd)
    sw = 9 if user32.IsIconic(hwnd) else 5  # SW_RESTORE / SW_SHOW
    user32.ShowWindow(hwnd, sw)
    foreground = user32.GetForegroundWindow()
    current = int(kernel32.GetCurrentThreadId())
    other = 0
    if foreground:
        pid = wintypes.DWORD()
        other = int(user32.GetWindowThreadProcessId(foreground, ctypes.byref(pid)) or 0)
    attached = bool(other and other != current and user32.AttachThreadInput(other, current, True))
    try:
        focused = bool(user32.SetForegroundWindow(hwnd))
        user32.BringWindowToTop(hwnd)
        if not focused:
            flags = 0x0043  # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, flags)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, flags)
            user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(other, current, False)


def _tray_host_main():
    """Medium-integrity tray icon. Explorer hides icons owned by an elevated window."""
    global _tray_host_cb
    log("tray host started admin=%s pid=%s" % (is_admin(), os.getpid()))
    k32 = _kernel32()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.GetMessageW.argtypes = [ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    visible = k32.CreateEventW(None, True, False, _TRAY_VISIBLE_EVENT)
    show_request = k32.CreateEventW(None, True, False, _TRAY_REQUEST_SHOW)
    exit_request = k32.CreateEventW(None, True, False, _TRAY_REQUEST_EXIT)
    if not visible or not show_request or not exit_request:
        log("tray host event failed err=", ctypes.get_last_error())
        return 1
    state = {"hwnd": 0, "added": False, "hicon": None, "announced": False, "missing": 0, "quit": False, "menu_open": False}

    def post_main(msg):
        hwnd = _find_main_window(user32)
        if not hwnd:
            log("tray host cannot find main window")
            return False
        ok = bool(user32.PostMessageW(hwnd, msg, 0, 0))
        if not ok:
            log("tray host post failed msg=%s err=%s" % (msg, ctypes.get_last_error()))
        return ok

    def request_show():
        log("tray host request show")
        k32.SetEvent(show_request)
        post_main(user32.RegisterWindowMessageW(_WM_SHOW_APP_NAME))
        remove_icon()

    def request_exit():
        log("tray host request exit")
        k32.SetEvent(exit_request)
        post_main(0x0010)
        remove_icon()

    def remove_icon():
        if not state["added"]:
            return
        try:
            import win32gui
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (int(state["hwnd"]), 1))
        except Exception as e:
            log("tray host delete failed:", e)
        if state["hicon"]:
            try:
                import win32gui
                win32gui.DestroyIcon(state["hicon"])
            except Exception:
                pass
            state["hicon"] = None
        state["added"] = False
        k32.ResetEvent(visible)

    def add_icon():
        if state["added"]:
            k32.SetEvent(visible)
            return
        import win32con
        import win32gui
        hicon = None
        if os.path.exists(ICO_PATH):
            hicon = win32gui.LoadImage(
                0, ICO_PATH, win32con.IMAGE_ICON, 16, 16, win32con.LR_LOADFROMFILE,
            )
        if not hicon:
            hicon = win32gui.LoadIcon(0, 32512)
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        tip = APP_NAME
        try:
            if not state["announced"]:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (
                        int(state["hwnd"]), 1, flags | 0x10, WM_TRAY, hicon, tip,
                        "已最小化到托盘，单击图标可恢复", 0, tip, 0x11,
                    ))
                except Exception:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (
                        int(state["hwnd"]), 1, flags, WM_TRAY, hicon, tip,
                    ))
                state["announced"] = True
            else:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (
                    int(state["hwnd"]), 1, flags, WM_TRAY, hicon, tip,
                ))
        except Exception as e:
            log("tray host add failed:", e)
            if hicon:
                try:
                    win32gui.DestroyIcon(hicon)
                except Exception:
                    pass
            return
        state["hicon"] = hicon
        state["added"] = True
        k32.SetEvent(visible)
        log("tray icon added")

    def show_menu():
        if state["menu_open"]:
            return
        import win32con
        import win32gui
        state["menu_open"] = True
        menu = win32gui.CreatePopupMenu()
        cmd = 0
        try:
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1, "显示")
            win32gui.AppendMenu(menu, win32con.MF_STRING, 2, "退出")
            pos = win32gui.GetCursorPos()
            user32.SetForegroundWindow(int(state["hwnd"]))
            cmd = win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN | win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                pos[0], pos[1], 0, int(state["hwnd"]), None,
            ) or 0
            user32.PostMessageW(int(state["hwnd"]), win32con.WM_NULL, 0, 0)
        finally:
            state["menu_open"] = False
            win32gui.DestroyMenu(menu)
        if cmd == 1:
            request_show()
        elif cmd == 2:
            request_exit()

    show_msg = user32.RegisterWindowMessageW(_TRAY_MSG_SHOW)
    hide_msg = user32.RegisterWindowMessageW(_TRAY_MSG_HIDE)
    exit_msg = user32.RegisterWindowMessageW(_TRAY_MSG_EXIT)
    taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")

    def wndproc(hwnd, msg, wparam, lparam):
        try:
            if taskbar_msg and msg == taskbar_msg and state["added"]:
                state["added"] = False
                add_icon()
                return 0
            if msg == show_msg:
                add_icon()
                return 0
            if msg == hide_msg:
                remove_icon()
                return 0
            if msg == exit_msg or msg == 0x0002:
                remove_icon()
                user32.PostQuitMessage(0)
                return 0
            if msg == WM_TRAY:
                lp = int(lparam) & 0xFFFF
                if lp in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, 0x0400, 0x0401):
                    request_show()
                    return 0
                if lp in (WM_RBUTTONUP, 0x007B):
                    show_menu()
                    return 0
            if msg == 0x0113:
                if _find_main_window(user32):
                    state["missing"] = 0
                else:
                    state["missing"] += 1
                    if state["missing"] >= 2:
                        remove_icon()
                        user32.PostQuitMessage(0)
                return 0
        except Exception as e:
            log("tray host wndproc error:", e)
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    _tray_host_cb = _WNDPROC(wndproc)
    wc = _WNDCLASSW()
    wc.lpfnWndProc = ctypes.cast(_tray_host_cb, ctypes.c_void_p)
    wc.hInstance = k32.GetModuleHandleW(None)
    wc.lpszClassName = _TRAY_HOST_CLASS
    atom = user32.RegisterClassW(ctypes.byref(wc))
    if not atom and ctypes.get_last_error() not in (0, 1410):
        log("tray host register class failed err=", ctypes.get_last_error())
        return 1
    hwnd = user32.CreateWindowExW(
        0x08000080, _TRAY_HOST_CLASS, _TRAY_HOST_TITLE, 0x80000000,
        0, 0, 0, 0, None, None, wc.hInstance, None,
    )
    if not hwnd:
        log("tray host window failed err=", ctypes.get_last_error())
        return 1
    state["hwnd"] = int(hwnd)
    user32.SetTimer(hwnd, 1, 1000, None)
    log("tray host window ready")
    message = _MSG()
    while True:
        rc = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
        if rc == 0 or rc == -1:
            break
        user32.TranslateMessage(ctypes.byref(message))
        user32.DispatchMessageW(ctypes.byref(message))
    remove_icon()
    k32.CloseHandle(visible)
    k32.CloseHandle(show_request)
    k32.CloseHandle(exit_request)
    return 0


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


def clamp_sync_interval(value, fallback=DEFAULT_SYNC_INTERVAL_MINUTES):
    try:
        n = float(value)
    except Exception:
        return fallback
    if n != n or n in (float("inf"), float("-inf")):
        return fallback
    return max(SYNC_INTERVAL_MIN, min(SYNC_INTERVAL_MAX, int(n)))


def format_uptime(seconds):
    try:
        total = int(seconds)
    except Exception:
        return ""
    if total < 0:
        return ""
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return "%d天%d时%d分" % (days, hours, mins)
    if hours > 0:
        return "%d时%d分" % (hours, mins)
    if mins > 0:
        return "%d分%d秒" % (mins, secs)
    return "%d秒" % secs


def api(path, method="GET", payload=None, timeout=4.5):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(HTTP_BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _pythonw_for_exe(exe):
    if not exe:
        return exe
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        return exe
    if base.startswith("python") and base.endswith(".exe"):
        candidate = os.path.join(os.path.dirname(exe), "pythonw" + base[len("python"):])
        if os.path.exists(candidate):
            return candidate
        fallback = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(fallback):
            return fallback
    return exe


def _node_major_version(node_exe):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [node_exe, "-v"],
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=3,
        ).decode("utf-8", errors="replace").strip()
        m = re.match(r"v?(\d+)", out)
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _candidate_node_paths():
    candidates = []
    seen = set()

    def add(path):
        if not path:
            return
        norm = os.path.normcase(os.path.abspath(path))
        if norm not in seen and os.path.isfile(path):
            seen.add(norm)
            candidates.append(path)

    add(os.path.join(ROOT, "runtime", "node", "node.exe"))
    add(shutil.which("node"))
    env = os.environ
    for base in (
        env.get("ProgramFiles"),
        env.get("ProgramFiles(x86)"),
        os.path.join(env.get("LOCALAPPDATA", ""), "Programs") if env.get("LOCALAPPDATA") else None,
        os.path.join(env.get("LOCALAPPDATA", ""), "hermes") if env.get("LOCALAPPDATA") else None,
    ):
        if base:
            add(os.path.join(base, "nodejs", "node.exe"))
            add(os.path.join(base, "node", "node.exe"))
    for key in ("NVM_SYMLINK", "NODE_HOME"):
        if env.get(key):
            add(os.path.join(env[key], "node.exe"))
    if env.get("ProgramData"):
        add(os.path.join(env["ProgramData"], "chocolatey", "bin", "node.exe"))
    if env.get("USERPROFILE"):
        up = env["USERPROFILE"]
        add(os.path.join(up, ".volta", "bin", "node.exe"))
        add(os.path.join(up, "scoop", "apps", "nodejs", "current", "node.exe"))
        add(os.path.join(up, "scoop", "apps", "nodejs-lts", "current", "node.exe"))
    nvm_home = env.get("NVM_HOME") or (os.path.join(env["APPDATA"], "nvm") if env.get("APPDATA") else "")
    if nvm_home and os.path.isdir(nvm_home):
        try:
            for name in sorted(os.listdir(nvm_home), reverse=True):
                add(os.path.join(nvm_home, name, "node.exe"))
        except Exception:
            pass
    fnm_dirs = []
    if env.get("LOCALAPPDATA"):
        fnm_dirs.append((os.path.join(env["LOCALAPPDATA"], "fnm_multishells"), ("node.exe",)))
    if env.get("FNM_DIR"):
        fnm_dirs.append((os.path.join(env["FNM_DIR"], "node-versions"), ("installation", "node.exe")))
    if env.get("APPDATA"):
        fnm_dirs.append((os.path.join(env["APPDATA"], "fnm", "node-versions"), ("installation", "node.exe")))
    for root_dir, tail in fnm_dirs:
        if os.path.isdir(root_dir):
            try:
                for name in sorted(os.listdir(root_dir), reverse=True):
                    add(os.path.join(root_dir, name, *tail))
            except Exception:
                pass
    return candidates


def _pid_alive(pid):
    pid = int(pid or 0)
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = _kernel32()
    handle = k32.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        return k32.WaitForSingleObject(handle, 0) == 258
    finally:
        k32.CloseHandle(handle)


class BridgeServer:
    def __init__(self):
        self.proc = None
        self.external = False
        self.log_handle = None
        self.start_error = ""

    def health_info(self, timeout=0.5):
        try:
            return api("/api/health", timeout=timeout)
        except Exception:
            return None

    def healthy(self, timeout=0.5):
        return self.health_info(timeout=timeout) is not None

    def _bridge_pids(self):
        pids = set()
        try:
            import psutil
        except Exception:
            return pids
        target = os.path.normcase(os.path.join(ROOT, "server", "bridge.cjs"))
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (p.info.get("name") or "").lower()
                if not name.startswith("node"):
                    continue
                cmdline = " ".join(p.info.get("cmdline") or [])
                if target in os.path.normcase(cmdline):
                    pids.add(int(p.info["pid"]))
            except Exception:
                pass
        try:
            for conn in psutil.net_connections(kind="tcp"):
                laddr = getattr(conn, "laddr", None)
                if not laddr or getattr(laddr, "port", None) != 62010:
                    continue
                if conn.status != psutil.CONN_LISTEN or not conn.pid:
                    continue
                pids.add(int(conn.pid))
        except Exception as e:
            log("list bridge listeners failed:", e)
        pids.discard(os.getpid())
        return pids

    def _stop_stale_bridge(self):
        pids = self._bridge_pids()
        if not pids:
            return not self.healthy(0.2)
        stopped = False
        try:
            import psutil
        except Exception:
            return not self.healthy(0.2)
        no_such = getattr(psutil, "NoSuchProcess", None)
        for pid in pids:
            try:
                log("stopping outdated bridge pid=", pid)
                psutil.Process(pid).terminate()
                stopped = True
            except Exception as e:
                if no_such is not None and isinstance(e, no_such):
                    stopped = True
        if not stopped:
            return not self.healthy(0.2)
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

    def start(self, init_rate=None, init_loop=None, init_mute=None, init_popcorn_limit=None, init_sync_interval=None):
        self.start_error = ""
        info = self.health_info()
        if info is not None:
            parent = int(info.get("parentPid") or 0) if isinstance(info, dict) else 0
            same_version = isinstance(info, dict) and info.get("version") == BRIDGE_VERSION
            if same_version and parent and (parent == os.getpid() or _pid_alive(parent)):
                self.external = True
                log("bridge already running, reuse it")
                return True
            if not self._stop_stale_bridge():
                self.external = True
                log("outdated bridge running and could not replace, reuse it")
                return True
        candidates = _candidate_node_paths()
        node = None
        too_old = None
        for cand in candidates:
            major = _node_major_version(cand)
            if major >= 12:
                node = cand
                break
            if major > 0 and too_old is None:
                too_old = (cand, major)
        if not node and candidates and too_old is None:
            node = candidates[0]
        if not node:
            if too_old:
                log("node.exe version too old:", too_old[0], "v%s" % too_old[1])
                self.start_error = "检测到 Node.js v%d 版本过低，请安装 Node.js 12 或更高版本" % too_old[1]
            else:
                log("node.exe not found")
                self.start_error = "未找到 Node.js，请安装 Node.js 12+ 后重启"
            return False
        bridge_log = os.path.join(LOG_DIR, "bridge.log")
        _rotate_log_if_large(bridge_log)
        self.log_handle = open(bridge_log, "a", encoding="utf-8", errors="replace")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        env = os.environ.copy()
        env["GB_PARENT_PID"] = str(os.getpid())
        if init_rate is not None:
            env["GB_INIT_RATE"] = str(init_rate)
        if init_loop is not None:
            env["GB_INIT_LOOP"] = "1" if init_loop else "0"
        if init_mute is not None:
            env["GB_INIT_MUTE"] = "1" if init_mute else "0"
        if init_popcorn_limit is not None:
            env["GB_INIT_POPCORN_LIMIT"] = str(init_popcorn_limit)
        if init_sync_interval is not None:
            env["GB_INIT_SYNC_INTERVAL_MINUTES"] = str(init_sync_interval)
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
        self._hook_source = None
        self._closed_hits = 0
        self._attach_block_until = 0.0

    def emit(self, kind, text):
        self.events.put((kind, text))

    def _hook_source_text(self):
        if self._hook_source is None:
            path = os.path.join(ROOT, "frida", "hook_nofilter.js")
            with open(path, "r", encoding="utf-8") as f:
                self._hook_source = f.read()
        return self._hook_source

    def run(self):
        try:
            t_import = time.perf_counter()
            import frida
            log("timing import_frida ms=%.0f" % ((time.perf_counter() - t_import) * 1000))
            import psutil
            self.frida = frida
            self.psutil = psutil
        except Exception as e:
            self.emit("inject_error", "缺少依赖: %s" % e)
            log("import frida/psutil failed:", e)
            return
        try:
            self._hook_source_text()
        except Exception as e:
            log("read hook script failed:", e)

        self.emit("inject", "注入器已启动")
        while not self.stop_event.is_set():
            try:
                # 新版微信进程名是 Weixin.exe，经典版是 WeChat.exe。
                t_find = time.perf_counter()
                main_pids = self.find_main_pids(_WECHAT_HOSTS)
                find_ms = (time.perf_counter() - t_find) * 1000
                if main_pids is None:
                    log("process snapshot failed, skip poll")
                    self.stop_event.wait(0.5)
                    continue
                main_set = set(main_pids)
                for pid in list(self.failed.keys()):
                    if pid not in main_set:
                        self.failed.pop(pid, None)
                had_sessions = bool(self.sessions)
                detached_now = False
                for pid in list(self.sessions.keys()):
                    if pid not in main_set or not self.alive(pid):
                        self.detach(pid)
                        detached_now = True
                if had_sessions and not self.sessions:
                    self.emit("inject_detached", None)
                if detached_now:
                    self.stop_event.wait(0.5)
                    continue
                now = time.time()
                if now < self._attach_block_until:
                    self.stop_event.wait(0.5)
                    continue
                pending = []
                for pid in main_pids:
                    if self.stop_event.is_set():
                        break
                    if pid in self.sessions:
                        continue
                    fail_info = self.failed.get(pid)
                    if fail_info and now < fail_info[1]:
                        continue
                    pending.append(pid)
                if pending:
                    log(
                        "timing find_pids ms=%.0f count=%d pending=%d"
                        % (find_ms, len(main_pids), len(pending))
                    )
                for pid in pending:
                    if self.stop_event.is_set():
                        break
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
        except Exception as e:
            no_such = getattr(self.psutil, "NoSuchProcess", None)
            if no_such is not None and isinstance(e, no_such):
                return False
            if os.name == "nt":
                return _pid_alive(pid)
            return False

    def find_main_pids(self, parents=_WECHAT_HOSTS):
        """Return WeChatAppEx main process pids launched by the given host processes."""
        wanted = set(parents)
        rows = _snapshot_processes(strict=True)
        if rows is None:
            return None
        names = {pid: name for pid, _ppid, name in rows}
        out = []
        for pid, ppid, name in rows:
            if name != "wechatappex.exe":
                continue
            if names.get(ppid, "") not in wanted:
                continue
            if _is_wxwork_process(pid):
                continue
            out.append(int(pid))
        return out

    @staticmethod
    def _version_from_path(path):
        if not path:
            return 0
        lower = path.lower()
        idx = lower.find("radiumwmpf")
        if idx != -1:
            tail = path[idx + len("radiumwmpf"):]
            m = re.search(r"[\\/](\d+)(?:[\\/]|$)", tail)
            if m:
                return int(m.group(1))
            m = re.search(r"(\d+)", tail)
            return int(m.group(1)) if m else 0
        m = re.search(r"(\d+)", path)
        return int(m.group(1)) if m else 0

    @classmethod
    def _version_from_cmdline(cls, cmdline):
        if not cmdline:
            return 0
        for i, arg in enumerate(cmdline):
            text = str(arg or "").strip()
            low = text.lower()
            if low.startswith("--flue-runtime-dir="):
                val = text.split("=", 1)[1].strip().strip('"')
                ver = cls._version_from_path(val)
                if ver > 0:
                    return ver
            elif low == "--flue-runtime-dir" and i + 1 < len(cmdline):
                val = str(cmdline[i + 1] or "").strip().strip('"')
                ver = cls._version_from_path(val)
                if ver > 0:
                    return ver
        for arg in cmdline:
            text = str(arg or "")
            if "radiumwmpf" in text.lower():
                ver = cls._version_from_path(text)
                if ver > 0:
                    return ver
        return 0

    def version_for(self, pid):
        exe = _process_image_path(pid)
        ver = self._version_from_path(exe)
        if ver > 0:
            return ver
        try:
            cmdline = self.psutil.Process(int(pid)).cmdline()
        except Exception:
            cmdline = None
        return self._version_from_cmdline(cmdline)

    def _detect_version_from_session(self, session):
        probe_src = (
            "(function(){"
            "var names=['flue.dll','WeChatAppEx.exe','WeChatAppEx','WeChatAppEx Framework'];"
            "var tries=0;"
            "function check(){"
            "for(var i=0;i<names.length;i++){"
            "var m=Process.findModuleByName(names[i]);"
            "if(m&&m.path){"
            "var ml=m.path.toLowerCase();"
            "if(/radiumwmpf[\\\\/]+\\d+/.test(ml)||ml.indexOf('radiumwmpf')===-1||tries>=25){"
            "send({type:'wmpf-module-path',name:m.name,path:m.path});"
            "return;"
            "}"
            "}"
            "}"
            "tries++;"
            "if(tries>=25){send({type:'wmpf-module-path',name:'',path:''});return;}"
            "setTimeout(check,100);"
            "}"
            "check();"
            "})();"
        )
        state = {"done": False, "path": "", "name": ""}

        def on_msg(message, data):
            payload = message.get("payload")
            if isinstance(payload, dict) and payload.get("type") == "wmpf-module-path":
                state["name"] = str(payload.get("name") or "")
                state["path"] = str(payload.get("path") or "")
                state["done"] = True
            elif message.get("type") == "error":
                state["done"] = True

        script = None
        try:
            script = session.create_script(probe_src)
            script.on("message", on_msg)
            script.load()
            deadline = time.time() + 3.2
            while not state["done"] and time.time() < deadline and not self.stop_event.is_set():
                self.stop_event.wait(0.05)
        except Exception as e:
            log("module version probe error:", e)
        finally:
            if script is not None:
                try:
                    script.unload()
                except Exception:
                    pass
        ver = self._version_from_path(state["path"])
        if ver > 0:
            log("resolved wmpf version from module", state["name"], state["path"], "->", ver)
        return ver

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
        phase = "version"
        phase_t = time.perf_counter()
        try:
            version = self.version_for(pid)
            phase = "attach"
            phase_t = time.perf_counter()
            session = self.frida.get_local_device().attach(pid)
            log("timing attach pid=%d ms=%.0f" % (pid, (time.perf_counter() - phase_t) * 1000))
            if version <= 0:
                phase = "version-probe"
                phase_t = time.perf_counter()
                version = self._detect_version_from_session(session)
                log("timing version-probe pid=%d wmpf=%d ms=%.0f" % (pid, version, (time.perf_counter() - phase_t) * 1000))
            cfg = self.load_config_for(session, version)
            source = self._hook_source_text().replace("@@CONFIG@@", json.dumps(cfg, ensure_ascii=False))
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
            phase = "script.load"
            phase_t = time.perf_counter()
            script.load()
            log("timing script.load pid=%d ms=%.0f" % (pid, (time.perf_counter() - phase_t) * 1000))
            phase = "hook-ready"
            phase_t = time.perf_counter()
            deadline = time.time() + 11.0
            while not hook_ready.is_set() and time.time() < deadline and not self.stop_event.is_set():
                self.stop_event.wait(0.05)
            log("timing hook-ready pid=%d ms=%.0f" % (pid, (time.perf_counter() - phase_t) * 1000))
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
            log(
                "timing failed phase=%s pid=%d ms=%.0f"
                % (phase, pid, (time.perf_counter() - phase_t) * 1000)
            )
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


_NATIVE_CRASH_CODES = {
    3221225477,  # 0xC0000005
    3221226505,  # 0xC0000409
    -1073741819,
    -1073740791,
}


class InjectorHost:
    """Run Frida injection in a child process so a native crash keeps the window up."""

    def __init__(self, events, stop_event):
        self.events = events
        self.stop_event = stop_event
        self.proc = None
        self._proc_lock = threading.Lock()
        self._thread = None
        self._restart_delay = 2.0
        self._stop_event_name = (
            "Local\\GreenBubbleDramaSpeed_InjectorStop_%d_%d" % (os.getpid(), id(self))
            if os.name == "nt" else ""
        )
        self._stop_event_handle = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="injector-host", daemon=True)
        self._thread.start()

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()

    def _ensure_stop_event(self):
        if os.name != "nt" or not self._stop_event_name:
            return
        k32 = _kernel32()
        if not self._stop_event_handle:
            self._stop_event_handle = k32.CreateEventW(None, True, False, self._stop_event_name)
        if self._stop_event_handle:
            k32.ResetEvent(self._stop_event_handle)

    def _signal_child_stop(self):
        if os.name == "nt" and self._stop_event_handle:
            try:
                _kernel32().SetEvent(self._stop_event_handle)
            except Exception:
                pass

    def _close_stop_event(self):
        handle = self._stop_event_handle
        self._stop_event_handle = None
        if handle and os.name == "nt":
            try:
                _kernel32().CloseHandle(handle)
            except Exception:
                pass

    def join(self, timeout=1.5):
        self.stop_event.set()
        with self._proc_lock:
            self._signal_child_stop()
            proc = self.proc
        if proc is not None and proc.poll() is None:
            graceful_wait = min(0.9, max(0.2, float(timeout or 1.5) * 0.6))
            try:
                proc.wait(timeout=graceful_wait)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.3)
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout)
        with self._proc_lock:
            self._close_stop_event()

    def _spawn(self):
        with self._proc_lock:
            if self.stop_event.is_set():
                return None
            self._ensure_stop_event()
        env = os.environ.copy()
        env["GB_INJECTOR_PARENT"] = str(os.getpid())
        if self._stop_event_name:
            env["GB_INJECTOR_STOP_EVENT"] = self._stop_event_name
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
        return subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--injector"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )

    def _run(self):
        while not self.stop_event.is_set():
            try:
                proc = self._spawn()
            except Exception as e:
                log("injector spawn failed:", e)
                self.events.put(("inject_error", "注入进程启动失败: %s" % e))
                if self.stop_event.wait(self._restart_delay):
                    return
                self._restart_delay = min(15.0, self._restart_delay * 2)
                continue
            if proc is None:
                return
            with self._proc_lock:
                if self.stop_event.is_set():
                    try:
                        proc.terminate()
                        proc.wait(timeout=0.3)
                    except Exception:
                        pass
                    try:
                        proc.stdout.close()
                    except Exception:
                        pass
                    return
                self.proc = proc
            started_at = time.monotonic()
            log("injector started pid=", proc.pid)
            try:
                for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        log("injector:", line)
                        continue
                    if isinstance(msg, dict) and msg.get("kind"):
                        self.events.put((msg.get("kind"), msg.get("text")))
            except Exception as e:
                log("injector read failed:", e)
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
            code = proc.wait()
            with self._proc_lock:
                self.proc = None
            if self.stop_event.is_set():
                return
            if time.monotonic() - started_at >= 60.0:
                self._restart_delay = 2.0
            log("injector exited code=", code)
            self.events.put(("inject_detached", None))
            if code in _NATIVE_CRASH_CODES:
                text = "注入模块崩溃，窗口已保留，正在重新挂接"
            else:
                text = "注入进程已退出 (%s)，正在重新挂接" % code
            self.events.put(("inject_error", text))
            if self.stop_event.wait(self._restart_delay):
                return
            self._restart_delay = min(15.0, self._restart_delay * 2)


def _injector_process_main():
    parent = int(os.environ.get("GB_INJECTOR_PARENT") or "0")
    stop_name = os.environ.get("GB_INJECTOR_STOP_EVENT") or ""
    stop_event = threading.Event()
    events = queue.Queue()

    def watch_parent():
        stop_handle = None
        if os.name == "nt" and stop_name:
            try:
                stop_handle = _kernel32().OpenEventW(0x00100000, False, stop_name)
            except Exception:
                stop_handle = None
        try:
            while not stop_event.is_set():
                if stop_handle:
                    if _kernel32().WaitForSingleObject(stop_handle, 500) == 0:
                        stop_event.set()
                        events.put((None, None))
                        return
                elif stop_event.wait(0.5):
                    return
                if parent and not _pid_alive(parent):
                    stop_event.set()
                    events.put((None, None))
                    return
        finally:
            if stop_handle:
                try:
                    _kernel32().CloseHandle(stop_handle)
                except Exception:
                    pass

    threading.Thread(target=watch_parent, daemon=True).start()
    injector = Injector(events, stop_event)
    injector.start()
    while not stop_event.is_set():
        try:
            kind, text = events.get(timeout=0.3)
        except queue.Empty:
            if not injector.is_alive():
                break
            continue
        if kind is None:
            continue
        payload = (json.dumps({"kind": kind, "text": text}, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            view = memoryview(payload)
            while view:
                written = os.write(1, view)
                if written <= 0:
                    raise OSError("short stdout write")
                view = view[written:]
        except Exception:
            stop_event.set()
            break
    stop_event.set()
    injector.join(timeout=2)
    return 0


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
        self.sync_interval_minutes = clamp_sync_interval(
            self.cfg.get("sync_interval_minutes", DEFAULT_SYNC_INTERVAL_MINUTES),
            DEFAULT_SYNC_INTERVAL_MINUTES,
        )
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.status_busy = False
        self._rate_gen = 0
        self._loop_gen = 0
        self._mute_gen = 0
        self._popcorn_limit_gen = 0
        self._sync_interval_gen = 0
        self._initial_rate_pending = False
        self._initial_loop_pending = False
        self._initial_mute_pending = False
        self._initial_popcorn_limit_pending = False
        self._initial_sync_interval_pending = False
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
            "popcornLimit": self.popcorn_limit,
            "syncIntervalMinutes": self.sync_interval_minutes,
            "windows": [],
        }
        self.rate_buttons = {}
        self._drag_origin = None
        self._drag_native_sent = False
        self._drag_start_pos = None
        self._limit_drag_start_pos = None
        self._bridge_start_pending = True
        self._window_scan_busy = False
        self._reload_busy = False
        self._in_tray = False
        self._tray_seq = 0
        self._tray_added = False
        self._tray_hicon = None
        self._tray_host_lock = threading.Lock()
        self._hwnd = None
        self._old_wndproc = None
        self._wndproc_ref = None
        self._wm_show_app = 0
        self.profiles_data = load_profiles()
        self.manual_profiles = {}
        self._avatar_fetching = {}
        self._tk_avatars = {}
        self._slot_meta = {}
        self._profile_dialog = None
        self._limit_dialog = None

        self.bridge = BridgeServer()
        self.injector = InjectorHost(self.events, self.stop_event)

        self.build_ui()
        self._install_window_hooks()
        self.injector.start()
        threading.Thread(target=self._start_bridge_bg, daemon=True).start()
        self.restore_position()

        self.hotkeys = HotkeyThread(self.on_hotkey, self.on_hotkey_status)
        self.hotkeys.start()

        self.root.after(100, self.poll_events)
        self.root.after(200, self.poll_drama_window)
        self.root.after(200, self.poll_tray_requests)
        self.root.after(500, self.refresh_status)
        if is_admin():
            threading.Thread(target=self._ensure_tray_host, daemon=True).start()

    # ---- UI ----
    def build_ui(self):
        r = self.root
        r.title(APP_NAME)
        self._apply_window_icon(r)
        r.configure(bg=COLORS["bg"])
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        self._win_width = 700
        self._win_height = None

        header = tk.Frame(r, bg=COLORS["bg"], height=30)
        header.pack(fill="x", padx=10, pady=(8, 0))
        title = tk.Label(header, text=APP_NAME, bg=COLORS["bg"], fg=COLORS["text"],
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

        self.reload_btn = tk.Button(
            header, text="重启", command=self.reload_videos, width=6,
            bg=COLORS["btn"], fg=COLORS["text"],
            activebackground=COLORS["active"], activeforeground="#ffffff",
            relief="flat", bd=0, highlightthickness=0, cursor="hand2",
            font=("Microsoft YaHei UI", 9),
        )
        self.reload_btn.pack(side="right", padx=(0, 6), ipady=2)

        sync_box = tk.Frame(header, bg=COLORS["bg"])
        sync_box.pack(side="right", padx=(0, 8))
        sync_lbl = tk.Label(
            sync_box, text="保活", bg=COLORS["bg"], fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 8),
        )
        sync_lbl.pack(side="left")
        self.sync_interval_var = tk.StringVar(value=str(self.sync_interval_minutes))
        self.sync_interval_entry = tk.Entry(
            sync_box, textvariable=self.sync_interval_var, width=4, justify="center",
            bg=COLORS["panel"], fg=COLORS["green"], insertbackground=COLORS["green"],
            relief="flat", bd=0, font=("Consolas", 10, "bold"),
        )
        self.sync_interval_entry.pack(side="left", padx=(3, 2), ipady=1)
        self.sync_interval_entry.bind("<Return>", self.apply_sync_interval_entry)
        self.sync_interval_entry.bind("<KP_Enter>", self.apply_sync_interval_entry)
        self.sync_interval_entry.bind("<FocusIn>", lambda e: self.sync_interval_entry.select_range(0, "end"))
        self.sync_interval_entry.bind("<FocusOut>", self.on_sync_interval_focus_out)
        self.sync_interval_entry.bind("<Escape>", self.cancel_sync_interval_entry)
        sync_unit = tk.Label(
            sync_box, text="分", bg=COLORS["bg"], fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 8),
        )
        sync_unit.pack(side="left")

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

        for widget in (r, header, title, sync_box, sync_lbl, sync_unit,
                       hint, self.script_label, self.window_label, self.restart_label,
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
        self._drag_origin = (event.x_root, event.y_root)
        self._drag_native_sent = False

    def on_drag(self, event):
        origin = self._drag_origin
        if not origin or self._drag_native_sent:
            return
        if (
            abs(event.x_root - origin[0]) <= DRAG_CLICK_SLOP
            and abs(event.y_root - origin[1]) <= DRAG_CLICK_SLOP
        ):
            return
        self._drag_native_sent = True
        self._begin_native_drag()

    def _begin_native_drag(self):
        hwnd = self._hwnd
        if not hwnd:
            return
        try:
            user32 = _user32()
            user32.ReleaseCapture()
            user32.SendMessageW(int(hwnd), WM_NCLBUTTONDOWN, HTCAPTION, 0)
        except Exception as e:
            log("native drag failed:", e)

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
            if self._in_tray:
                return
            hwnd = self._hwnd
            if hwnd and os.name == "nt" and _user32().IsIconic(int(hwnd)):
                return
            x, y = int(self.root.winfo_x()), int(self.root.winfo_y())
            if x <= -10000 or y <= -10000:
                return
            self.cfg["position"] = [x, y]
            save_config(self.cfg)
        except Exception as e:
            log("save_position error:", e)

    # ---- actions ----
    def _current_gens(self):
        return self._rate_gen, self._loop_gen, self._mute_gen, self._popcorn_limit_gen, self._sync_interval_gen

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

    def reload_videos(self):
        if self._closing or self._reload_busy:
            return
        self._reload_busy = True
        self.reload_btn.configure(text="重启中", state="disabled")
        gens = self._current_gens()
        threading.Thread(target=self._reload_videos_bg, args=(gens,), daemon=True).start()

    def _reload_videos_bg(self, gens):
        try:
            result = api("/api/reload", "POST", {}, timeout=6.0)
            self.events.put(("reload_done", (True, gens, result)))
        except Exception as e:
            log("reload videos failed:", e)
            self.events.put(("reload_done", (False, gens, str(e))))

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

    def apply_saved_sync_interval(self):
        self.set_sync_interval(self.sync_interval_minutes, save=False, clear_initial=True)

    def _refresh_sync_interval_entry(self, force=False):
        try:
            if force or self.root.focus_get() is not self.sync_interval_entry:
                self.sync_interval_var.set(str(self.sync_interval_minutes))
        except Exception:
            self.sync_interval_var.set(str(self.sync_interval_minutes))

    def _parse_sync_interval_text(self):
        raw = self.sync_interval_var.get().strip()
        val = int(float(raw))
        if val < SYNC_INTERVAL_MIN or val > SYNC_INTERVAL_MAX:
            raise ValueError("out of range")
        return val

    def on_sync_interval_focus_out(self, event=None):
        try:
            val = self._parse_sync_interval_text()
        except Exception:
            self._refresh_sync_interval_entry(force=True)
            return
        if val != self.sync_interval_minutes:
            self.set_sync_interval(val, save=True, force_entry=True)
        else:
            self._refresh_sync_interval_entry(force=True)

    def cancel_sync_interval_entry(self, event=None):
        self._refresh_sync_interval_entry(force=True)
        self.root.focus_set()
        return "break"

    def apply_sync_interval_entry(self, event=None):
        try:
            val = self._parse_sync_interval_text()
        except Exception:
            self._refresh_sync_interval_entry(force=True)
            self.root.focus_set()
            return "break"
        self.set_sync_interval(val, save=True, force_entry=True)
        self.root.focus_set()
        return "break"

    def set_sync_interval(self, value, save=True, clear_initial=False, force_entry=True):
        value = clamp_sync_interval(value, self.sync_interval_minutes)
        self._sync_interval_gen += 1
        gens = self._current_gens()
        self.sync_interval_minutes = value
        if isinstance(self.last_status, dict):
            self.last_status["syncIntervalMinutes"] = value
        self._refresh_sync_interval_entry(force=force_entry)
        if save:
            self.cfg["sync_interval_minutes"] = value
            save_config(self.cfg)
        threading.Thread(
            target=self._set_sync_interval_bg,
            args=(value, gens, clear_initial),
            daemon=True,
        ).start()

    def _set_sync_interval_bg(self, value, gens, clear_initial=False):
        try:
            result = api("/api/sync_interval", "POST", {"minutes": value})
            self.events.put(("status", (*gens, result)))
        except Exception as e:
            log("set sync_interval failed:", e)
        finally:
            if clear_initial:
                self.events.put(("initial_sync_interval_done", None))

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
        if self._closing:
            return
        if self._bridge_start_pending:
            self.root.after(300, self.refresh_status)
            return
        if not self.status_busy:
            self.status_busy = True
            gens = self._current_gens()
            threading.Thread(target=self._refresh_status_bg, args=(gens,), daemon=True).start()
        self.root.after(1000, self.refresh_status)

    def _start_bridge_bg(self):
        ok = False
        started = time.perf_counter()
        try:
            ok = bool(self.bridge.start(
                init_rate=self.rate,
                init_loop=self.loop,
                init_mute=self.mute,
                init_popcorn_limit=self.popcorn_limit,
                init_sync_interval=self.sync_interval_minutes,
            ))
        except Exception as e:
            log("bridge start error:", e)
            ok = False
        log("timing bridge.start ms=%.0f ok=%s" % ((time.perf_counter() - started) * 1000, ok))
        if self._closing:
            self.bridge.stop()
            return
        self.events.put(("bridge_ready", ok))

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
                if kind == "hide_to_tray":
                    self.hide_to_tray()
                elif kind == "restore_from_tray":
                    self.restore_from_tray()
                elif kind == "show_tray_menu":
                    self._show_tray_menu()
                elif kind == "bridge_ready":
                    self._bridge_start_pending = False
                    if self._closing:
                        pass
                    elif not data:
                        self._bridge_down = True
                        err_hint = self.bridge.start_error or "请确认已安装 Node.js（12+），并查看 logs/bridge.log"
                        self.state_label.configure(text="后台服务未运行", fg="#ff8a80")
                        self.detail_label.configure(text=err_hint, fg=COLORS["muted"])
                        self.update_status_line()
                        if not self._closing:
                            messagebox.showerror(
                                APP_NAME,
                                "后台服务启动失败。\n%s" % err_hint,
                            )
                    else:
                        self._bridge_down = False
                        self._initial_rate_pending = True
                        self._initial_loop_pending = True
                        self._initial_mute_pending = True
                        self._initial_popcorn_limit_pending = True
                        self._initial_sync_interval_pending = True
                        self.apply_saved_rate()
                        self.apply_saved_loop()
                        self.apply_saved_mute()
                        self.apply_saved_popcorn_limit()
                        self.apply_saved_sync_interval()
                elif kind == "drama_windows":
                    self._apply_drama_windows(data)
                elif kind == "initial_rate_done":
                    self._initial_rate_pending = False
                elif kind == "initial_loop_done":
                    self._initial_loop_pending = False
                elif kind == "initial_mute_done":
                    self._initial_mute_pending = False
                elif kind == "initial_popcorn_limit_done":
                    self._initial_popcorn_limit_pending = False
                elif kind == "initial_sync_interval_done":
                    self._initial_sync_interval_pending = False
                elif kind == "hotkey":
                    self.adjust(data)
                elif kind == "hotkey_status":
                    self.hotkey_label.configure(
                        text=("Ctrl+Alt+↑/↓ 每次 0.1 · Ctrl+Alt+0 重置" if data else "快捷键注册失败（可能被其他软件占用）"))
                elif kind == "status" and data:
                    self._bridge_down = False
                    r_gen, l_gen, m_gen, p_gen, s_gen, status = data
                    self.apply_status(r_gen, l_gen, m_gen, p_gen, s_gen, status)
                elif kind == "reload_done" and data:
                    self._reload_busy = False
                    if hasattr(self, "reload_btn"):
                        self.reload_btn.configure(text="重启", state="normal")
                    ok, gens, payload = data
                    if ok and isinstance(payload, dict):
                        self._bridge_down = False
                        if int(payload.get("reloaded") or 0) > 0:
                            msg = "已重新加载视频"
                            fg = COLORS["green"]
                        elif int(payload.get("miniapps") or 0) > 0:
                            msg = "当前窗口暂无可重启的视频"
                            fg = "#ffd166"
                        else:
                            msg = "暂无已连接的短剧窗口"
                            fg = "#ffd166"
                        if not self._notice_sticky:
                            self._notice_until = time.monotonic() + 3.0
                        self.apply_status(*gens, payload)
                        if not self._notice_sticky:
                            self.detail_label.configure(text=msg, fg=fg)
                    else:
                        if not self._notice_sticky:
                            self._notice_until = time.monotonic() + 4.0
                            self.detail_label.configure(text="重启视频失败，请检查后台服务", fg="#ff8a80")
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
                    text = str(data)
                    if text.startswith("已注入"):
                        self._notice_sticky = False
                        self._notice_until = time.monotonic() + 3.5
                        first_ready = self._ready_at is None
                        self.script_state = "ready"
                        if first_ready or not self.last_status.get("connected"):
                            self._ready_at = time.monotonic()
                            if first_ready and self._window_checked:
                                self._open_when_ready = self._window_open
                        self.detail_label.configure(text=text, fg=COLORS["muted"])
                    else:
                        if self.script_state == "error":
                            self.script_state = "starting"
                        if not self._notice_sticky and time.monotonic() >= self._notice_until:
                            self._notice_until = time.monotonic() + 3.5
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
        except Exception as e:
            log("poll_events error:", e)
        if not self._closing:
            self.root.after(50, self.poll_events)

    def poll_drama_window(self):
        if not self._window_scan_busy and not self._closing:
            self._window_scan_busy = True
            threading.Thread(target=self._scan_drama_windows_bg, daemon=True).start()
        if not self._closing:
            self.root.after(800, self.poll_drama_window)

    def _scan_drama_windows_bg(self):
        try:
            fg_rects, bg_count = inspect_drama_windows()
            self.events.put(("drama_windows", (fg_rects, bg_count)))
        except Exception as e:
            log("scan drama windows failed:", e)
            self.events.put(("drama_windows", ([], 0)))
        finally:
            self._window_scan_busy = False

    def _apply_drama_windows(self, data):
        if self._closing or not data:
            return
        fg_rects, bg_count = data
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

    def apply_status(self, r_gen, l_gen, m_gen, p_gen, s_gen, status):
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
        if "syncIntervalMinutes" in status:
            server_mins = clamp_sync_interval(status.get("syncIntervalMinutes", self.sync_interval_minutes), self.sync_interval_minutes)
            if s_gen == self._sync_interval_gen and not self._initial_sync_interval_pending and server_mins != self.sync_interval_minutes:
                self.sync_interval_minutes = server_mins
                self._refresh_sync_interval_entry(force=False)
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
        if abs(event.x_root - start[0]) <= DRAG_CLICK_SLOP and abs(event.y_root - start[1]) <= DRAG_CLICK_SLOP:
            self._open_popcorn_limit_dialog()

    def _on_slot_press(self, event):
        self._drag_start_pos = (event.x_root, event.y_root)
        self.start_drag(event)

    def _on_slot_release(self, event, idx):
        start = self._drag_start_pos
        self._drag_start_pos = None
        if not start:
            return
        if abs(event.x_root - start[0]) <= DRAG_CLICK_SLOP and abs(event.y_root - start[1]) <= DRAG_CLICK_SLOP:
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
                uptime_txt = ""
                if w.get("uptimeSec") is not None:
                    uptime_txt = format_uptime(w.get("uptimeSec"))
                elif w.get("startedAt"):
                    try:
                        uptime_txt = format_uptime(max(0, int(time.time() - float(w["startedAt"]) / 1000.0)))
                    except Exception:
                        uptime_txt = ""
                if uptime_txt:
                    text = "%s %s" % (text, uptime_txt)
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

    def _toplevel_hwnd(self):
        user32 = _user32()
        hwnd = int(self.root.winfo_id())
        root = user32.GetAncestor(hwnd, GA_ROOT)
        return int(root or hwnd)

    def _install_window_hooks(self):
        if os.name != "nt":
            return
        try:
            user32 = _user32()
            self._hwnd = self._toplevel_hwnd()
            self._wm_show_app = int(user32.RegisterWindowMessageW(_WM_SHOW_APP_NAME) or 0)
            self._wndproc_ref = _WNDPROC(self._wndproc)
            old = user32._get_wnd_long_ptr(self._hwnd, GWLP_WNDPROC)
            if not old:
                log("window proc missing hwnd=", self._hwnd)
                self._hwnd = None
                return
            self._old_wndproc = old
            user32._set_wnd_long_ptr(
                self._hwnd, GWLP_WNDPROC, ctypes.cast(self._wndproc_ref, ctypes.c_void_p),
            )
            _allow_lower_privilege_messages(self._hwnd)
            inner = int(self.root.winfo_id())
            if inner and inner != int(self._hwnd):
                _allow_lower_privilege_messages(inner)
        except Exception as e:
            log("install window hooks failed:", e)
            self._old_wndproc = None
            self._hwnd = None

    def _uninstall_window_hooks(self):
        old = self._old_wndproc
        hwnd = self._hwnd
        self._old_wndproc = None
        if not old or not hwnd:
            return
        try:
            _user32()._set_wnd_long_ptr(int(hwnd), GWLP_WNDPROC, old)
        except Exception as e:
            log("uninstall window hooks failed:", e)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        # Never call Tkinter/Tcl APIs (like root.after) inside a WINFUNCTYPE WndProc:
        # doing so inside Tcl_DoOneEvent clears _tkinter's tcl_tstate and aborts the process.
        try:
            if msg == WM_SYSCOMMAND and (int(wparam) & 0xFFF0) == SC_MINIMIZE:
                self.events.put(("hide_to_tray", None))
                return 0
            if msg == WM_TRAY:
                lp = int(lparam) & 0xFFFF
                if lp in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.events.put(("restore_from_tray", None))
                    return 0
                if lp == WM_RBUTTONUP:
                    self.events.put(("show_tray_menu", None))
                    return 0
            if self._wm_show_app and msg == self._wm_show_app:
                self.events.put(("restore_from_tray", None))
                return 0
        except Exception as e:
            log("wndproc error:", e)
        old = self._old_wndproc
        if not old:
            return 0
        return _user32().CallWindowProcW(old, hwnd, msg, wparam, lparam)

    def _ensure_tray_host(self):
        with self._tray_host_lock:
            if _find_tray_host():
                return True
            if not _spawn_medium_process("--tray-host"):
                return False
            deadline = time.time() + 5
            while time.time() < deadline:
                if _find_tray_host():
                    log("tray host ready")
                    return True
                time.sleep(0.05)
            log("tray host did not appear")
            return False

    def hide_to_tray(self, attempt=0, seq=None):
        if self._closing or self._in_tray:
            return
        if attempt == 0:
            self._tray_seq += 1
            seq = self._tray_seq
        elif seq != self._tray_seq:
            return
        if is_admin():
            if not _find_tray_host():
                if attempt == 0:
                    threading.Thread(target=self._ensure_tray_host, daemon=True).start()
                if attempt < 25:
                    self.root.after(200, lambda n=attempt + 1, s=seq: self.hide_to_tray(n, s))
                    return
                log("tray host unavailable")
                try:
                    self.root.iconify()
                except Exception:
                    pass
                return
            if not _post_tray_host("show") or not _wait_tray_visible():
                log("tray icon was not shown")
                _post_tray_host("hide")
                try:
                    self.root.iconify()
                except Exception:
                    pass
                return
            self._in_tray = True
            try:
                self.root.withdraw()
            except Exception as e:
                log("withdraw failed:", e)
                self._in_tray = False
                _post_tray_host("hide")
            return
        try:
            self._ensure_tray_icon()
        except Exception as e:
            log("hide to tray failed:", e)
            return
        self._in_tray = True
        try:
            self.root.withdraw()
        except Exception as e:
            log("withdraw failed:", e)
            self._in_tray = False
            self._remove_tray_icon()

    def poll_tray_requests(self):
        if self._closing:
            return
        try:
            if _consume_tray_request(_TRAY_REQUEST_EXIT):
                log("tray exit request")
                self.on_close()
                return
            if _consume_tray_request(_TRAY_REQUEST_SHOW):
                log("tray show request")
                self.restore_from_tray()
        except Exception as e:
            log("tray request poll failed:", e)
        if not self._closing:
            self.root.after(200, self.poll_tray_requests)

    def _ensure_on_screen(self):
        try:
            self.root.update_idletasks()
            x, y = int(self.root.winfo_x()), int(self.root.winfo_y())
            vx1, vy1, vx2, vy2 = self._virtual_screen_bounds()
            w = max(1, int(self.root.winfo_width() or getattr(self, "_win_width", 700)))
            h = max(1, int(self.root.winfo_height() or getattr(self, "_win_height", None) or 160))
            if x < vx1 - 50 or x > vx2 - 50 or y < vy1 - 20 or y > vy2 - 50:
                nx = max(vx1, min(vx2 - w, vx2 - w - 40))
                ny = max(vy1 + 20, min(vy2 - h, 80))
                self.root.geometry("+%d+%d" % (nx, ny))
        except Exception:
            pass

    def restore_from_tray(self):
        if self._closing:
            return
        was_in_tray = self._in_tray
        self._tray_seq += 1
        self._in_tray = False
        _consume_tray_request(_TRAY_REQUEST_SHOW)
        _post_tray_host("hide")
        try:
            self.root.deiconify()
            self._ensure_on_screen()
            self.root.lift()
            try:
                self.root.focus_force()
            except Exception:
                pass
            hwnd = self._hwnd or self._toplevel_hwnd()
            _bring_to_front(hwnd)
            if was_in_tray:
                log("restored from tray")
        except Exception as e:
            log("restore from tray failed:", e)
        self._remove_tray_icon()

    def _ensure_tray_icon(self):
        if self._tray_added or not self._hwnd:
            return
        import win32con
        import win32gui
        hicon = None
        owned = False
        if os.path.exists(ICO_PATH):
            hicon = win32gui.LoadImage(
                0, ICO_PATH, win32con.IMAGE_ICON, 0, 0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            )
            owned = bool(hicon)
        if not hicon:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
            owned = False
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        nid = (int(self._hwnd), 1, flags, WM_TRAY, hicon, APP_NAME)
        try:
            # Success returns None. Failure raises.
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except Exception:
            if owned and hicon:
                try:
                    win32gui.DestroyIcon(hicon)
                except Exception:
                    pass
            raise
        self._tray_hicon = hicon if owned else None
        self._tray_added = True

    def _remove_tray_icon(self):
        if not self._tray_added:
            return
        try:
            import win32gui
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (int(self._hwnd), 1))
        except Exception as e:
            log("remove tray icon failed:", e)
        if self._tray_hicon:
            try:
                import win32gui
                win32gui.DestroyIcon(self._tray_hicon)
            except Exception:
                pass
            self._tray_hicon = None
        self._tray_added = False

    def _show_tray_menu(self):
        if self._closing or not self._hwnd:
            return
        import win32con
        import win32gui
        menu = win32gui.CreatePopupMenu()
        cmd = 0
        try:
            win32gui.AppendMenu(menu, win32con.MF_STRING, 1, "显示")
            win32gui.AppendMenu(menu, win32con.MF_STRING, 2, "退出")
            pos = win32gui.GetCursorPos()
            _user32().SetForegroundWindow(int(self._hwnd))
            cmd = win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN | win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                pos[0], pos[1], 0, int(self._hwnd), None,
            ) or 0
            _user32().PostMessageW(int(self._hwnd), win32con.WM_NULL, 0, 0)
        finally:
            win32gui.DestroyMenu(menu)
        if cmd == 1:
            self.restore_from_tray()
        elif cmd == 2:
            self.on_close()

    def on_close(self):
        if self._closing:
            return
        self._closing = True
        self._in_tray = False
        _post_tray_host("exit")
        self._remove_tray_icon()
        self._uninstall_window_hooks()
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
            if "绿泡泡短剧" not in title or "倍速" in title or "助手" in title:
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
        _activate_existing_instance()
        return False
    _instance_mutex = handle
    return True


def _activate_existing_instance():
    if os.name != "nt":
        return
    try:
        user32 = _user32()
        hwnd = _find_main_window(user32)
        if not hwnd:
            return
        msg = user32.RegisterWindowMessageW(_WM_SHOW_APP_NAME)
        if msg:
            user32.PostMessageW(hwnd, msg, 0, 0)
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
    except Exception as e:
        log("activate existing instance failed:", e)


def _set_windows_app_id():
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GreenBubbleDramaSpeed.ControlBar")
    except Exception:
        pass


def _align4(value):
    return (value + 3) & ~3


def _parse_version_block(data, off):
    start = off
    w_length, w_value_length, w_type = struct.unpack_from("<HHH", data, off)
    pos = off + 6
    key_start = pos
    while data[pos:pos + 2] != b"\x00\x00":
        pos += 2
    key = data[key_start:pos].decode("utf-16le")
    pos = _align4(pos + 2)
    nbytes = w_value_length * 2 if w_type == 1 else w_value_length
    value = data[pos:pos + nbytes]
    pos += nbytes
    children = []
    end = start + w_length
    while True:
        nxt = _align4(pos)
        if nxt >= end:
            break
        child, pos = _parse_version_block(data, nxt)
        children.append(child)
    return {"key": key, "type": w_type, "value": value, "children": children}, end


def _emit_version_block(node):
    key_b = node["key"].encode("utf-16le") + b"\x00\x00"
    value = node["value"]
    head_len = 6 + len(key_b)
    pad1 = _align4(head_len) - head_len
    pos = head_len + pad1 + len(value)
    chunks = []
    for child in node["children"]:
        blob = _emit_version_block(child)
        pad = _align4(pos) - pos
        chunks.append(b"\x00" * pad + blob)
        pos += pad + len(blob)
    w_value_length = (len(value) // 2) if node["type"] == 1 else len(value)
    header = struct.pack("<HHH", pos, w_value_length, node["type"]) + key_b
    return header + (b"\x00" * pad1) + value + b"".join(chunks)


def _set_version_strings(node, mapping):
    if node["type"] == 1 and node["key"] in mapping:
        node["value"] = mapping[node["key"]].encode("utf-16le") + b"\x00\x00"
    for child in node["children"]:
        _set_version_strings(child, mapping)


def _read_ico(path):
    data = open(path, "rb").read()
    _reserved, _kind, count = struct.unpack_from("<HHH", data, 0)
    images = []
    group = struct.pack("<HHH", 0, 1, count)
    for i in range(count):
        width, height, colors, reserved, planes, bitcount, nbytes, image_off = struct.unpack_from(
            "<BBBBHHII", data, 6 + i * 16
        )
        images.append(data[image_off:image_off + nbytes])
        group += struct.pack("<BBBBHHIH", width, height, colors, reserved, planes, bitcount, nbytes, i + 1)
    return images, group


def _branded_exe_path(_pythonw_path=None):
    return os.path.join(ROOT, APP_NAME + ".exe")


def _load_brand_stamp():
    try:
        with open(BRAND_STAMP_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_brand_stamp(data):
    tmp = BRAND_STAMP_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, BRAND_STAMP_PATH)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _verify_branded_exe(dest):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    expected_base = os.path.normcase(os.path.realpath(getattr(sys, "base_prefix", sys.prefix)))
    probe = (
        "import os, sys, tkinter; "
        "actual = os.path.normcase(os.path.realpath(getattr(sys, 'base_prefix', sys.prefix))); "
        "raise SystemExit(0 if actual == %r else 2)" % expected_base
    )
    try:
        res = subprocess.run(
            [dest, "-c", probe],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            timeout=6,
        )
        return res.returncode == 0
    except Exception:
        return False


def _prepare_branded_exe(pythonw_path):
    """Copy pythonw.exe and give it this app's name and icon for Task Manager."""
    if not os.path.exists(ICO_PATH):
        return None
    src = os.path.realpath(_pythonw_for_exe(pythonw_path))
    if not os.path.exists(src) or "windowsapps" in src.lower():
        return None
    dest = _branded_exe_path(src)
    ico_mtime = os.path.getmtime(ICO_PATH)
    src_mtime = os.path.getmtime(src)
    src_size = os.path.getsize(src)
    py_ver = sys.version.split()[0]
    stamp_meta = {
        "src": os.path.normcase(src),
        "src_mtime": src_mtime,
        "src_size": src_size,
        "ico_mtime": ico_mtime,
        "py_version": py_ver,
    }
    prev = _load_brand_stamp()
    if all(prev.get(k) == v for k, v in stamp_meta.items()):
        if prev.get("verified") is True and os.path.exists(dest):
            return dest
        if prev.get("verified") is False:
            return None
    if not prev and os.path.exists(dest) and os.path.getmtime(dest) >= max(src_mtime, ico_mtime):
        if _verify_branded_exe(dest):
            _save_brand_stamp({**stamp_meta, "verified": True})
            return dest

    import win32api
    tmp = dest + ".new"
    shutil.copy2(src, tmp)
    try:
        hsrc = win32api.LoadLibraryEx(src, 0, 0x2)
        try:
            old_icons = list(win32api.EnumResourceNames(hsrc, 3))
            old_groups = list(win32api.EnumResourceNames(hsrc, 14))
            ver_names = list(win32api.EnumResourceNames(hsrc, 16))
            ver_id = ver_names[0] if ver_names else 1
            ver_langs = list(win32api.EnumResourceLanguages(hsrc, 16, ver_id)) or [1033]
            ver_lang = ver_langs[0]
            grp_lang = (list(win32api.EnumResourceLanguages(hsrc, 14, old_groups[0])) if old_groups else [1033])[0]
            ico_lang = (list(win32api.EnumResourceLanguages(hsrc, 3, old_icons[0])) if old_icons else [1033])[0]
            version = win32api.LoadResource(hsrc, 16, ver_id, ver_lang)
        finally:
            win32api.FreeLibrary(hsrc)
        tree, _end = _parse_version_block(version, 0)
        _set_version_strings(tree, {
            "FileDescription": APP_NAME,
            "ProductName": APP_NAME,
            "InternalName": APP_NAME,
            "OriginalFilename": APP_NAME + ".exe",
        })
        version_blob = _emit_version_block(tree)
        images, group = _read_ico(ICO_PATH)
        handle = win32api.BeginUpdateResource(tmp, 0)
        try:
            for name in old_icons:
                win32api.UpdateResource(handle, 3, name, None, ico_lang)
            for name in old_groups:
                win32api.UpdateResource(handle, 14, name, None, grp_lang)
            for index, image in enumerate(images, 1):
                win32api.UpdateResource(handle, 3, index, image, 1033)
            win32api.UpdateResource(handle, 14, 1, group, 1033)
            win32api.UpdateResource(handle, 16, ver_id, version_blob, ver_lang)
        finally:
            win32api.EndUpdateResource(handle, 0)
        replaced = False
        for attempt in range(5):
            try:
                os.replace(tmp, dest)
                replaced = True
                break
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.15)
                else:
                    raise
        if not replaced:
            return None
    except PermissionError as e:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        if os.path.exists(dest) and _verify_branded_exe(dest):
            log("branded exe replace blocked, reusing verified exe:", e)
            return dest
        raise
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
        raise
    if not _verify_branded_exe(dest):
        log("branded exe self-check failed, fallback to pythonw:", src)
        _save_brand_stamp({**stamp_meta, "verified": False})
        try:
            if os.path.exists(dest):
                os.remove(dest)
        except Exception:
            pass
        return None
    _save_brand_stamp({**stamp_meta, "verified": True})
    log("branded exe ready:", dest)
    return dest


def _is_portable_runtime():
    try:
        exe_abs = os.path.normcase(os.path.abspath(sys.executable))
        runtime_dir = os.path.normcase(os.path.abspath(os.path.join(ROOT, "runtime")))
        return exe_abs.startswith(runtime_dir + os.sep)
    except Exception:
        return False


def _relaunch_branded():
    if os.path.basename(sys.executable) == APP_NAME + ".exe":
        return False
    if _is_portable_runtime():
        return False
    base = os.path.basename(sys.executable).lower()
    if base.startswith("python") and not base.startswith("pythonw"):
        return False
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return False
    if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "pyvenv.cfg")):
        return False
    if "windowsapps" in sys.executable.lower():
        return False
    try:
        dest = _prepare_branded_exe(sys.executable)
    except Exception as e:
        log("brand exe failed:", e)
        return False
    if not dest or not os.path.exists(dest):
        return False
    script = os.path.abspath(__file__)
    subprocess.Popen([dest, script] + sys.argv[1:], cwd=ROOT)
    return True


def main():
    if sys.version_info < (3, 8):
        if os.name == "nt":
            try:
                ctypes.windll.user32.MessageBoxW(
                    None, "需要 Python 3.8 或更高版本。", APP_NAME, 0x10,
                )
            except Exception:
                pass
        return
    if "--injector" in sys.argv[1:]:
        raise SystemExit(_injector_process_main())
    if "--tray-host" in sys.argv[1:]:
        raise SystemExit(_tray_host_main())
    if _relaunch_branded():
        return
    if "--check-elevation" in sys.argv[1:]:
        raise SystemExit(2 if needs_elevation_for_wechat() else 0)
    if needs_elevation_for_wechat():
        log("wechat requires elevation")
        if not _relaunch_elevated():
            try:
                ctypes.windll.user32.MessageBoxW(
                    None, "未获得管理员权限，已取消启动。", APP_NAME, 0x10,
                )
            except Exception:
                pass
        return
    if not _ensure_single_instance():
        return
    _set_windows_app_id()
    root = tk.Tk()
    app = App(root)
    try:
        root.deiconify()
        root.mainloop()
    finally:
        app.stop_event.set()
        try:
            _post_tray_host("exit")
            app._remove_tray_icon()
        except Exception:
            pass
        try:
            app.injector.join(timeout=1.5)
        except Exception:
            pass
        try:
            app.bridge.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
