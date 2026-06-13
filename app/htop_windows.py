#!/usr/bin/env python3
"""
Htop for Windows  (v1.4)
========================
A Windows clone of Linux `htop`, rendered with Tkinter so it looks like the
classic terminal UI (CPU core meters, Mem/Swp bars, a sortable process table
and the F1..F10 function-key bar) -- but as a real, deeply customisable window.

Highlights
  * CUSTOM window chrome: borderless window with its own draggable title bar,
    mac-style window buttons, a resizable grip -- or switch back to the native
    Windows frame. The custom border colour + thickness are configurable
    (set thickness to 0 to make the border invisible).
  * Bundled "Fira Code" font (same typeface as Garuda Linux's terminal) loaded
    at runtime -- plus a font picker (family / size / bold).
  * Lots of customisation (F2 Setup): opacity, every colour, meters (fill char,
    colour thresholds), table thresholds, always-on-top, two-column CPU, etc.
  * A configurable GLOBAL hotkey (Win32 RegisterHotKey - no keyboard hook).
  * Background-thread sampling so the UI never blocks, with a worker pool that
    resolves per-process owner/path off the sampling thread -- it runs the
    lookups in true parallel on the free-threaded (no-GIL) Python 3.13/3.14.

Runtime dep:  psutil   (see requirements.txt)
Author:       Ahmed Bayoumi
License:      MIT
"""

import os
import sys
import json
import time
import queue
import ctypes
import struct
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont
from tkinter import messagebox, colorchooser

import psutil


# --------------------------------------------------------------------------- #
#  Win32 helpers
# --------------------------------------------------------------------------- #
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtQuerySystemInformation.argtypes = [
        ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(wintypes.ULONG)]
    _ntdll.NtQuerySystemInformation.restype = ctypes.c_long
except Exception:
    _ntdll = None

_SYSTEM_PROCESS_INFORMATION = 5
_STATUS_INFO_LEN_MISMATCH = 0xC0000004


def system_task_thread_counts():
    """(process_count, thread_count) via one syscall (~1-5 ms)."""
    if _ntdll is None:
        return None, None
    size = 1 << 20
    buf = None
    for _ in range(8):
        buf = ctypes.create_string_buffer(size)
        rl = wintypes.ULONG(0)
        st = _ntdll.NtQuerySystemInformation(
            _SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(rl)) & 0xFFFFFFFF
        if st == 0:
            break
        if st == _STATUS_INFO_LEN_MISMATCH:
            size = max(rl.value + 65536, size * 2)
            continue
        return None, None
    else:
        return None, None
    procs = threads = off = 0
    base = ctypes.addressof(buf)
    while True:
        next_off = ctypes.cast(base + off, ctypes.POINTER(wintypes.ULONG))[0]
        nthr = ctypes.cast(base + off + 4, ctypes.POINTER(wintypes.ULONG))[0]
        procs += 1
        threads += nthr
        if next_off == 0:
            break
        off += next_off
    return procs, threads


# ---- bundled font loading -------------------------------------------------- #
def load_bundled_fonts():
    """Privately register any .ttf/.otf in the bundled fonts/ folder."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    fdir = os.path.join(base, "fonts")
    if not os.path.isdir(fdir):
        return
    try:
        fn = _gdi32.AddFontResourceExW
        fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        FR_PRIVATE = 0x10
        for name in os.listdir(fdir):
            if name.lower().endswith((".ttf", ".otf")):
                fn(os.path.join(fdir, name), FR_PRIVATE, None)
    except Exception:
        pass


# ---- monitor work area (for maximise) -------------------------------------- #
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]


def monitor_workarea(hwnd):
    try:
        _user32.MonitorFromWindow.restype = ctypes.c_void_p
        _user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        hmon = _user32.MonitorFromWindow(hwnd, 2)  # NEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        _user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p,
                                            ctypes.POINTER(_MONITORINFO)]
        _user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        w = mi.rcWork
        return (w.left, w.top, w.right - w.left, w.bottom - w.top)
    except Exception:
        return None


# ---- keep an overrideredirect window in the taskbar + allow minimise ------- #
def set_appwindow(hwnd):
    """Make a borderless window show up in BOTH the taskbar and Alt+Tab."""
    try:
        GWL_EXSTYLE = -20
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000   # excludes from Alt+Tab if set
        glp = _user32.GetWindowLongPtrW
        slp = _user32.SetWindowLongPtrW
        glp.restype = ctypes.c_longlong
        glp.argtypes = [ctypes.c_void_p, ctypes.c_int]
        slp.restype = ctypes.c_longlong
        slp.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
        style = glp(hwnd, GWL_EXSTYLE)
        style = (style & ~WS_EX_TOOLWINDOW & ~WS_EX_NOACTIVATE) | WS_EX_APPWINDOW
        slp(hwnd, GWL_EXSTYLE, style)
        # SWP_FRAMECHANGED|NOMOVE|NOSIZE|NOZORDER|NOACTIVATE.
        # NOTE: deliberately NO ShowWindow() here -- a hide/show cycle makes Tk
        # re-apply overrideredirect's WS_EX_TOOLWINDOW and undo us.
        _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                             0x0020 | 0x0002 | 0x0001 | 0x0004 | 0x0010)
    except Exception:
        pass


# ---- global hotkey via RegisterHotKey -------------------------------------- #
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT, WM_APP = 0x0312, 0x0012, 0x8000
_HOTKEY_ID = 0xB10
_VK_NAMES = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B,
             "escape": 0x1B, "tab": 0x09, "backspace": 0x08, "ins": 0x2D,
             "insert": 0x2D, "del": 0x2E, "delete": 0x2E, "home": 0x24,
             "end": 0x23, "pgup": 0x21, "pgdn": 0x22, "up": 0x26, "down": 0x28,
             "left": 0x25, "right": 0x27, "`": 0xC0}
for _i in range(1, 13):
    _VK_NAMES[f"f{_i}"] = 0x70 + (_i - 1)

_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT,
                                   wintypes.UINT]
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT]
_user32.GetMessageW.restype = ctypes.c_int
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM]
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# ---- fast, crash-safe window move/resize (SetWindowPos; no modal loop) ----- #
# NOTE: we deliberately do NOT use SendMessage(WM_NCLBUTTONDOWN) -- that runs
# Windows' modal move loop *inside* a Tk callback, and Tcl/Tk is not
# re-entrant, which crashes the app. SetWindowPos is a plain call: smooth and
# safe.
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
SW_MINIMIZE = 6
try:
    _user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetParent.argtypes = [ctypes.c_void_p]
    _user32.GetParent.restype = ctypes.c_void_p
    _user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _user32.GetAncestor.restype = ctypes.c_void_p
    _user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
except Exception:
    pass

GA_ROOT = 2


def win_move(hwnd, x, y):
    try:
        _user32.SetWindowPos(hwnd, None, int(x), int(y), 0, 0,
                             SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
    except Exception:
        pass


def win_resize(hwnd, w, h):
    try:
        _user32.SetWindowPos(hwnd, None, 0, 0, int(w), int(h),
                             SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)
    except Exception:
        pass


def parse_hotkey(spec):
    mods, vk = 0, None
    for part in (spec or "").lower().replace(" ", "").split("+"):
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in ("win", "super", "cmd", "meta"):
            mods |= MOD_WIN
        elif part in _VK_NAMES:
            vk = _VK_NAMES[part]
        elif len(part) == 1:
            vk = ord(part.upper())
    return mods, vk


class HotkeyManager(threading.Thread):
    def __init__(self, spec, callback):
        super().__init__(daemon=True)
        self.spec, self.callback = spec, callback
        self.tid, self.ok = None, False

    def run(self):
        self.tid = _kernel32.GetCurrentThreadId()
        mods, vk = parse_hotkey(self.spec)
        msg = wintypes.MSG()
        _user32.PeekMessageW(ctypes.byref(msg), None, WM_APP, WM_APP, 0)
        if vk is not None:
            self.ok = bool(_user32.RegisterHotKey(None, _HOTKEY_ID,
                                                  mods | MOD_NOREPEAT, vk))
        if not self.ok:
            return
        try:
            while True:
                ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret in (0, -1):
                    break
                if msg.message == WM_HOTKEY:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            _user32.UnregisterHotKey(None, _HOTKEY_ID)

    def stop(self):
        if self.tid:
            _user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)


# --------------------------------------------------------------------------- #
#  Configuration
# --------------------------------------------------------------------------- #
APP_NAME = "HtopWindows"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
THEME_VERSION = 3

# colour key used by the "transparent background, solid text" mode
TRANSPARENT_KEY = "#010102"

DEFAULT_THEME = {
    "bg":         "#2b2338",
    "fg":         "#cdcdd6",
    "bracket":    "#6a6a85",
    "green":      "#69d089",
    "yellow":     "#e0d56a",
    "red":        "#e35d6a",
    "blue":       "#5a7fd6",
    "cyan":       "#34b6cf",
    "magenta":    "#c678dd",
    "white":      "#f0f0f5",
    "cmd":        "#69d089",
    "header":     "#34b6cf",
    "header_fg":  "#10131c",
    "sel_bg":     "#34b6cf",
    "sel_fg":     "#10131c",
    "fnkey_fg":   "#f0f0f5",
    "fnkey_bg":   "#2b2338",
    "fnlbl_fg":   "#10131c",
    "fnlbl_bg":   "#34b6cf",
    "border":     "#34b6cf",
    "titlebar_bg": "#221b2e",
    "titlebar_fg": "#cdcdd6",
    "meter_low":  "#69d089",
    "meter_med":  "#e0d56a",
    "meter_high": "#e35d6a",
}

# colours grouped for the Setup "Colours" tab
THEME_GROUPS = [
    ("Window", ["bg", "fg", "bracket", "border", "titlebar_bg", "titlebar_fg"]),
    ("Palette", ["green", "yellow", "red", "blue", "cyan", "magenta", "white"]),
    ("Table", ["header", "header_fg", "sel_bg", "sel_fg", "cmd"]),
    ("Function bar", ["fnkey_fg", "fnkey_bg", "fnlbl_fg", "fnlbl_bg"]),
    ("Meters", ["meter_low", "meter_med", "meter_high"]),
]

DEFAULT_CONFIG = {
    "theme_version": THEME_VERSION,
    "theme": DEFAULT_THEME,
    "opacity": 1.0,
    "transparent_bg": False,
    "refresh_ms": 1000,
    "hotkey": "ctrl+alt+h",
    # font
    "font_family": "Fira Code",
    "font_size": 11,
    "font_bold": False,
    # window chrome
    "custom_chrome": True,
    "titlebar": True,
    "titlebar_text": "htop — Windows",
    "border_thickness": 2,
    "always_on_top": False,
    # meters / table
    "two_column_cpu": True,
    "meter_char": "|",
    "thr_low": 55,
    "thr_med": 80,
    "cpu_hot": 50.0,
    "cpu_warm": 10.0,
    "mem_warm": 10.0,
    # MEM column: "percent" (12.3), "value" (1.234G), or "both" (12% 1.23G)
    "mem_mode": "percent",
    "show_program_path": False,
    # process
    "sort_key": "cpu",
    "sort_desc": True,
    "geometry": "980x640+120+90",
    "maximized": False,
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        for k, v in saved.items():
            if k == "theme" and isinstance(v, dict):
                cfg["theme"].update(v)
            else:
                cfg[k] = v
    except Exception:
        pass
    if cfg.get("theme_version") != THEME_VERSION:
        cfg["theme"] = json.loads(json.dumps(DEFAULT_THEME))
        cfg["theme_version"] = THEME_VERSION
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #
def human_bytes(n):
    if n is None:
        return "0"
    n = float(n)
    for unit, div in (("T", 1024**4), ("G", 1024**3), ("M", 1024**2), ("K", 1024)):
        if n >= div:
            val = n / div
            if val >= 100:
                return f"{val:4.0f}{unit}"
            if val >= 10:
                return f"{val:4.1f}{unit}"
            return f"{val:4.2f}{unit}"
    return f"{int(n)}"


def fmt_time_plus(seconds):
    if seconds is None:
        return "0:00.00"
    seconds = float(seconds)
    hours = int(seconds // 3600)
    minutes = int(seconds // 60)
    secs = seconds - minutes * 60
    if hours >= 1:
        return f"{hours}h{minutes - hours*60:02d}:{int(secs):02d}"
    return f"{minutes}:{secs:05.2f}"


def fmt_uptime(seconds):
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return (f"{d}d, " if d else "") + f"{h:02d}:{m:02d}:{s:02d}"


_PRIO_MAP = {
    getattr(psutil, "REALTIME_PRIORITY_CLASS", 256):       ("RT", -20),
    getattr(psutil, "HIGH_PRIORITY_CLASS", 128):           ("10", -10),
    getattr(psutil, "ABOVE_NORMAL_PRIORITY_CLASS", 32768): ("15", -5),
    getattr(psutil, "NORMAL_PRIORITY_CLASS", 32):          ("20", 0),
    getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 16384): ("25", 5),
    getattr(psutil, "IDLE_PRIORITY_CLASS", 64):            ("39", 19),
}


def prio_to_pri_ni(prio):
    return _PRIO_MAP.get(prio, ("20", 0))


def base_prio_to_pri_ni(bp):
    """Map a Windows kernel base priority (0-31) to htop-style PRI/NI."""
    if bp >= 24:
        return ("RT", -20)
    if bp >= 13:
        return ("10", -10)
    if bp >= 10:
        return ("15", -5)
    if bp >= 8:
        return ("20", 0)
    if bp >= 6:
        return ("25", 5)
    return ("39", 19)


# --------------------------------------------------------------------------- #
#  Data sampler (background thread; caches static per-pid fields)
# --------------------------------------------------------------------------- #
class Sampler:
    def __init__(self):
        self._cache = {}
        self._user = {}
        self._prio = {}
        self._exe = {}
        self._ppid = {}
        self._ptimes = {}                 # pid -> last (kernel+user) 100ns ticks
        self._plast = time.time()         # wall time of last process snapshot
        self._buf = None                  # reused NtQuerySystemInformation buffer
        self.ncpu = psutil.cpu_count(logical=True) or 1
        psutil.cpu_percent(percpu=True)
        self._boot = psutil.boot_time()
        try:
            self._total_phys = psutil.virtual_memory().total
        except Exception:
            self._total_phys = 0
        self.want_exe = False             # only resolve exe paths when needed
        # Owner/path lookups open a per-process handle (slow, can block). We do
        # them on a small worker pool instead of the sampling thread, so a frame
        # is NEVER held up by them. On free-threaded (no-GIL) Python these run in
        # genuine parallel; on a normal build they still keep the sampler smooth.
        try:
            self._gil_free = (hasattr(sys, "_is_gil_enabled")
                              and not sys._is_gil_enabled())
        except Exception:
            self._gil_free = False
        workers = min(16, max(4, (os.cpu_count() or 4)))
        try:
            self._pool = ThreadPoolExecutor(max_workers=workers,
                                            thread_name_prefix="htop-meta")
        except Exception:
            self._pool = None
        self._pending = set()             # pids whose lookup is in flight

    def close(self):
        if self._pool is not None:
            try:
                self._pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def update_prio(self, pid, prio):
        self._prio[pid] = prio_to_pri_ni(prio)

    def sample(self):
        data = {}
        data["per_cpu"] = psutil.cpu_percent(percpu=True)
        vm = psutil.virtual_memory()
        self._total_phys = vm.total
        data["mem"] = (vm.used, vm.total, vm.percent)
        try:
            sw = psutil.swap_memory()
            data["swap"] = (sw.used, sw.total, sw.percent)
        except Exception:
            data["swap"] = (0, 0, 0)
        try:
            data["load"] = psutil.getloadavg()
        except Exception:
            data["load"] = (0.0, 0.0, 0.0)
        data["uptime"] = time.time() - self._boot

        res = None
        try:
            res = self._native_procs()
        except Exception:
            res = None
        if res is None:                       # safety net: old psutil path
            res = self._psutil_procs()
        procs, npr, nthr, running = res
        data["procs"] = procs
        data["tasks"] = npr
        data["threads"] = nthr
        data["running"] = running
        return data

    # -- the fast path: ONE syscall, NO per-process handles (no admin needed) - #
    def _schedule_meta(self, pid):
        """Queue a background lookup of this pid's owner (and exe, if wanted).

        The sampling thread never blocks on a process handle: it just reads
        whatever the worker pool has already cached. Missing values render as
        empty for a frame or two until a worker fills them in."""
        if pid <= 4:                          # System / Idle: no owner to read
            self._user.setdefault(pid, "")
            return
        need = (pid not in self._user) or (self.want_exe and pid not in self._exe)
        if not need or pid in self._pending or self._pool is None:
            return
        self._pending.add(pid)
        try:
            self._pool.submit(self._resolve_meta, pid)
        except Exception:
            self._pending.discard(pid)

    def _resolve_meta(self, pid):
        try:
            p = psutil.Process(pid)
            if pid not in self._user:
                try:
                    un = p.username() or ""
                    if "\\" in un:
                        un = un.split("\\")[-1]
                    self._user[pid] = un[:9]
                except Exception:
                    self._user[pid] = ""
            if self.want_exe and pid not in self._exe:
                try:
                    self._exe[pid] = p.exe() or ""
                except Exception:
                    self._exe[pid] = ""
        except Exception:
            self._user.setdefault(pid, "")
        finally:
            self._pending.discard(pid)

    def _native_procs(self):
        if _ntdll is None:
            return None
        size = 1 << 20
        buf = None
        for _ in range(8):
            if self._buf is not None and len(self._buf) >= size:
                buf = self._buf                  # reuse -> no per-sample alloc
            else:
                buf = ctypes.create_string_buffer(size)
                self._buf = buf
            rl = wintypes.ULONG(0)
            st = _ntdll.NtQuerySystemInformation(
                _SYSTEM_PROCESS_INFORMATION, buf, len(buf), ctypes.byref(rl)) & 0xFFFFFFFF
            if st == 0:
                break
            if st == _STATUS_INFO_LEN_MISMATCH:
                size = max(rl.value + 65536, size * 2)
                continue
            return None
        else:
            return None

        base = ctypes.addressof(buf)
        raw = memoryview(buf)                     # view, not a 1-2 MB copy
        n = len(raw)
        now = time.time()
        elapsed = max(1e-3, now - self._plast)
        self._plast = now
        total_phys = self._total_phys or 1
        procs, nthreads, running, off, seen = [], 0, 0, 0, set()
        new_ptimes = {}
        # 64-bit SYSTEM_PROCESS_INFORMATION field offsets
        while True:
            if off < 0 or off + 0xC0 > n:
                break
            next_off, nthr = struct.unpack_from("<II", raw, off)
            priv = struct.unpack_from("<q", raw, off + 0x08)[0]
            user_t = struct.unpack_from("<q", raw, off + 0x28)[0]
            kern_t = struct.unpack_from("<q", raw, off + 0x30)[0]
            name_len = struct.unpack_from("<H", raw, off + 0x38)[0]
            name_ptr = struct.unpack_from("<Q", raw, off + 0x40)[0]
            base_prio = struct.unpack_from("<i", raw, off + 0x48)[0]
            pid = struct.unpack_from("<Q", raw, off + 0x50)[0]
            ppid = struct.unpack_from("<Q", raw, off + 0x58)[0]
            rss = struct.unpack_from("<Q", raw, off + 0x90)[0]
            vsize = struct.unpack_from("<Q", raw, off + 0xB8)[0]   # private commit

            name = ""
            if name_ptr and name_len:
                no = name_ptr - base
                if 0 <= no <= n - name_len:
                    try:
                        name = bytes(raw[no:no + name_len]).decode("utf-16-le", "ignore")
                    except Exception:
                        name = ""
            if pid == 0 and not name:
                name = "System Idle Process"

            nthreads += nthr
            total_t = kern_t + user_t
            prev = self._ptimes.get(pid)
            cpu = 0.0
            if prev is not None and total_t >= prev:
                cpu = 100.0 * ((total_t - prev) / 1e7) / elapsed
            new_ptimes[pid] = total_t
            if pid == 0:                       # System Idle Process: its "CPU"
                cpu = 0.0                      # is just idle time -- not a load
            if cpu > 0.1:
                running += 1
            pri, ni = base_prio_to_pri_ni(base_prio)
            shr = rss - priv if (priv > 0 and rss > priv) else 0
            self._schedule_meta(pid)          # owner/exe filled by the worker pool
            procs.append({
                "pid": pid, "user": self._user.get(pid, ""), "pri": pri, "ni": ni,
                "virt": vsize, "res": rss, "shr": shr,
                "stat": "R" if cpu > 0.1 else "S",
                "cpu": cpu, "mem": 100.0 * rss / total_phys,
                "time": total_t / 1e7, "cmd": name, "exe": self._exe.get(pid, ""),
                "ppid": ppid,
            })
            seen.add(pid)
            if next_off == 0:
                break
            off += next_off
        self._ptimes = new_ptimes
        for d in (self._user, self._exe, self._ptimes):
            for dead in set(d) - seen:
                d.pop(dead, None)
        self._pending -= (self._pending - seen)   # drop lookups for dead pids
        return procs, len(procs), nthreads, running

    # -- fallback path (older machines / if the native parse ever fails) ------ #
    def _psutil_procs(self):
        procs, running, seen = [], 0, set()
        for p in psutil.process_iter(attrs=["pid", "name"]):
            try:
                info = p.info
                pid = info["pid"]
                seen.add(pid)
                proc = self._cache.get(pid)
                if proc is None:
                    proc = p
                    self._cache[pid] = proc
                    proc.cpu_percent(None)
                    cpu = 0.0
                    try:
                        u = proc.username() or ""
                        if "\\" in u:
                            u = u.split("\\")[-1]
                    except Exception:
                        u = ""
                    self._user[pid] = u[:9]
                    try:
                        self._prio[pid] = prio_to_pri_ni(proc.nice())
                    except Exception:
                        self._prio[pid] = ("20", 0)
                    try:
                        self._exe[pid] = proc.exe() or ""
                    except Exception:
                        self._exe[pid] = ""
                    try:
                        self._ppid[pid] = proc.ppid()
                    except Exception:
                        self._ppid[pid] = 0
                else:
                    cpu = proc.cpu_percent(None)
                with proc.oneshot():
                    mi = proc.memory_info()
                    ct = proc.cpu_times()
                    memp = proc.memory_percent()
                is_running = cpu > 0.1
                if is_running:
                    running += 1
                pri, ni = self._prio.get(pid, ("20", 0))
                procs.append({
                    "pid": pid, "user": self._user.get(pid, ""),
                    "pri": pri, "ni": ni,
                    "virt": mi.vms, "res": mi.rss,
                    "shr": getattr(mi, "shared", 0),
                    "stat": "R" if is_running else "S",
                    "cpu": cpu, "mem": memp, "time": ct.user + ct.system,
                    "cmd": info.get("name") or "",
                    "exe": self._exe.get(pid, ""),
                    "ppid": self._ppid.get(pid, 0),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception:
                continue

        for dead in set(self._cache) - seen:
            for d in (self._cache, self._user, self._prio, self._exe, self._ppid):
                d.pop(dead, None)

        pc, tc = system_task_thread_counts()
        return procs, (pc if pc else len(procs)), (tc if tc else 0), running


# --------------------------------------------------------------------------- #
#  Main application
# --------------------------------------------------------------------------- #
class HtopApp:
    # Each column is (display name, width, align, role). The role is a STABLE id
    # (used for sorting + colouring) so the display name can change -- e.g. the
    # MEM column can read "MEM%", "MEM" or "MEM%/sz" without breaking anything.
    # Built per-instance in _build_columns() because the MEM column is dynamic.
    # Function bar: (F-key label, caption, method-name). The old number labels
    # and the duplicate "Filter" entry are gone -- Search does both jobs now.
    FN_KEYS = [("F1", "Help", "show_help"), ("F2", "Setup", "open_setup"),
               ("F3", "Search", "begin_filter"), ("F4", "Tree", "toggle_tree"),
               ("F5", "SortBy", "cycle_sort"), ("F6", "Pri -", "pri_down"),
               ("F7", "Pri +", "pri_up"), ("F8", "Kill", "kill_selected"),
               ("F9", "Quit", "quit")]
    SORT_CYCLE = ["cpu", "mem", "time", "pid", "res", "name"]
    SORT_KEYF = {
        "cpu": lambda p: p["cpu"], "mem": lambda p: p["mem"],
        "time": lambda p: p["time"], "pid": lambda p: p["pid"],
        "res": lambda p: p["res"], "virt": lambda p: p["virt"],
        "user": lambda p: p["user"].lower(), "name": lambda p: p["cmd"].lower(),
    }

    def __init__(self):
        self.cfg = load_config()
        self.theme = self.cfg["theme"]
        self.sampler = Sampler()
        self.sampler.want_exe = bool(self.cfg.get("show_program_path"))
        self.q = queue.Queue()       # control events only (hotkey toggle)
        self._latest = None          # newest sample (single slot, never grows)
        self._dirty = False
        self.procs = []
        self.selected = 0
        self.selected_pid = None     # selection follows the PROCESS, not the row
        self.top = 0
        self.filter_text = ""
        self.filtering = False
        self.tree_mode = False
        self._hotkey = None
        self._stop = threading.Event()
        self._last_data = None
        self._maximized = False
        self._normal_geom = None
        self._hidden = False
        self._header_line = -1
        self._proc_line0 = 10 ** 9
        self._fn_spans = []          # (start_col, end_col, method) for bar clicks

        self._build_columns()
        self._build_ui()
        self._apply_theme()
        try:
            self._last_data = self.sampler.sample()
            self.render(self._last_data)
        except Exception:
            pass
        self._start_sampler()
        self._register_hotkey()
        self.root.after(60, self._poll_queue)
        if self.cfg.get("maximized") and self.cfg["custom_chrome"]:
            self.root.after(120, self.toggle_max)

    # -- columns (MEM column is dynamic: percent / value / both) ------------ #
    def _build_columns(self):
        mode = self.cfg.get("mem_mode", "percent")
        if mode == "value":
            mem_name, mem_w = "MEM", 6
        elif mode == "both":
            mem_name, mem_w = "MEM%/sz", 11
        else:
            mem_name, mem_w = "MEM%", 5
        self.COLUMNS = [
            ("PID", 6, ">", "pid"), ("USER", 9, "<", "user"),
            ("PRI", 3, ">", None), ("NI", 3, ">", None),
            ("VIRT", 6, ">", "virt"), ("RES", 6, ">", "res"),
            ("SHR", 6, ">", None), ("S", 1, "<", None),
            ("CPU%", 5, ">", "cpu"), (mem_name, mem_w, ">", "mem"),
            ("TIME+", 9, ">", "time"), ("CMD", 0, "<", "name"),
        ]

    # -- UI construction ---------------------------------------------------- #
    def _make_font(self):
        self.mono = tkfont.Font(
            family=self.cfg["font_family"], size=self.cfg["font_size"],
            weight="bold" if self.cfg["font_bold"] else "normal")
        self.char_w = max(self.mono.measure("0"), 1)

    def _build_ui(self):
        self.root = tk.Tk()
        self.root.title("Htop — Windows")
        try:
            self.root.geometry(self.cfg.get("geometry", "980x640+120+90"))
        except Exception:
            pass
        self.root.minsize(560, 320)
        self._make_font()

        t = self.theme
        self.root.configure(bg=t["border"])

        # outer frame -> the gap between it and the root edge is the border
        self.outer = tk.Frame(self.root, bg=t["bg"])
        pad = self.cfg["border_thickness"] if self.cfg["custom_chrome"] else 0
        self.outer.pack(fill="both", expand=True, padx=pad, pady=pad)

        # custom title bar
        self.titlebar = tk.Frame(self.outer, bg=t["titlebar_bg"])
        self.title_lbl = tk.Label(self.titlebar, text=self.cfg["titlebar_text"],
                                  bg=t["titlebar_bg"], fg=t["titlebar_fg"],
                                  font=(self.cfg["font_family"], self.cfg["font_size"]))
        self.title_lbl.pack(side="left", padx=10, pady=3)
        self.dotframe = tk.Frame(self.titlebar, bg=t["titlebar_bg"])
        self.dotframe.pack(side="right", padx=8)
        self.dots = {}
        for key, cb in (("yellow", self.minimize), ("green", self.toggle_max),
                        ("red", self.quit)):
            d = tk.Label(self.dotframe, text="●", fg=t[key],
                         bg=t["titlebar_bg"], font=("Segoe UI", 13), cursor="hand2")
            d.pack(side="left", padx=3)
            d.bind("<Button-1>", lambda e, c=cb: c())
            self.dots[key] = d
        for w in (self.titlebar, self.title_lbl, self.dotframe):
            w.bind("<Button-1>", self._title_press)
            w.bind("<B1-Motion>", self._do_move)
            w.bind("<ButtonRelease-1>", self._end_drag)

        # text area
        self.text = tk.Text(self.outer, wrap="none", borderwidth=0,
                            highlightthickness=0, font=self.mono, cursor="arrow",
                            takefocus=1, padx=4, pady=2)

        # resize grip
        self.grip = tk.Label(self.outer, text="◢", bg=t["bg"], fg=t["bracket"],
                             cursor="size_nw_se")
        self.grip.bind("<Button-1>", self._start_resize)
        self.grip.bind("<B1-Motion>", self._do_resize)
        self.grip.bind("<ButtonRelease-1>", self._end_drag)

        self._layout_chrome()

        # search/filter bar (a clearly-labelled strip, not a bare entry)
        self.filter_var = tk.StringVar()
        self.filter_bar = tk.Frame(self.outer, bg=t["fnlbl_bg"])
        self.filter_lbl = tk.Label(self.filter_bar, text=" Search: ",
                                   bg=t["fnlbl_bg"], fg=t["fnlbl_fg"], font=self.mono)
        self.filter_lbl.pack(side="left")
        self.filter_entry = tk.Entry(self.filter_bar, textvariable=self.filter_var,
                                     font=self.mono, bg=t["bg"], fg=t["fg"],
                                     insertbackground=t["fg"], relief="flat")
        self.filter_entry.pack(side="left", fill="x", expand=True, padx=4, pady=2)
        self.filter_hint = tk.Label(self.filter_bar, text="Enter/F3 hide · Esc clear",
                                    bg=t["fnlbl_bg"], fg=t["fnlbl_fg"], font=self.mono)
        self.filter_hint.pack(side="right", padx=6)
        self.filter_var.trace_add("write", lambda *_: self._on_filter_change())
        self.filter_entry.bind("<Return>", lambda e: self._collapse_filter())
        self.filter_entry.bind("<Escape>", lambda e: self.end_filter())

        # right-click context menu for the selected process
        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_command(label="Kill (terminate)", command=self.kill_selected)
        self.ctx_menu.add_command(label="Force kill", command=self._force_kill)
        self.ctx_menu.add_command(label="Restart", command=self._restart_selected)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Priority +  (raise)", command=self.pri_up)
        self.ctx_menu.add_command(label="Priority −  (lower)", command=self.pri_down)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Copy PID", command=lambda: self._copy_proc("pid"))
        self.ctx_menu.add_command(label="Copy name", command=lambda: self._copy_proc("cmd"))

        # bindings: F1..F9 mirror the bottom bar exactly (built from FN_KEYS)
        r = self.root
        for i, (key, lbl, meth) in enumerate(self.FN_KEYS, start=1):
            r.bind(f"<{key}>", lambda e, m=meth: getattr(self, m)())
            # the matching digit key still works too (1 = F1 ... 9 = F9)
            if i <= 9:
                r.bind(str(i), lambda e, m=meth: self._shortcut(getattr(self, m)))
        r.bind("<Escape>", lambda e: self.end_filter())
        r.bind("<F10>", lambda e: self.quit())
        r.bind("q", lambda e: self._shortcut(self.quit))
        r.bind("<Up>", lambda e: self.move_sel(-1))
        r.bind("<Down>", lambda e: self.move_sel(1))
        r.bind("<Prior>", lambda e: self.move_sel(-15))
        r.bind("<Next>", lambda e: self.move_sel(15))
        r.bind("<Home>", lambda e: self.move_sel(-10**9))
        r.bind("<End>", lambda e: self.move_sel(10**9))
        r.bind("<MouseWheel>", self._on_wheel)
        self.text.bind("<Button-1>", self._on_click)
        self.text.bind("<Button-3>", self._on_right_click)
        # move the window by Alt+dragging anywhere (handy with the title bar off)
        for w in (self.text, self.outer):
            w.bind("<Alt-Button-1>", self._start_move)
            w.bind("<Alt-B1-Motion>", self._do_move)
            w.bind("<Alt-ButtonRelease-1>", self._end_drag)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        # whenever the window is (re)mapped, re-assert taskbar/Alt+Tab styles
        self.root.bind("<Map>", lambda e: self._ensure_appwindow())

        self._apply_opacity(self.cfg.get("opacity", 1.0))
        try:
            self.root.attributes("-topmost", bool(self.cfg["always_on_top"]))
        except Exception:
            pass
        self._apply_chrome_mode()
        self._apply_transparent_bg()

    def _layout_chrome(self):
        """(Re)pack titlebar / text / grip according to current config."""
        for w in (self.titlebar, self.text, self.filter_bar if hasattr(self, "filter_bar") else None):
            if w is not None:
                try:
                    w.pack_forget()
                except Exception:
                    pass
        if self.cfg["custom_chrome"] and self.cfg["titlebar"]:
            self.titlebar.pack(fill="x", side="top")
        self.text.pack(fill="both", expand=True)
        if self.cfg["custom_chrome"]:
            self.grip.place(relx=1.0, rely=1.0, anchor="se")
        else:
            try:
                self.grip.place_forget()
            except Exception:
                pass

    def _apply_chrome_mode(self):
        custom = bool(self.cfg["custom_chrome"])
        try:
            self.root.overrideredirect(custom)
        except Exception:
            pass
        pad = self.cfg["border_thickness"] if custom else 0
        try:
            self.outer.pack_configure(padx=pad, pady=pad)
        except Exception:
            pass
        self._layout_chrome()
        if custom:
            # Re-assert after the OS window is realized & reparented. Timing of
            # Tk's reparent varies, so we hit it at several delays AND on <Map>.
            for d in (60, 200, 500, 1000):
                self.root.after(d, self._ensure_appwindow)

    def _ensure_appwindow(self):
        if self.cfg["custom_chrome"]:
            set_appwindow(self._hwnd())

    def _hwnd(self):
        # The REAL top-level OS window (the Tk "wrapper"), resolved robustly even
        # before reparenting settles. This is what owns taskbar/Alt+Tab/move.
        try:
            wid = self.root.winfo_id()
            return _user32.GetAncestor(wid, GA_ROOT) or _user32.GetParent(wid) or wid
        except Exception:
            return self.root.winfo_id()

    # -- window controls ---------------------------------------------------- #
    def _shortcut(self, fn):
        """Run a function-bar action from a digit key, unless typing a filter."""
        if self.filtering:
            return
        fn()

    def _title_press(self, e):
        # a quick second click on the title bar = maximize / restore
        if e.time - getattr(self, "_last_tclick", 0) < 350:
            self._last_tclick = 0
            self.toggle_max()
            return
        self._last_tclick = e.time
        self._start_move(e)

    def _start_move(self, e):
        if not self.cfg["custom_chrome"]:
            return
        self._drag_ox = self.root.winfo_x() - e.x_root
        self._drag_oy = self.root.winfo_y() - e.y_root

    def _do_move(self, e):
        if not self.cfg["custom_chrome"]:
            return
        if self._maximized:                  # pull a maximized window loose
            self.toggle_max()
            self._drag_ox = self.root.winfo_x() - e.x_root
            self._drag_oy = self.root.winfo_y() - e.y_root
        if hasattr(self, "_drag_ox"):
            win_move(self._hwnd(), e.x_root + self._drag_ox,
                     e.y_root + self._drag_oy)

    def _start_resize(self, e):
        if not self.cfg["custom_chrome"] or self._maximized:
            return
        self._rsz_w = self.root.winfo_width() - e.x_root
        self._rsz_h = self.root.winfo_height() - e.y_root

    def _do_resize(self, e):
        if not self.cfg["custom_chrome"] or self._maximized:
            return
        w = max(560, e.x_root + getattr(self, "_rsz_w", 0))
        h = max(320, e.y_root + getattr(self, "_rsz_h", 0))
        win_resize(self._hwnd(), w, h)

    def _end_drag(self, e=None):
        self._stash_geometry()

    def _stash_geometry(self):
        try:
            if not self._maximized:
                self.cfg["geometry"] = (
                    f"{self.root.winfo_width()}x{self.root.winfo_height()}"
                    f"+{self.root.winfo_x()}+{self.root.winfo_y()}")
        except Exception:
            pass

    def minimize(self):
        try:
            _user32.ShowWindow(self._hwnd(), 6)  # SW_MINIMIZE
        except Exception:
            self.root.withdraw()

    def toggle_max(self):
        if not self.cfg["custom_chrome"]:
            return
        if self._maximized:
            if self._normal_geom:
                self.root.geometry(self._normal_geom)
            self._maximized = False
            self.cfg["maximized"] = False
        else:
            self._stash_geometry()
            self._normal_geom = self.cfg.get("geometry") or self.root.winfo_geometry()
            wa = monitor_workarea(self._hwnd())
            if wa:
                x, y, w, h = wa
                self.root.geometry(f"{w}x{h}+{x}+{y}")
            self._maximized = True
            self.cfg["maximized"] = True

    def _apply_opacity(self, value):
        try:
            self.root.attributes("-alpha", max(0.30, min(1.0, float(value))))
        except Exception:
            pass

    def _text_bg(self):
        """Body background: a transparent colour-key, or the solid theme bg."""
        return TRANSPARENT_KEY if self.cfg.get("transparent_bg") else self.theme["bg"]

    def _apply_transparent_bg(self):
        """See-through window body while text/colours stay 100% solid."""
        on = bool(self.cfg.get("transparent_bg"))
        try:
            self.root.attributes("-transparentcolor", TRANSPARENT_KEY if on else "")
        except Exception:
            pass
        try:
            self.text.configure(bg=self._text_bg())
        except Exception:
            pass

    # -- theme -------------------------------------------------------------- #
    def _apply_theme(self):
        t = self.theme
        self.text.configure(bg=self._text_bg(), fg=t["fg"], insertbackground=t["bg"],
                            selectbackground=self._text_bg(), selectforeground=t["fg"])
        self.root.configure(bg=t["border"])
        self.outer.configure(bg=t["bg"])
        self.grip.configure(bg=t["bg"], fg=t["bracket"])
        self.titlebar.configure(bg=t["titlebar_bg"])
        self.dotframe.configure(bg=t["titlebar_bg"])
        self.title_lbl.configure(bg=t["titlebar_bg"], fg=t["titlebar_fg"])
        for key, d in self.dots.items():
            d.configure(bg=t["titlebar_bg"], fg=t[key])
        if hasattr(self, "filter_bar"):
            self.filter_bar.configure(bg=t["fnlbl_bg"])
            self.filter_lbl.configure(bg=t["fnlbl_bg"], fg=t["fnlbl_fg"])
            self.filter_hint.configure(bg=t["fnlbl_bg"], fg=t["fnlbl_fg"])
            self.filter_entry.configure(bg=t["bg"], fg=t["fg"], insertbackground=t["fg"])
        for name in ("green", "yellow", "red", "blue", "cyan", "magenta",
                     "white", "bracket", "fg", "cmd"):
            self.text.tag_configure(name, foreground=t[name])
        self.text.tag_configure("mlow", foreground=t["meter_low"])
        self.text.tag_configure("mmed", foreground=t["meter_med"])
        self.text.tag_configure("mhigh", foreground=t["meter_high"])
        self.text.tag_configure("header", foreground=t["header_fg"],
                                background=t["header"])
        self.text.tag_configure("sel", foreground=t["sel_fg"],
                                background=t["sel_bg"])
        self.text.tag_configure("fnkey", foreground=t["fnkey_fg"],
                                background=t["fnkey_bg"])
        self.text.tag_configure("fnlbl", foreground=t["fnlbl_fg"],
                                background=t["fnlbl_bg"])
        self.text.tag_configure("dim", foreground=t["bracket"])
        self._style_ctx_menu()

    def _style_ctx_menu(self):
        """Make the right-click menu match the app's theme + font."""
        if not hasattr(self, "ctx_menu"):
            return
        t = self.theme
        try:
            self.ctx_menu.configure(
                bg=t["bg"], fg=t["fg"], font=self.mono,
                activebackground=t["sel_bg"], activeforeground=t["sel_fg"],
                relief="flat", bd=1, activeborderwidth=0,
                tearoff=0)
        except Exception:
            pass

    # -- theming for dialogs (Setup / Help) so they match the app ----------- #
    def _theme_tk_tree(self, w):
        """Recursively colour every classic-tk widget under `w` to the theme."""
        t = self.theme
        cls = w.winfo_class()
        try:
            if cls in ("Frame", "Toplevel", "Canvas"):
                w.configure(bg=t["bg"])
            elif cls == "Labelframe":
                w.configure(bg=t["bg"], fg=t["fg"])
            elif cls == "Label":
                w.configure(bg=t["bg"], fg=t["fg"])
            elif cls == "Button":
                w.configure(bg=t["fnlbl_bg"], fg=t["fnlbl_fg"],
                            activebackground=t["sel_bg"], activeforeground=t["sel_fg"],
                            relief="flat", bd=1, highlightthickness=0,
                            highlightbackground=t["bg"])
            elif cls == "Checkbutton":
                w.configure(bg=t["bg"], fg=t["fg"], selectcolor=t["titlebar_bg"],
                            activebackground=t["bg"], activeforeground=t["fg"],
                            highlightthickness=0)
            elif cls == "Entry":
                w.configure(bg=t["titlebar_bg"], fg=t["fg"], insertbackground=t["fg"],
                            relief="flat", highlightthickness=1,
                            highlightbackground=t["bracket"], highlightcolor=t["header"])
            elif cls == "Spinbox":
                w.configure(bg=t["titlebar_bg"], fg=t["fg"], insertbackground=t["fg"],
                            buttonbackground=t["fnlbl_bg"], relief="flat",
                            highlightthickness=0)
            elif cls == "Scale":
                w.configure(bg=t["bg"], fg=t["fg"], troughcolor=t["titlebar_bg"],
                            activebackground=t["sel_bg"], highlightthickness=0)
            elif cls == "Text":
                w.configure(bg=t["bg"], fg=t["fg"], insertbackground=t["fg"])
        except Exception:
            pass
        for c in w.winfo_children():
            self._theme_tk_tree(c)

    def _theme_toplevel(self, win, swatches=None):
        """Apply the app theme to a dialog -- both ttk and classic-tk widgets."""
        t = self.theme
        fnt = (self.cfg["font_family"], self.cfg["font_size"])
        try:
            win.configure(bg=t["bg"])
        except Exception:
            pass
        try:
            st = ttk.Style(win)
            st.theme_use("clam")
            st.configure(".", background=t["bg"], foreground=t["fg"],
                         fieldbackground=t["titlebar_bg"], font=fnt,
                         bordercolor=t["bracket"], arrowcolor=t["fg"])
            st.configure("TFrame", background=t["bg"])
            st.configure("TLabel", background=t["bg"], foreground=t["fg"])
            st.configure("TLabelframe", background=t["bg"], foreground=t["fg"])
            st.configure("TLabelframe.Label", background=t["bg"], foreground=t["fg"])
            st.configure("TButton", background=t["fnlbl_bg"], foreground=t["fnlbl_fg"])
            st.map("TButton", background=[("active", t["sel_bg"])],
                   foreground=[("active", t["sel_fg"])])
            st.configure("TNotebook", background=t["bg"], borderwidth=0)
            st.configure("TNotebook.Tab", background=t["titlebar_bg"],
                         foreground=t["fg"], padding=(12, 5))
            st.map("TNotebook.Tab", background=[("selected", t["header"])],
                   foreground=[("selected", t["header_fg"])])
            st.configure("TCombobox", fieldbackground=t["titlebar_bg"],
                         background=t["fnlbl_bg"], foreground=t["fg"],
                         arrowcolor=t["fg"], selectbackground=t["titlebar_bg"],
                         selectforeground=t["fg"])
            # readonly comboboxes use their own state colours -- pin them too
            st.map("TCombobox",
                   fieldbackground=[("readonly", t["titlebar_bg"]),
                                    ("disabled", t["titlebar_bg"])],
                   foreground=[("readonly", t["fg"]), ("disabled", t["bracket"])],
                   background=[("readonly", t["fnlbl_bg"])],
                   arrowcolor=[("readonly", t["fg"])])
            # the drop-down list popup (a Listbox) is themed via the option DB
            for opt, val in (("*TCombobox*Listbox.background", t["titlebar_bg"]),
                             ("*TCombobox*Listbox.foreground", t["fg"]),
                             ("*TCombobox*Listbox.selectBackground", t["sel_bg"]),
                             ("*TCombobox*Listbox.selectForeground", t["sel_fg"])):
                try:
                    win.option_add(opt, val)
                except Exception:
                    pass
            st.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
            st.map("TCheckbutton", background=[("active", t["bg"])])
            st.configure("TSpinbox", fieldbackground=t["titlebar_bg"],
                         foreground=t["fg"], arrowcolor=t["fg"])
        except Exception:
            pass
        self._theme_tk_tree(win)
        if swatches:                          # keep colour swatches showing their colour
            for key, b in swatches.items():
                try:
                    b.configure(bg=self.theme[key])
                except Exception:
                    pass

    # -- sampler thread ----------------------------------------------------- #
    def _start_sampler(self):
        threading.Thread(target=self._sampler_loop, daemon=True).start()

    def _sampler_loop(self):
        while not self._stop.is_set():
            try:
                # single-slot hand-off: overwrite, never enqueue -> no growth
                self._latest = self.sampler.sample()
                self._dirty = True
            except Exception:
                pass
            self._stop.wait(max(0.2, self.cfg.get("refresh_ms", 1000) / 1000.0))

    # -- hotkey ------------------------------------------------------------- #
    def _register_hotkey(self):
        if self._hotkey is not None:
            try:
                self._hotkey.stop()
            except Exception:
                pass
        self._hotkey = HotkeyManager(self.cfg["hotkey"],
                                     lambda: self.q.put(("toggle",)))
        self._hotkey.start()

    # -- queue -------------------------------------------------------------- #
    def _poll_queue(self):
        # Bulletproof: this MUST reschedule itself no matter what, otherwise the
        # background sampler would keep producing data with nothing consuming it.
        try:
            while True:                       # drain tiny control events
                try:
                    kind, *_ = self.q.get_nowait()
                except queue.Empty:
                    break
                if kind == "toggle":
                    try:
                        self.toggle_visibility()
                    except Exception:
                        pass
            if self._dirty:
                self._dirty = False
                self._last_data = self._latest
                if not self._hidden and self._last_data is not None:
                    try:
                        self.render(self._last_data)
                    except Exception:
                        pass
        finally:
            try:
                self.root.after(60, self._poll_queue)
            except Exception:
                pass

    def toggle_visibility(self):
        # Decide hidden vs shown from our OWN flag — root.state() is unreliable
        # for overrideredirect windows and was causing the "won't reappear" bug.
        try:
            hidden = self._hidden or self.root.state() == "withdrawn" \
                or not self.root.winfo_viewable()
        except Exception:
            hidden = self._hidden
        if hidden:
            self._show_window()
        else:
            self._hide_window()

    def _hide_window(self):
        self._hidden = True
        try:
            self.root.withdraw()
        except Exception:
            pass

    def _show_window(self):
        self._hidden = False
        try:
            self.root.deiconify()
        except Exception:
            pass
        # restore from a minimised state and re-assert borderless + taskbar button
        try:
            _user32.ShowWindow(self._hwnd(), 9)   # SW_RESTORE
        except Exception:
            pass
        if self.cfg["custom_chrome"]:
            try:
                self.root.overrideredirect(True)
            except Exception:
                pass
        try:
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(250, lambda: self.root.attributes(
                "-topmost", bool(self.cfg["always_on_top"])))
            self.root.focus_force()
        except Exception:
            pass
        if self.cfg["custom_chrome"]:
            self.root.after(15, lambda: set_appwindow(self._hwnd()))
        if self._last_data:
            self.render(self._last_data)

    # -- meters ------------------------------------------------------------- #
    def _meter_segments(self, label, frac, width, label_color="white"):
        frac = max(0.0, min(1.0, frac))
        inner = max(4, width)
        filled = int(round(frac * inner))
        ch = (self.cfg.get("meter_char") or "|")[:1]
        g_end = int(inner * self.cfg["thr_low"] / 100.0)
        y_end = int(inner * self.cfg["thr_med"] / 100.0)
        segs = [(label, label_color), ("[", "bracket")]
        bar, cur = "", "mlow"
        for i in range(inner):
            if i < filled:
                tag = "mlow" if i < g_end else ("mmed" if i < y_end else "mhigh")
                c = ch
            else:
                tag, c = "bracket", " "
            if tag != cur:
                if bar:
                    segs.append((bar, cur))
                bar, cur = "", tag
            bar += c
        if bar:
            segs.append((bar, cur))
        segs.append(("]", "bracket"))
        segs.append((f" {frac*100:4.1f}%", "fg"))
        return segs

    # -- rendering ---------------------------------------------------------- #
    def _cols(self):
        w = self.text.winfo_width()
        if w <= 1:
            w = 960
        return max(50, int((w - 10) / self.char_w))

    def render(self, data):
        if not data:
            return
        cols = self._cols()
        lines = []

        per = data["per_cpu"]
        ncpu = len(per)
        col_count = 2 if (self.cfg["two_column_cpu"] and ncpu > 2) else 1
        rows = (ncpu + col_count - 1) // col_count
        meter_w = max(6, (cols // col_count) - 14)
        for r in range(rows):
            row = []
            for c in range(col_count):
                idx = r + c * rows if col_count == 2 else r
                if idx >= ncpu:
                    continue
                row += self._meter_segments(f"{idx:>2} ", per[idx] / 100.0,
                                            meter_w, "fg")
                row.append(("  ", "fg"))
            lines.append(row)

        used, total, _ = data["mem"]
        m = self._meter_segments("Mem", used / total if total else 0, meter_w, "fg")
        m.append(("  " + f"{human_bytes(used).strip()}/{human_bytes(total).strip()}",
                  "mlow"))
        lines.append(m)
        sused, stotal, _ = data["swap"]
        s = self._meter_segments("Swp", sused / stotal if stotal else 0, meter_w, "fg")
        s.append(("  " + f"{human_bytes(sused).strip()}/{human_bytes(stotal).strip()}",
                  "mhigh"))
        lines.append(s)

        la = data["load"]
        lines.append([("Tasks: ", "fg"), (str(data["tasks"]), "white"),
                      (", ", "fg"), (str(data["threads"]), "white"), (" thr", "fg"),
                      ("; ", "fg"), (str(data["running"]), "mlow"), (" running", "fg")])
        lines.append([("Load average: ", "fg"), (f"{la[0]:.2f} ", "yellow"),
                      (f"{la[1]:.2f} ", "fg"), (f"{la[2]:.2f}", "fg"),
                      ("   Uptime: ", "fg"), (fmt_uptime(data["uptime"]), "cyan")])
        lines.append([("", "fg")])
        main_line = [(" Main ", "header"), ("  I/O ", "dim")]
        if self.filter_text:
            state = "" if self.filtering else " (Esc clears)"
            main_line.append((f"   Filter: {self.filter_text}{state}", "yellow"))
        lines.append(main_line)

        procs = data["procs"]
        if self.filter_text:
            ft = self.filter_text.lower()
            procs = [p for p in procs if ft in p["cmd"].lower()
                     or ft in str(p["pid"]) or ft in p["user"].lower()]
        if self.tree_mode:
            procs = self._order_tree(procs)
        else:
            keyf = self.SORT_KEYF.get(self.cfg["sort_key"], self.SORT_KEYF["cpu"])
            procs = sorted(procs, key=keyf, reverse=self.cfg["sort_desc"])
        self.procs = procs
        self._sync_selection(procs)     # keep the highlight on the SAME process

        # arrow on the active sort column header (click a header to sort)
        lines.append([(self._header_row(cols), "header")])
        self._header_line = len(lines)          # 1-based text line of the header
        self._proc_line0 = len(lines) + 1        # first process row

        h = self.text.winfo_height() or 600
        line_h = self.mono.metrics("linespace") or 16
        total_rows = max(10, int(h / line_h))
        avail = max(3, total_rows - len(lines) - 1)

        if self.selected >= len(procs):
            self.selected = max(0, len(procs) - 1)
        if self.selected < self.top:
            self.top = self.selected
        if self.selected >= self.top + avail:
            self.top = self.selected - avail + 1
        self.top = max(0, min(self.top, max(0, len(procs) - avail)))

        for i, p in enumerate(procs[self.top:self.top + avail]):
            if self.top + i == self.selected:
                lines.append([(self._proc_row(p, cols).ljust(cols), "sel")])
            else:
                lines.append(self._proc_row_colored(p, cols))

        while len(lines) < total_rows - 1:
            lines.append([("", "fg")])

        fn, spans, pos = [], [], 0
        for key, lbl, meth in self.FN_KEYS:
            cap = lbl.ljust(7)
            fn.append((key, "fnkey"))
            fn.append((cap, "fnlbl"))
            width = len(key) + len(cap)
            spans.append((pos, pos + width, meth))
            pos += width
        self._fn_spans = spans
        lines.append(fn)
        self._draw(lines)

    def _row_text(self, cols):
        return " ".join(n if w == 0 else f"{n:{a}{w}}"
                        for n, w, a, _ in self.COLUMNS)

    def _header_row(self, cols):
        """Column header with a ▲/▼ arrow on the active sort column."""
        key = self.cfg["sort_key"]
        arrow = "" if self.tree_mode else ("▼" if self.cfg["sort_desc"] else "▲")
        parts = []
        for name, w, a, role in self.COLUMNS:
            disp = name + arrow if (arrow and role == key) else name
            parts.append(disp if w == 0 else f"{disp:{a}{w}}")
        return " ".join(parts).ljust(cols)[:cols]

    def _col_bounds(self):
        """[(start_col, end_col, sort_key|None)] for the header, for click hits."""
        out, pos = [], 0
        for name, w, a, role in self.COLUMNS:
            tok = w if w else len(name)
            key = role if role in self.SORT_KEYF else None
            out.append((pos, pos + tok, key))
            pos += tok + 1
        return out

    def _cmd_text(self, p):
        base = p["exe"] if (self.cfg["show_program_path"] and p.get("exe")) else p["cmd"]
        if self.tree_mode:
            return p.get("_tree", "") + base
        return base

    def _order_tree(self, procs):
        """Order processes as an indented parent/child tree (htop F5)."""
        by_pid = {p["pid"]: p for p in procs}
        children = {}
        for p in procs:
            ppid = p.get("ppid", 0)
            parent = ppid if (ppid in by_pid and ppid != p["pid"]) else None
            children.setdefault(parent, []).append(p)
        for lst in children.values():
            lst.sort(key=lambda p: p["pid"])
        ordered, visited = [], set()

        def walk(parent, prefix, depth):
            for i, p in enumerate(children.get(parent, [])):
                if p["pid"] in visited:
                    continue
                visited.add(p["pid"])
                last = i == len(children[parent]) - 1
                p["_tree"] = (prefix + ("└─ " if last else "├─ ")) if depth else ""
                ordered.append(p)
                walk(p["pid"], prefix + ("   " if last else "│  "), depth + 1)

        walk(None, "", 0)
        for p in procs:                      # any cycles / orphans left over
            if p["pid"] not in visited:
                p["_tree"] = ""
                ordered.append(p)
        return ordered

    def _mem_cell(self, p, w):
        """The MEM column text, per the 'mem_mode' setting, right-justified."""
        mode = self.cfg.get("mem_mode", "percent")
        if mode == "value":
            s = human_bytes(p["res"]).strip()
        elif mode == "both":
            s = f"{p['mem']:.0f}% {human_bytes(p['res']).strip()}"
        else:
            s = f"{p['mem']:.1f}"
        return f"{s:>{w}}"

    def _proc_fields(self, p):
        """One (text, role) tuple per column, sized to that column's width."""
        out = []
        for name, w, a, role in self.COLUMNS:
            if role == "pid":
                v = f"{p['pid']:{a}{w}}"
            elif role == "user":
                v = f"{p['user']:{a}{w}}"
            elif role == "mem":
                v = self._mem_cell(p, w)
            elif role == "cpu":
                v = f"{p['cpu']:{a}{w}.1f}"
            elif role == "virt":
                v = f"{human_bytes(p['virt']):{a}{w}}"
            elif role == "res":
                v = f"{human_bytes(p['res']):{a}{w}}"
            elif role == "time":
                v = f"{fmt_time_plus(p['time']):{a}{w}}"
            elif role == "name":
                v = self._cmd_text(p)
            elif name == "PRI":
                v = f"{p['pri']:{a}{w}}"
            elif name == "NI":
                v = f"{p['ni']:{a}{w}}"
            elif name == "SHR":
                v = f"{human_bytes(p['shr']):{a}{w}}"
            elif name == "S":
                v = f"{p['stat']:{a}{w}}"
            else:
                v = ""
            out.append((v, role if role else name))
        return out

    def _proc_row(self, p, cols):
        return " ".join(f for f, _ in self._proc_fields(p))[:cols]

    def _proc_row_colored(self, p, cols):
        segs, fields = [], self._proc_fields(p)
        for i, (val, role) in enumerate(fields):
            tag = "fg"
            if role == "cpu":
                tag = ("red" if p["cpu"] >= self.cfg["cpu_hot"]
                       else "yellow" if p["cpu"] >= self.cfg["cpu_warm"] else "green")
            elif role == "mem":
                tag = "yellow" if p["mem"] >= self.cfg["mem_warm"] else "fg"
            elif role == "name":
                tag = "cmd"
            elif role == "S":
                tag = "red" if p["stat"] == "R" else "fg"
            segs.append((val, tag))
            if i < len(fields) - 1:
                segs.append((" ", "fg"))
        out, n = [], 0
        for txt, tag in segs:
            if n + len(txt) > cols:
                out.append((txt[:cols - n], tag))
                break
            out.append((txt, tag))
            n += len(txt)
        return out

    def _draw(self, lines):
        # Build the whole frame as ONE string, then apply each colour tag in a
        # single batched tag_add. This turns ~500 Tcl round-trips per frame into
        # ~16, which removes the scroll lag and the per-update hitch.
        parts, ranges, ln = [], {}, 1
        for li, segs in enumerate(lines):
            col = 0
            for txt, tag in segs:
                if not txt:
                    continue
                start = f"{ln}.{col}"
                col += len(txt)
                parts.append(txt)
                r = ranges.get(tag)
                if r is None:
                    r = ranges[tag] = []
                r.append(start)
                r.append(f"{ln}.{col}")
            if li < len(lines) - 1:
                parts.append("\n")
                ln += 1
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "".join(parts))
        for tag, idx in ranges.items():
            self.text.tag_add(tag, *idx)
        self.text.configure(state="disabled")

    # -- actions ------------------------------------------------------------ #
    def _sync_selection(self, procs):
        """Make the selection follow the selected PROCESS across re-sorts,
        live updates and search/clear -- not just whatever sits at a row index."""
        if not procs:
            self.selected = 0
            self.selected_pid = None
            return
        if self.selected_pid is not None:
            for i, p in enumerate(procs):
                if p["pid"] == self.selected_pid:
                    self.selected = i
                    return
        # first run, or the selected process vanished / got filtered out:
        # keep the row position and adopt whatever process is there now.
        self.selected = max(0, min(self.selected, len(procs) - 1))
        self.selected_pid = procs[self.selected]["pid"]

    def move_sel(self, delta):
        if not self.procs:
            return
        self.selected = max(0, min(len(self.procs) - 1, self.selected + delta))
        self.selected_pid = self.procs[self.selected]["pid"]
        if self._last_data:
            self.render(self._last_data)

    def _on_wheel(self, e):
        self.move_sel(-3 if e.delta > 0 else 3)

    def _on_click(self, e):
        pos = self.text.index(f"@{e.x},{e.y}")
        line, col = (int(x) for x in pos.split("."))
        last = int(self.text.index("end-1c").split(".")[0])
        if line == last:                              # bottom function bar
            self._fnbar_click(col)
            return "break"
        if line == self._header_line:                 # click a column header to sort
            self._header_click(col)
            return "break"
        idx = self._row_to_index(line)                # click a process row to select
        if idx is not None:
            self.selected = idx
            if 0 <= idx < len(self.procs):
                self.selected_pid = self.procs[idx]["pid"]
            if self._last_data:
                self.render(self._last_data)
            return "break"

    def _row_to_index(self, line):
        rel = line - self._proc_line0
        if rel < 0:
            return None
        idx = self.top + rel
        return idx if 0 <= idx < len(self.procs) else None

    def _header_click(self, col):
        for start, end, key in self._col_bounds():
            if key and start <= col < end:
                if self.cfg["sort_key"] == key and not self.tree_mode:
                    self.cfg["sort_desc"] = not self.cfg["sort_desc"]
                else:
                    self.cfg["sort_key"] = key
                    self.cfg["sort_desc"] = True
                self.tree_mode = False
                save_config(self.cfg)
                if self._last_data:
                    self.render(self._last_data)
                return

    def _on_right_click(self, e):
        idx = self._row_to_index(int(self.text.index(f"@{e.x},{e.y}").split(".")[0]))
        if idx is None:
            return "break"
        self.selected = idx
        if 0 <= idx < len(self.procs):
            self.selected_pid = self.procs[idx]["pid"]
        if self._last_data:
            self.render(self._last_data)
        try:
            self.ctx_menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.ctx_menu.grab_release()
        return "break"

    def _fnbar_click(self, col):
        for start, end, meth in self._fn_spans:
            if start <= col < end:
                getattr(self, meth)()
                return

    def pri_up(self):
        """Raise the selected process's priority (F7 / Pri +)."""
        self.renice(+1)

    def pri_down(self):
        """Lower the selected process's priority (F6 / Pri -)."""
        self.renice(-1)

    def cycle_sort(self):
        i = self.SORT_CYCLE.index(self.cfg["sort_key"])
        self.cfg["sort_key"] = self.SORT_CYCLE[(i + 1) % len(self.SORT_CYCLE)]
        save_config(self.cfg)
        if self._last_data:
            self.render(self._last_data)

    def toggle_tree(self):
        self.tree_mode = not self.tree_mode
        if self._last_data:
            self.render(self._last_data)

    def begin_filter(self):
        # F3 / "Search" toggles the box. Collapsing KEEPS the filter applied;
        # only Esc clears it.
        if self.filtering:
            self._collapse_filter()
            return
        self.filtering = True
        self.filter_bar.pack(fill="x", side="bottom")
        self.filter_entry.focus_set()
        self.filter_entry.icursor("end")

    def _collapse_filter(self):
        """Hide the search box but keep filtering by the current text."""
        self.filtering = False
        try:
            self.filter_bar.pack_forget()
        except Exception:
            pass
        self.root.focus_set()
        if self._last_data:
            self.render(self._last_data)

    def end_filter(self):
        # Esc: clear the search entirely and hide the box.
        self.filtering = False
        self.filter_text = ""
        self.filter_var.set("")
        try:
            self.filter_bar.pack_forget()
        except Exception:
            pass
        self.root.focus_set()
        if self._last_data:
            self.render(self._last_data)

    def _on_filter_change(self):
        self.filter_text = self.filter_var.get()
        if self._last_data:
            self.render(self._last_data)

    def renice(self, direction):
        if not self.procs:
            return
        p = self.procs[self.selected]
        try:
            proc = psutil.Process(p["pid"])
            classes = [psutil.IDLE_PRIORITY_CLASS, psutil.BELOW_NORMAL_PRIORITY_CLASS,
                       psutil.NORMAL_PRIORITY_CLASS, psutil.ABOVE_NORMAL_PRIORITY_CLASS,
                       psutil.HIGH_PRIORITY_CLASS, psutil.REALTIME_PRIORITY_CLASS]
            try:
                i = classes.index(proc.nice())
            except ValueError:
                i = 2
            i = max(0, min(len(classes) - 1, i + direction))
            proc.nice(classes[i])
            self.sampler.update_prio(p["pid"], classes[i])
        except psutil.AccessDenied:
            messagebox.showwarning("Htop", "Access denied — run as Administrator.")
        except Exception as e:
            messagebox.showwarning("Htop", f"Could not change priority:\n{e}")

    def kill_selected(self):
        if not self.procs:
            return
        p = self.procs[self.selected]
        if not messagebox.askyesno("Kill process",
                                   f"Terminate PID {p['pid']}  ({p['cmd']}) ?"):
            return
        try:
            proc = psutil.Process(p["pid"])
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
        except psutil.AccessDenied:
            messagebox.showwarning("Htop", "Access denied — run as Administrator.")
        except Exception as e:
            messagebox.showwarning("Htop", f"Could not kill process:\n{e}")

    def _force_kill(self):
        if not self.procs:
            return
        p = self.procs[self.selected]
        if not messagebox.askyesno("Force kill",
                                   f"Force-kill PID {p['pid']}  ({p['cmd']}) ?"):
            return
        try:
            psutil.Process(p["pid"]).kill()
        except psutil.AccessDenied:
            messagebox.showwarning("Htop", "Access denied — run as Administrator.")
        except Exception as e:
            messagebox.showwarning("Htop", f"Could not kill process:\n{e}")

    def _restart_selected(self):
        if not self.procs:
            return
        p = self.procs[self.selected]
        try:
            proc = psutil.Process(p["pid"])
            cmd = proc.cmdline()
            exe = proc.exe()
            try:
                cwd = proc.cwd()
            except Exception:
                cwd = None
            launch = cmd if cmd else [exe]
            if not exe and not cmd:
                messagebox.showwarning("Htop", "Can't read this process's command "
                                       "line to restart it (try Administrator).")
                return
            if not messagebox.askyesno(
                    "Restart process",
                    f"Restart PID {p['pid']} ({p['cmd']})?\n\n"
                    f"It will be terminated and re-launched:\n{exe or launch[0]}"):
                return
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            subprocess.Popen(launch, cwd=cwd,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        except psutil.AccessDenied:
            messagebox.showwarning("Htop", "Access denied — run as Administrator.")
        except Exception as e:
            messagebox.showwarning("Htop", f"Could not restart process:\n{e}")

    def _copy_proc(self, field):
        if not self.procs:
            return
        p = self.procs[self.selected]
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(p.get(field, "")))
        except Exception:
            pass

    # -- setup / help ------------------------------------------------------- #
    def open_setup(self):
        SetupDialog(self)

    def show_help(self):
        text = (
            "HTOP FOR WINDOWS — HELP\n"
            "=======================\n\n"
            "Navigation: arrows / PgUp / PgDn / Home / End / mouse wheel.\n"
            "The selection bar follows the SAME process as the list updates and\n"
            "as you search/clear — it won't jump to a different row under you.\n\n"
            "Function bar (press the F-key, or click the label on the bar):\n"
            "  F1 Help    F2 Setup    F3 Search   F4 Tree    F5 SortBy\n"
            "  F6 Pri -   F7 Pri +    F8 Kill     F9 Quit    (q also quits)\n"
            "  (the matching digit keys 1..9 work too).\n\n"
            "F6 / F7 = Pri - / Pri + : lower / raise the selected process's\n"
            "priority. The PRI column updates to reflect the change.\n\n"
            "Window: drag the title bar to MOVE (smooth, native), drag the corner\n"
            "grip (◢) to RESIZE. The dots minimise / maximise / close; double-click\n"
            "the title bar to maximise. With the title bar hidden you can still\n"
            "move the window by holding ALT and dragging anywhere. Size & position\n"
            "are remembered between runs.\n\n"
            "F4 Tree = real process TREE (parent → child).\n\n"
            "Mouse: click a process to select it; RIGHT-CLICK it for a themed menu\n"
            "(kill, force kill, restart, raise/lower priority, copy PID/name) — this\n"
            "works even while a search is open. Click a column header (CPU%, MEM,\n"
            "PID, TIME+ ...) to sort by it; click the same header again to flip\n"
            "ascending / descending.\n\n"
            "Search (F3): type to filter the list; press Enter or F3 to HIDE the\n"
            "box while KEEPING the filter; press Esc to clear the search.\n\n"
            f"Global show/hide hotkey: {self.cfg['hotkey']}\n\n"
            "F2 Setup tabs (General, Font, Window/Border, Colours, Meters):\n"
            "opacity, transparent background (text stays solid), refresh rate\n"
            "(lower = more real-time), MEM column as %, value or both, custom\n"
            "border (thickness 0 = hidden), the font, every colour, meter style\n"
            "and thresholds, and more.")
        t = self.theme
        win = tk.Toplevel(self.root)
        win.title("Htop for Windows — Help")
        win.configure(bg=t["bg"])
        txt = tk.Text(win, wrap="word", width=76, height=30, font=self.mono,
                      bg=t["bg"], fg=t["fg"], relief="flat", padx=14, pady=12,
                      insertbackground=t["bg"], highlightthickness=0)
        txt.insert("1.0", text)
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        tk.Button(win, text="Close", command=win.destroy).pack(pady=10)
        self._theme_tk_tree(win)
        try:
            win.transient(self.root)
            win.attributes("-topmost", True)
            win.lift()
            win.focus_force()
        except Exception:
            pass

    def apply_runtime(self):
        """Re-apply everything that can change from Setup, live."""
        self.sampler.want_exe = bool(self.cfg.get("show_program_path"))
        self._build_columns()
        self._make_font()
        self.text.configure(font=self.mono)
        for w in (self.filter_entry, self.filter_lbl, self.filter_hint):
            try:
                w.configure(font=self.mono)
            except Exception:
                pass
        self.title_lbl.configure(font=(self.cfg["font_family"], self.cfg["font_size"]))
        self.title_lbl.configure(text=self.cfg["titlebar_text"])
        self._apply_opacity(self.cfg["opacity"])
        try:
            self.root.attributes("-topmost", bool(self.cfg["always_on_top"]))
        except Exception:
            pass
        self._apply_theme()
        self._apply_chrome_mode()
        self._apply_transparent_bg()
        self._register_hotkey()
        save_config(self.cfg)
        if self._last_data:
            self.render(self._last_data)

    def quit(self):
        try:
            self._stash_geometry()
            self.cfg["maximized"] = bool(self._maximized)
            save_config(self.cfg)
        except Exception:
            pass
        self._stop.set()
        if self._hotkey:
            try:
                self._hotkey.stop()
            except Exception:
                pass
        try:
            self.sampler.close()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        if os.environ.get("HTOP_SELFTEST"):
            self.root.after(int(os.environ["HTOP_SELFTEST"]), self.quit)
        self.root.mainloop()


# --------------------------------------------------------------------------- #
#  Setup dialog (tabbed; lots of options)
# --------------------------------------------------------------------------- #
class SetupDialog:
    def __init__(self, app):
        self.app = app
        self.cfg = app.cfg
        self.win = tk.Toplevel(app.root)
        self.win.title("Htop — Setup")
        self.win.resizable(False, False)
        self.vars = {}

        nb = ttk.Notebook(self.win)
        nb.pack(fill="both", expand=True, padx=6, pady=6)
        self._tab_general(nb)
        self._tab_font(nb)
        self._tab_window(nb)
        self._tab_colours(nb)
        self._tab_meters(nb)

        bar = tk.Frame(self.win)
        bar.pack(fill="x", padx=8, pady=8)
        tk.Button(bar, text="Apply & Save", command=self.apply).pack(side="left")
        tk.Button(bar, text="Reset ALL to defaults", command=self.reset_all).pack(side="left", padx=6)
        tk.Button(bar, text="Close", command=self.win.destroy).pack(side="right")

        # make the whole dialog match the app's theme + font
        self.app._theme_toplevel(self.win, getattr(self, "swatches", None))
        try:
            self.win.transient(app.root)
            self.win.attributes("-topmost", True)
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass

    # helpers
    def _row(self, parent, r, label, widget):
        tk.Label(parent, text=label, anchor="w").grid(row=r, column=0, sticky="w",
                                                       padx=8, pady=4)
        widget.grid(row=r, column=1, sticky="w", padx=8, pady=4)

    def _scale(self, parent, frm, to, res, val):
        v = tk.DoubleVar(value=val)
        s = tk.Scale(parent, from_=frm, to=to, resolution=res, orient="horizontal",
                     variable=v, length=200)
        return v, s

    def _spin(self, parent, frm, to, val, inc=1):
        v = tk.IntVar(value=int(val))
        return v, tk.Spinbox(parent, from_=frm, to=to, increment=inc,
                             textvariable=v, width=8)

    def _check(self, parent, val):
        v = tk.BooleanVar(value=bool(val))
        return v, tk.Checkbutton(parent, variable=v)

    def _tab_general(self, nb):
        f = tk.Frame(nb)
        nb.add(f, text="General")
        r = 0
        v, w = self._scale(f, 0.30, 1.0, 0.01, self.cfg["opacity"])
        w.configure(command=lambda x: self.app._apply_opacity(float(x)))
        self.vars["opacity"] = v
        self._row(f, r, "Window opacity", w); r += 1

        def _live_tbg():
            self.cfg["transparent_bg"] = bool(self.vars["transparent_bg"].get())
            self.app._apply_transparent_bg()
            self.app._apply_theme()
        v, w = self._check(f, self.cfg.get("transparent_bg", False))
        w.configure(command=_live_tbg)
        self.vars["transparent_bg"] = v
        self._row(f, r, "Transparent background (text stays solid)", w); r += 1

        v, w = self._spin(f, 250, 10000, self.cfg["refresh_ms"], 50)
        self.vars["refresh_ms"] = v
        self._row(f, r, "Refresh (ms)  — lower = more real-time", w); r += 1
        v, w = self._check(f, self.cfg["always_on_top"])
        self.vars["always_on_top"] = v
        self._row(f, r, "Always on top", w); r += 1
        v, w = self._check(f, self.cfg["two_column_cpu"])
        self.vars["two_column_cpu"] = v
        self._row(f, r, "Two-column CPU meters", w); r += 1
        v, w = self._check(f, self.cfg["show_program_path"])
        self.vars["show_program_path"] = v
        self._row(f, r, "Show full program path", w); r += 1
        mm = tk.StringVar(value=self.cfg.get("mem_mode", "percent"))
        self.vars["mem_mode"] = mm
        self._row(f, r, "MEM column shows", ttk.Combobox(
            f, textvariable=mm, width=10, state="readonly",
            values=["percent", "value", "both"])); r += 1
        sv = tk.StringVar(value=self.cfg["sort_key"])
        self.vars["sort_key"] = sv
        self._row(f, r, "Sort by", ttk.Combobox(f, textvariable=sv, width=8,
                  values=["cpu", "mem", "time", "pid"], state="readonly")); r += 1
        v, w = self._check(f, self.cfg["sort_desc"])
        self.vars["sort_desc"] = v
        self._row(f, r, "Sort descending", w); r += 1
        hv = tk.StringVar(value=self.cfg["hotkey"])
        self.vars["hotkey"] = hv
        self._row(f, r, "Global hotkey", tk.Entry(f, textvariable=hv, width=18)); r += 1
        tk.Label(f, text="e.g. ctrl+alt+h , win+h , ctrl+shift+f12",
                 fg="#888").grid(row=r, column=1, sticky="w", padx=8)

    def _tab_font(self, nb):
        f = tk.Frame(nb)
        nb.add(f, text="Font")
        fams = sorted(set(tkfont.families()))
        fv = tk.StringVar(value=self.cfg["font_family"])
        self.vars["font_family"] = fv
        self._row(f, 0, "Font family", ttk.Combobox(f, textvariable=fv, width=28,
                  values=fams));
        v, w = self._spin(f, 7, 28, self.cfg["font_size"])
        self.vars["font_size"] = v
        self._row(f, 1, "Font size", w)
        v, w = self._check(f, self.cfg["font_bold"])
        self.vars["font_bold"] = v
        self._row(f, 2, "Bold", w)
        tk.Label(f, text="Bundled: 'Fira Code' (same as Garuda's terminal).\n"
                 "Any installed monospace font also works.",
                 fg="#888", justify="left").grid(row=3, column=0, columnspan=2,
                                                  sticky="w", padx=8, pady=8)

    def _tab_window(self, nb):
        f = tk.Frame(nb)
        nb.add(f, text="Window / Border")
        r = 0
        v, w = self._check(f, self.cfg["custom_chrome"])
        self.vars["custom_chrome"] = v
        self._row(f, r, "Custom window frame (borderless)", w); r += 1
        v, w = self._check(f, self.cfg["titlebar"])
        self.vars["titlebar"] = v
        self._row(f, r, "Show custom title bar", w); r += 1
        tv = tk.StringVar(value=self.cfg["titlebar_text"])
        self.vars["titlebar_text"] = tv
        self._row(f, r, "Title bar text", tk.Entry(f, textvariable=tv, width=24)); r += 1
        v, w = self._spin(f, 0, 30, self.cfg["border_thickness"])
        self.vars["border_thickness"] = v
        self._row(f, r, "Border thickness (0 = invisible)", w); r += 1
        self._colour_button(f, r, "Border colour", "border"); r += 1
        tk.Label(f, text="Tip: turn off the custom frame to get the normal\n"
                 "Windows title bar back.", fg="#888", justify="left").grid(
            row=r, column=0, columnspan=2, sticky="w", padx=8, pady=8)

    def _tab_colours(self, nb):
        f = tk.Frame(nb)
        nb.add(f, text="Colours")
        self.swatches = {}
        col = 0
        for gi, (group, keys) in enumerate(THEME_GROUPS):
            gf = tk.LabelFrame(f, text=group)
            gf.grid(row=gi // 2, column=gi % 2, padx=8, pady=6, sticky="nw")
            for i, key in enumerate(keys):
                self._colour_button(gf, i, key, key, swatch=True)

    def _tab_meters(self, nb):
        f = tk.Frame(nb)
        nb.add(f, text="Meters")
        r = 0
        mv = tk.StringVar(value=self.cfg["meter_char"])
        self.vars["meter_char"] = mv
        self._row(f, r, "Bar fill character", ttk.Combobox(f, textvariable=mv, width=6,
                  values=["|", "█", "▓", "▒", "#", "=", "▮"])); r += 1
        v, w = self._spin(f, 1, 99, self.cfg["thr_low"])
        self.vars["thr_low"] = v
        self._row(f, r, "Bar: low→med at (%)", w); r += 1
        v, w = self._spin(f, 1, 100, self.cfg["thr_med"])
        self.vars["thr_med"] = v
        self._row(f, r, "Bar: med→high at (%)", w); r += 1
        v, w = self._spin(f, 1, 800, self.cfg["cpu_hot"])
        self.vars["cpu_hot"] = v
        self._row(f, r, "Table CPU% red at", w); r += 1
        v, w = self._spin(f, 1, 800, self.cfg["cpu_warm"])
        self.vars["cpu_warm"] = v
        self._row(f, r, "Table CPU% yellow at", w); r += 1
        v, w = self._spin(f, 1, 100, self.cfg["mem_warm"])
        self.vars["mem_warm"] = v
        self._row(f, r, "Table MEM% yellow at", w); r += 1

    def _colour_button(self, parent, r, label, key, swatch=False):
        t = self.app.theme
        b = tk.Button(parent, text=("  " + key if swatch else "pick"), width=12,
                      bg=t[key], relief="ridge",
                      command=lambda k=key: self._pick(k))
        if swatch:
            self.swatches = getattr(self, "swatches", {})
            self.swatches[key] = b
            b.grid(row=r, column=0, padx=4, pady=2, sticky="we")
        else:
            tk.Label(parent, text=label, anchor="w").grid(row=r, column=0,
                     sticky="w", padx=8, pady=4)
            b.grid(row=r, column=1, sticky="w", padx=8, pady=4)
            self.swatches = getattr(self, "swatches", {})
            self.swatches[key] = b

    def _pick(self, key):
        _, hexc = colorchooser.askcolor(self.app.theme[key], parent=self.win,
                                        title=f"Choose {key}")
        if hexc:
            self.app.theme[key] = hexc
            self.swatches[key].configure(bg=hexc)
            self.app._apply_theme()
            if self.app._last_data:
                self.app.render(self.app._last_data)

    def reset_all(self):
        if not messagebox.askyesno("Reset", "Reset ALL settings and colours to "
                                   "defaults?", parent=self.win):
            return
        keep_geo = self.cfg.get("geometry")
        self.app.cfg.clear()
        self.app.cfg.update(json.loads(json.dumps(DEFAULT_CONFIG)))
        self.app.cfg["geometry"] = keep_geo
        self.app.theme = self.app.cfg["theme"]
        self.app.apply_runtime()
        self.win.destroy()
        SetupDialog(self.app)

    def apply(self):
        c = self.cfg
        c["opacity"] = float(self.vars["opacity"].get())
        c["transparent_bg"] = bool(self.vars["transparent_bg"].get())
        c["refresh_ms"] = int(self.vars["refresh_ms"].get())
        c["always_on_top"] = bool(self.vars["always_on_top"].get())
        c["two_column_cpu"] = bool(self.vars["two_column_cpu"].get())
        c["show_program_path"] = bool(self.vars["show_program_path"].get())
        c["mem_mode"] = self.vars["mem_mode"].get() or "percent"
        c["sort_key"] = self.vars["sort_key"].get()
        c["sort_desc"] = bool(self.vars["sort_desc"].get())
        c["hotkey"] = self.vars["hotkey"].get().strip() or "ctrl+alt+h"
        c["font_family"] = self.vars["font_family"].get().strip() or "Consolas"
        c["font_size"] = int(self.vars["font_size"].get())
        c["font_bold"] = bool(self.vars["font_bold"].get())
        c["custom_chrome"] = bool(self.vars["custom_chrome"].get())
        c["titlebar"] = bool(self.vars["titlebar"].get())
        c["titlebar_text"] = self.vars["titlebar_text"].get()
        c["border_thickness"] = int(self.vars["border_thickness"].get())
        c["meter_char"] = (self.vars["meter_char"].get() or "|")[:1]
        c["thr_low"] = int(self.vars["thr_low"].get())
        c["thr_med"] = int(self.vars["thr_med"].get())
        c["cpu_hot"] = float(self.vars["cpu_hot"].get())
        c["cpu_warm"] = float(self.vars["cpu_warm"].get())
        c["mem_warm"] = float(self.vars["mem_warm"].get())
        c["theme"] = self.app.theme
        self.app.apply_runtime()
        self.win.destroy()


def main():
    load_bundled_fonts()
    try:
        app = HtopApp()
    except Exception as e:
        root = tk.Tk(); root.withdraw()
        messagebox.showerror("Htop for Windows", f"Failed to start:\n{e}")
        raise
    app.run()


if __name__ == "__main__":
    main()
