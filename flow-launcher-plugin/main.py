# -*- coding: utf-8 -*-
"""
Flow Launcher plugin: Htop
==========================
Type the action keyword ("htop") in Flow Launcher to:
  * see a live system summary (CPU %, RAM used/total, swap, uptime)
  * list the heaviest processes (sorted by CPU)
  * filter processes by name   ->   `htop chrome`
  * press Enter on a process    ->   kill it
  * open the full "Htop for Windows" window

This plugin talks Flow Launcher's JSON-RPC directly (no flowlauncher pip
package needed); only `psutil` is required and is vendored into ./lib.

Author: Ahmed Bayoumi
"""

import os
import sys
import json

# --- make vendored deps importable (psutil installed into ./lib) ----------
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
LIB_DIR = os.path.join(PLUGIN_DIR, "lib")
if LIB_DIR not in sys.path:
    sys.path.insert(0, LIB_DIR)

ICON = os.path.join("Images", "icon.png")

try:
    import psutil
    PSUTIL_ERR = None
except Exception as e:                       # pragma: no cover
    psutil = None
    PSUTIL_ERR = str(e)


# --------------------------------------------------------------------------- #
#  helpers
# --------------------------------------------------------------------------- #
def human_bytes(n):
    n = float(n or 0)
    for unit, div in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2),
                      ("KB", 1024)):
        if n >= div:
            return f"{n/div:.1f} {unit}"
    return f"{int(n)} B"


def fmt_uptime(seconds):
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def find_app():
    """Locate the Htop for Windows app (exe or .py) to launch."""
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     "Programs", "HtopWindows", "HtopWindows.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""),
                     "HtopWindows", "HtopWindows.exe"),
        os.path.join(PLUGIN_DIR, "..", "app", "dist", "HtopWindows.exe"),
        os.path.join(PLUGIN_DIR, "..", "app", "htop_windows.py"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return os.path.abspath(c)
    return None


def result(title, subtitle="", method=None, params=None,
           context=None, dont_hide=False, ico=ICON):
    r = {"Title": title, "SubTitle": subtitle, "IcoPath": ico}
    if method:
        r["JsonRPCAction"] = {"method": method, "parameters": params or [],
                              "dontHideAfterAction": dont_hide}
    if context is not None:
        r["ContextData"] = context
    return r


# --------------------------------------------------------------------------- #
#  query
# --------------------------------------------------------------------------- #
def do_query(query):
    if psutil is None:
        return [result("psutil is not installed in this plugin",
                       f"Run setup.bat in the plugin folder. ({PSUTIL_ERR})")]

    query = (query or "").strip().lower()
    results = []

    # --- system summary header ---
    # NOTE: a Flow plugin runs as a fresh, short-lived process on EVERY
    # keystroke, so per-process CPU% (which needs a delta baseline) is
    # meaningless here and the old double-pass + sleep just made typing laggy.
    # We sort by memory (instantaneous and accurate) and read system CPU once.
    cpu = psutil.cpu_percent(interval=0.1)   # single quick read for the header
    vm = psutil.virtual_memory()
    try:
        sw = psutil.swap_memory()
        swap_str = f"Swap {sw.percent:.0f}%"
    except Exception:
        swap_str = "Swap n/a"
    try:
        up = fmt_uptime(__import__("time").time() - psutil.boot_time())
    except Exception:
        up = "?"
    results.append(result(
        f"CPU {cpu:.0f}%   RAM {vm.percent:.0f}%  "
        f"({human_bytes(vm.used)} / {human_bytes(vm.total)})",
        f"{swap_str}   Uptime {up}   "
        f"{psutil.cpu_count(logical=True)} logical CPUs   "
        f"-  press Enter to open the full Htop window",
        method="open_app"))

    # --- gather processes (sorted by memory, instant) ---
    procs = []
    for p in psutil.process_iter(attrs=["pid", "name", "memory_percent",
                                        "memory_info"]):
        try:
            info = p.info
            name = info.get("name") or ""
            if query and query not in name.lower() and query not in str(info["pid"]):
                continue
            mi = info.get("memory_info")
            procs.append({
                "pid": info["pid"],
                "name": name,
                "mem": info.get("memory_percent") or 0.0,
                "rss": mi.rss if mi else 0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    procs.sort(key=lambda d: d["mem"], reverse=True)
    for d in procs[:25]:
        results.append(result(
            f"{d['name']}  (PID {d['pid']})",
            f"RAM {d['mem']:.1f}%  ({human_bytes(d['rss'])})   "
            f"-  press Enter to KILL this process",
            method="kill", params=[d["pid"], d["name"]],
            context=[d["pid"], d["name"]]))

    if len(results) == 1:
        results.append(result("No matching processes",
                              f"No process name contains '{query}'"))
    return results


# --------------------------------------------------------------------------- #
#  context menu (right-arrow / shift+enter on a process)
# --------------------------------------------------------------------------- #
def do_context_menu(data):
    if not data:
        return []
    pid, name = data[0], (data[1] if len(data) > 1 else "")
    return [
        result(f"Kill {name} (PID {pid})", "Terminate this process",
               method="kill", params=[pid, name]),
        result("Open full Htop window", "Launch Htop for Windows",
               method="open_app"),
    ]


# --------------------------------------------------------------------------- #
#  actions
# --------------------------------------------------------------------------- #
def do_kill(pid, name=""):
    try:
        p = psutil.Process(int(pid))
        p.terminate()
        try:
            p.wait(timeout=2)
        except Exception:
            p.kill()
        msg = f"Killed {name or ''} (PID {pid})"
    except psutil.AccessDenied:
        msg = f"Access denied killing PID {pid} (try running Flow as admin)"
    except Exception as e:
        msg = f"Could not kill PID {pid}: {e}"
    # show a result so the user gets feedback if the window stays open
    return [result(msg, "", method="reload")]


def do_open_app():
    app = find_app()
    try:
        if app and app.lower().endswith(".exe"):
            os.startfile(app)               # noqa: S606 - intended launch
        elif app:
            import subprocess
            subprocess.Popen([sys.executable or "python", app],
                             creationflags=0x00000008)  # DETACHED_PROCESS
        else:
            return [result("Htop for Windows app not found",
                          "Install it, or build app\\dist\\HtopWindows.exe")]
    except Exception as e:
        return [result(f"Could not launch app: {e}", "")]
    return []


# --------------------------------------------------------------------------- #
#  JSON-RPC dispatch (supports argv and stdin transports)
# --------------------------------------------------------------------------- #
def read_request():
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return json.loads(sys.argv[1])
    raw = sys.stdin.read()
    return json.loads(raw) if raw.strip() else {"method": "query",
                                                "parameters": [""]}


def main():
    try:
        req = read_request()
    except Exception:
        req = {"method": "query", "parameters": [""]}

    method = req.get("method", "query")
    params = req.get("parameters", [])

    if method == "query":
        out = do_query(params[0] if params else "")
    elif method == "context_menu":
        out = do_context_menu(params[0] if params else [])
    elif method == "kill":
        out = do_kill(*params)
    elif method == "open_app":
        out = do_open_app()
    elif method == "reload":
        out = do_query("")
    else:
        out = do_query("")

    sys.stdout.write(json.dumps({"result": out}))


if __name__ == "__main__":
    main()
