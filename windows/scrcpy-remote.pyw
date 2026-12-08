"""
scrcpy-remote GUI — pick one or more Android devices and mirror them.

Usage:
    pythonw scrcpy-remote.pyw          (no console)
    python  scrcpy-remote.pyw          (with console, for debugging)

Features:
    - Scans adb for connected devices (USB + Wi-Fi)
    - Checkbox list: tick any device(s) to mirror
    - "Mirror selected" launches scrcpy for each checked device
    - Refresh button to rescan
    - Per-device status indicator
    - scrcpy args field (e.g. -m 1080 for lower resolution)
    - Favorites list: save TCP/IP devices for auto-connect on every launch
    - Nicknames / device names: favorites show "IP — name", device list has
      a Name column (favorite nickname first, else getprop device model)
    - Per-device control panel: docks beside each scrcpy mirror window and
      follows it across monitors — wake / power / sleep, screenshot,
      home / back / recents, menu, notification shade, rotate, volume, stop
    - Screen column: live awake/asleep wakefulness (dumpsys power)
"""
import os
import re
import json
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

def find_scrcpy():
    """Locate scrcpy.exe: prefer same dir, then PATH, then common locations."""
    candidates = [
        os.path.join(SCRIPT_DIR, "scrcpy.exe"),
        os.path.join(os.path.expanduser("~"), "android-sdk", "platform-tools", "scrcpy.exe"),
    ]
    # Also search PATH
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, "scrcpy.exe")
        if os.path.isfile(p):
            candidates.append(p)
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None

def find_adb():
    """Locate adb.exe: prefer platform-tools, then same dir as scrcpy, then PATH."""
    candidates = [
        os.path.join(os.path.expanduser("~"), "android-sdk", "platform-tools", "adb.exe"),
        os.path.join(SCRIPT_DIR, "adb.exe"),
    ]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, "adb.exe")
        if os.path.isfile(p):
            candidates.append(p)
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None

CREATE_NO_WINDOW = 0x08000000

# Control-strip geometry: fixed width, docked FLUSH against the mirror
# (zero gap), exactly as tall as the mirror window. When the mirror is
# maximized/fullscreen with no room beside it, the mirror is narrowed by
# STRIP_W so mirror + strip fit side by side on the monitor.
STRIP_W = 96

# --- Win32 window helpers: locate each device's scrcpy window (by owning
# process PID — scrcpy titles windows with the device MODEL, which is
# ambiguous when several identical devices are mirrored) so the control
# panel can dock beside it. No-ops on non-Windows. ---
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32

    def _enum_windows():
        """[(hwnd, pid)] for all visible top-level windows."""
        out = []
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if _user32.IsWindowVisible(hwnd):
                pid = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.append((hwnd, pid.value))
            return True

        _user32.EnumWindows(proc_type(_cb), 0)
        return out

    def _window_rect(hwnd):
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom)

    def _is_iconic(hwnd):
        return bool(_user32.IsIconic(hwnd))

    def _is_window(hwnd):
        return bool(_user32.IsWindow(hwnd))

    # Virtual desktop bounds (all monitors combined). Tk's
    # winfo_screenwidth()/height() only report the PRIMARY monitor, which
    # breaks panel docking when a mirror window lives on an extended display.
    def _virtual_screen_rect():
        x = _user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        y = _user32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
        w = _user32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
        h = _user32.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
        return (x, y, x + w, y + h)

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    _user32.MonitorFromWindow.restype = wintypes.HANDLE
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE,
                                        ctypes.POINTER(_MONITORINFO)]

    def _monitor_rect(hwnd):
        """Rect of the monitor a window sits on (virtual-screen coords).
        Falls back to the whole virtual desktop on error."""
        try:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(mi)
            mon = _user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if mon and _user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                r = mi.rcMonitor
                return (r.left, r.top, r.right, r.bottom)
        except Exception:
            pass
        return _virtual_screen_rect()

    # --- Window manipulation: when a maximized/fullscreen mirror leaves no
    # room beside it for the control strip, the mirror window is narrowed by
    # STRIP_W so mirror + strip fit side by side on that monitor. ---
    _user32.MoveWindow.restype = wintypes.BOOL
    _user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.BOOL]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.IsZoomed.restype = wintypes.BOOL
    _user32.IsZoomed.argtypes = [wintypes.HWND]

    def _is_zoomed(hwnd):
        return bool(_user32.IsZoomed(hwnd))
else:
    def _enum_windows():
        return []

    def _window_rect(hwnd):
        return (0, 0, 0, 0)

    def _is_iconic(hwnd):
        return False

    def _is_window(hwnd):
        return False

    def _virtual_screen_rect():
        return (0, 0, 0, 0)

    def _monitor_rect(hwnd):
        return _virtual_screen_rect()

    def _is_zoomed(hwnd):
        return False


# --- Favorites storage ---------------------------------------------------
def _config_dir():
    cfg = os.path.join(os.path.expanduser("~"), ".config", "android-scrcpy-remote")
    os.makedirs(cfg, exist_ok=True)
    return cfg

def _favorites_path():
    return os.path.join(_config_dir(), "favorites.json")

def load_favorites():
    """Load favorites list; return a list of ip:port strings."""
    path = _favorites_path()
    try:
        with open(path, "r") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return []

def save_favorites(favs):
    """Save favorites list as JSON."""
    path = _favorites_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(favs, f, indent=2)

# --- Favorite nicknames (sidecar file) -----------------------------------
# Nicknames live in a SEPARATE file so favorites.json stays a plain list of
# ip:port strings — the .bat/.sh launchers and other tools keep working.
def _names_path():
    return os.path.join(_config_dir(), "favorite_names.json")

def load_favorite_names():
    """Load {ip:port: nickname} map."""
    path = _names_path()
    try:
        with open(path, "r") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {}

def save_favorite_name(addr, name):
    """Set (or clear, with name='') the nickname for one favorite address."""
    names = load_favorite_names()
    name = (name or "").strip()
    if name:
        names[addr] = name
    else:
        names.pop(addr, None)
    os.makedirs(_config_dir(), exist_ok=True)
    with open(_names_path(), "w") as f:
        json.dump(names, f, indent=2)

def connect_all_favorites(adb):
    """Attempt to adb connect all favorite devices (non-destructive).
    If a favorite is already connected, adb connect is a no-op.
    Returns list of (ip, ok) tuples for logging.
    """
    results = []
    for fav in load_favorites():
        ok, _ = adb_connect_retry(adb, fav)
        results.append((fav, ok))
    return results

def adb_connect_retry(adb, serial, attempts=8, delay=1.5, timeout=8):
    """'adb connect <serial>' with retry/backoff (no USB required).

    After adbd restarts — most commonly the few-second window right after
    'adb tcpip 5555' flips a device into TCP mode, or when a network transport
    drops — port 5555 refuses connections and returns 10061 "No connection
    could be made because the target machine actively refused it". An immediate
    single connect lands in that window and fails. Retrying with backoff waits
    for the listener to come up, so recovery works over Wi-Fi/ethernet alone.

    Note: this does NOT re-arm tcpip mode itself. If the device booted back into
    USB mode (tcpip is not persisted across reboots on stock builds), the port
    is genuinely closed and only a one-time 'adb tcpip' from a USB transport can
    re-enable it — see the project notes.

    Returns (ok: bool, last_output: str).
    """
    last = ""
    for i in range(attempts):
        try:
            out = subprocess.check_output(
                [adb, "connect", serial], timeout=timeout,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW,
            ).decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            out = "connect timed out (device still coming up)"
        except Exception as e:
            out = str(e)
        last = out.strip()
        low = out.lower()
        if "connected" in low or "already" in low:
            return (True, last)
        # Escalating backoff: short waits for the quick tcpip-restart window,
        # longer toward the end. A hang (timeout) means the device is still
        # booting, so wait a bit extra.
        wait = min(delay * (i + 1), 8.0)
        if "timed out" in low:
            wait += 4.0
        time.sleep(wait)
    return (False, last)

def get_devices(adb):
    """Run 'adb devices -l' and return list of (serial, model, transport)."""
    try:
        out = subprocess.check_output(
            [adb, "devices", "-l"],
            timeout=8,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="replace")
    except Exception:
        return []

    devices = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of") or line.startswith("*"):
            continue
        # Format: SERIAL<tab>device<space>product:... model:... ...
        m = re.match(r"^(\S+)\s+device\b(.*)", line)
        if not m:
            continue
        serial = m.group(1)
        info = m.group(2).strip()
        model = ""
        tm = re.search(r"model:(\S+)", info)
        if tm:
            model = tm.group(1)
        transport = "Wi-Fi" if _is_wifi_serial(serial) else "USB"
        devices.append((serial, model, transport))
    return devices


def _is_wifi_serial(serial):
    """Detect if a serial string indicates a TCP/IP/Wireless ADB connection.
    Covers classic ip:port format and Android 11+ wireless adb serials like
    adb-<id>._adb-tls-connect._tcp.
    """
    if ":" in serial:
        return True
    s = serial.lower()
    # Android 11+ wireless adb serials end with _tcp
    if "_tcp" in s:
        return True
    return False


def get_device_name(adb, serial, timeout=4):
    """Human-readable device name via 'getprop ro.product.model' (e.g. ZEC500).
    Returns '' if the device doesn't answer in time."""
    try:
        out = subprocess.check_output(
            [adb, "-s", serial, "shell", "getprop ro.product.model"],
            timeout=timeout,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="replace").strip()
        return out or ""
    except Exception:
        return ""


def get_screen_state(adb, serial, timeout=5):
    """Live screen wakefulness via 'dumpsys power' → 'awake'/'asleep'/'dozing'/''."""
    try:
        out = subprocess.check_output(
            [adb, "-s", serial, "shell", "dumpsys power"],
            timeout=timeout,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        ).decode("utf-8", errors="replace")
    except Exception:
        return ""
    m = re.search(r"mWakefulness=(\w+)", out)
    return m.group(1).lower() if m else ""


class App:
    def __init__(self, root):
        self.root = root
        self.scrcpy = find_scrcpy()
        self.adb = find_adb()
        self.devices = []          # list of (serial, model, transport)
        self.check_vars = {}       # serial -> BooleanVar
        self.running = {}          # serial -> subprocess.Popen
        self.name_cache = {}       # serial -> friendly device name (getprop)
        self.live_names = {}       # serial -> name shown in the device list
        self.control_panels = {}   # serial -> Toplevel control panel (docked beside scrcpy window)
        self._hwnd_cache = {}      # serial -> scrcpy window HWND
        self._panel_rects = {}     # serial -> last-seen scrcpy window rect (move detection)
        self._panel_labels = {}    # serial -> header label widget of the strip
        self._panel_base_names = {}  # serial -> strip header text (without "— mirror stopped")
        self._closing = False      # set on quit; stops the pollers

        root.title("scrcpy — Android Remote Control")
        root.geometry("880x640")
        root.minsize(640, 480)

        # --- Scrcpy status bar ---
        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        if self.scrcpy:
            ttk.Label(top, text=f"scrcpy: {self.scrcpy}", foreground="#060").pack(side="left")
        else:
            ttk.Label(top, text="scrcpy.exe NOT FOUND", foreground="#c00").pack(side="left")
        if self.adb:
            ttk.Label(top, text=f"  adb: {self.adb}", foreground="#060").pack(side="left")
        else:
            ttk.Label(top, text="  adb.exe NOT FOUND", foreground="#c00").pack(side="left")

        # --- Favorites bar ---
        fav_frame = ttk.Frame(root, padding=(8, 4))
        fav_frame.pack(fill="x")
        ttk.Label(fav_frame, text="Favorites:").pack(side="left")
        self.btn_manage_favs = ttk.Button(fav_frame, text="Manage favorites", command=self.show_favorites_dialog)
        self.btn_manage_favs.pack(side="right")
        self.fav_label = ttk.Label(fav_frame, text="(none)", foreground="#888",
                                   wraplength=600, justify="left")
        self.fav_label.pack(side="left", padx=6, fill="x", expand=True)

        # --- Device list frame ---
        list_frame = ttk.LabelFrame(root, text="Connected devices", padding=6)
        list_frame.pack(fill="both", expand=True, padx=8, pady=4)

        # Treeview with checkbox column + serial + name + model + transport + screen + status
        cols = ("serial", "name", "model", "transport", "screen", "status")
        self.tree = ttk.Treeview(list_frame, columns=cols, selectmode="browse", show="headings")
        self.tree.heading("serial", text="Serial")
        self.tree.heading("name", text="Name")
        self.tree.heading("model", text="Model")
        self.tree.heading("transport", text="Transport")
        self.tree.heading("screen", text="Screen")
        self.tree.heading("status", text="Status")
        self.tree.column("serial", width=170, anchor="w")
        self.tree.column("name", width=140, anchor="w")
        self.tree.column("model", width=80, anchor="w")
        self.tree.column("transport", width=55, anchor="center")
        self.tree.column("screen", width=60, anchor="center")
        self.tree.column("status", width=95, anchor="w")
        self.tree.pack(fill="both", expand=True)

        # Scrollbar
        vsb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")

        # --- Args frame ---
        args_frame = ttk.Frame(root, padding=(8, 4))
        args_frame.pack(fill="x")
        ttk.Label(args_frame, text="scrcpy args:").pack(side="left")
        self.args_var = tk.StringVar(value="")
        ttk.Entry(args_frame, textvariable=self.args_var, width=40).pack(side="left", padx=6)
        ttk.Label(args_frame, text="(e.g. -m 1080  -f  --always-on-top)", foreground="#666").pack(side="left")

        # --- Button bar ---
        btns = ttk.Frame(root, padding=8)
        btns.pack(fill="x")
        self.btn_refresh = ttk.Button(btns, text="Refresh", command=self.refresh)
        self.btn_refresh.pack(side="left")
        self.btn_connect_tcp = ttk.Button(btns, text="Connect TCP", command=self.connect_tcp)
        self.btn_connect_tcp.pack(side="left", padx=4)
        self.btn_select_all = ttk.Button(btns, text="Select all", command=self.select_all)
        self.btn_select_all.pack(side="left", padx=4)
        self.btn_deselect_all = ttk.Button(btns, text="Deselect all", command=self.deselect_all)
        self.btn_deselect_all.pack(side="left")
        self.btn_mirror = ttk.Button(btns, text="Mirror selected", command=self.mirror_selected, style="Accent.TButton")
        self.btn_mirror.pack(side="left", padx=8)
        self.btn_stop_all = ttk.Button(btns, text="Stop all", command=self.stop_all)
        self.btn_stop_all.pack(side="right")

        # --- Log area ---
        log_frame = ttk.LabelFrame(root, text="Log", padding=4)
        log_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        log_inner = ttk.Frame(log_frame)
        log_inner.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_inner, height=8, state="disabled", wrap="word", font=("Consolas", 9))
        self.log_text.pack(side="left", fill="both", expand=True)
        log_sbar = ttk.Scrollbar(log_inner, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_sbar.set)
        log_sbar.pack(side="right", fill="y")

        self.refresh()
        # Keep the Screen column (awake/asleep) live + control panels docked
        self.root.after(10000, self._poll_screens)
        self.root.after(200, self._track_panels)

    # ---------- helpers ----------
    def log(self, msg):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ---------- device scan ----------
    def refresh(self):
        if not self.adb:
            messagebox.showerror("adb not found", "adb.exe not found. Install Android platform-tools.")
            return
        self.log("Scanning for devices…")

        def scan():
            devs = get_devices(self.adb)
            # Fetch friendly device names (getprop ro.product.model) on the
            # worker thread; cached per serial so refreshes stay fast.
            names = {}
            for serial, model, _transport in devs:
                nm = self.name_cache.get(serial)
                if not nm:
                    nm = get_device_name(self.adb, serial)
                    if nm:
                        self.name_cache[serial] = nm
                names[serial] = nm or model or ""
            # Live screen wakefulness (awake/asleep) — not cached, it changes.
            screens = {}
            for serial, _model, _transport in devs:
                screens[serial] = get_screen_state(self.adb, serial)
            self.root.after(0, lambda: self._update_devices(devs, names, screens))

        threading.Thread(target=scan, daemon=True).start()

    # ---------- TCP reconnection (retry/backoff, no USB required) ----------
    def connect_tcp(self):
        """Reconnect an ethernet/Wi-Fi device by its IP:port, retrying with
        backoff across the adbd-restart window (the 10061 'actively refused'
        case). Ask for the IP:port (default 5555), run the retry on a worker
        thread so the GUI stays responsive, then refresh the device list.
        """
        if not self.adb:
            messagebox.showerror("adb not found", "adb.exe not found. Install Android platform-tools.")
            return

        # Pre-fill with any currently-listed Wi-Fi device's IP (port stripped).
        default_ip = ""
        for serial, _m, t in self.devices:
            if t == "Wi-Fi" and ":" in serial:
                default_ip = serial.split(":")[0]
                break
        target = simpledialog.askstring(
            "Connect TCP",
            "Device IP (or IP:port) to connect to:",
            initialvalue=default_ip,
            parent=self.root,
        )
        if not target:
            return
        target = target.strip()
        if not target:
            return
        serial = target if ":" in target else f"{target}:5555"
        self.log(f"Connecting to {serial} (retry/backoff)…")
        self.btn_connect_tcp.configure(state="disabled")

        def work():
            ok, last = adb_connect_retry(self.adb, serial)
            self.root.after(0, lambda: self.btn_connect_tcp.configure(state="normal"))
            if ok:
                self.root.after(0, lambda s=serial: self.log(f"[OK  ] connected {s}"))
            else:
                self.root.after(0, lambda s=serial, l=last: self.log(f"[FAIL] {s}: {l}"))
            self.root.after(0, self.refresh)

        threading.Thread(target=work, daemon=True).start()

    # ---------- Favorites management ----------
    def show_favorites_dialog(self):
        """Show a dialog to manage the favorites list."""
        dlg = tk.Toplevel(self.root)
        dlg.title("Manage Favorites")
        dlg.geometry("520x420")
        dlg.transient(self.root)
        dlg.grab_set()

        ttk.Label(dlg, text="Saved TCP/IP devices (auto-connected on launch)").pack(pady=(10, 4))

        # Listbox with scrollbar
        list_frame = ttk.Frame(dlg)
        list_frame.pack(fill="both", expand=True, padx=10, pady=4)

        sb = ttk.Scrollbar(list_frame, orient="vertical")
        sb.pack(side="right", fill="y")

        lb = tk.Listbox(list_frame, yscrollcommand=sb.set, height=10)
        lb.pack(side="left", fill="both", expand=True)
        sb.config(command=lb.yview)

        def update_list():
            lb.delete(0, "end")
            for fav in load_favorites():
                lb.insert("end", self._fav_display(fav))
            self._update_fav_bar()

        update_list()

        def on_delete(event):
            sel = lb.curselection()
            if sel:
                self._remove_from_list([sel[0]])
                update_list()
        dlg.bind("<Delete>", on_delete)

        # Buttons row 1
        btn_frame1 = ttk.Frame(dlg)
        btn_frame1.pack(fill="x", padx=10, pady=(4, 0))
        ttk.Button(btn_frame1, text="Add", command=lambda: self._add_favorite_dialog(dlg, lb, update_list)).pack(side="left", padx=4)
        ttk.Button(btn_frame1, text="Rename…", command=lambda: self._rename_favorite_dialog(lb, update_list)).pack(side="left", padx=4)
        ttk.Button(btn_frame1, text="Remove selected", command=lambda: self._remove_favorite_from_list(lb, update_list)).pack(side="left", padx=4)
        ttk.Button(btn_frame1, text="Auto-connect all", command=lambda: self._auto_connect_favorites_thread(dlg)).pack(side="left", padx=4)

        # Buttons row 2
        btn_frame2 = ttk.Frame(dlg)
        btn_frame2.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(btn_frame2, text="Close", command=dlg.destroy).pack(side="right")

        self._update_fav_bar()

    def _add_favorite_dialog(self, parent_dlg, listbox, update_list):
        """Ask for IP:port and add to favorites."""
        # Default: use any currently-listed Wi-Fi device's IP
        default_ip = ""
        for serial, _m, t in self.devices:
            if t == "Wi-Fi" and ":" in serial:
                default_ip = serial.split(":")[0]
                break

        target = simpledialog.askstring(
            "Add Favorite",
            "Device IP (or IP:port) to add:\n(e.g. 192.168.22.114:5555 or just 192.168.22.114)",
            initialvalue=default_ip,
            parent=parent_dlg,
        )
        if not target:
            return
        target = target.strip()
        if not target:
            return

        # Ensure port is present
        if ":" not in target:
            target = f"{target}:5555"

        favs = load_favorites()
        if target in favs:
            messagebox.showinfo("Already exists", f"'{target}' is already in favorites.", parent=parent_dlg)
            return

        # Optional nickname — prefill with the live device name if it's connected now
        default_nick = self.live_names.get(target, "")
        nick = simpledialog.askstring(
            "Set Nickname",
            f"Nickname for {target} (optional):",
            initialvalue=default_nick,
            parent=parent_dlg,
        )
        if nick is not None and nick.strip():
            save_favorite_name(target, nick)

        favs.append(target)
        save_favorites(favs)
        update_list()
        self.log(f"Added to favorites: {self._fav_display(target)}")

        # Auto-connect immediately
        def work():
            ok, _ = adb_connect_retry(self.adb, target)
            self.root.after(0, self.refresh)
        threading.Thread(target=work, daemon=True).start()

    def _remove_favorite_from_list(self, listbox, update_list):
        sel = listbox.curselection()
        if not sel:
            messagebox.showinfo("No selection", "Select a device to remove.", parent=self.root)
            return
        self._remove_from_list(list(sel))
        update_list()

    def _remove_from_list(self, indices):
        for idx in sorted(indices, reverse=True):
            favs = load_favorites()
            if idx < len(favs):
                addr = favs.pop(idx)
                save_favorites(favs)
                save_favorite_name(addr, "")   # drop the stale nickname too

    def _rename_favorite_dialog(self, listbox, update_list):
        """Set/change the nickname shown after a favorite's IP."""
        sel = listbox.curselection()
        if not sel:
            messagebox.showinfo("No selection", "Select a favorite to rename.", parent=self.root)
            return
        favs = load_favorites()
        if sel[0] >= len(favs):
            return
        addr = favs[sel[0]]
        current = load_favorite_names().get(addr, "")
        nick = simpledialog.askstring(
            "Set Nickname",
            f"Nickname for {addr}\n(empty = fall back to the device name):",
            initialvalue=current,
            parent=self.root,
        )
        if nick is None:
            return
        save_favorite_name(addr, nick)
        update_list()
        self.log(f"Favorite {addr} → {nick.strip() or '(device name)'}")

    def _auto_connect_favorites_thread(self, parent_dlg):
        """Attempt to connect all favorites (non-blocking)."""
        self.log("Auto-connecting favorites…")
        results = connect_all_favorites(self.adb)
        for fav, ok in results:
            if ok:
                self.log(f"  [OK  ] {fav}")
            else:
                self.log(f"  [FAIL] {fav}")
        self.root.after(0, self.refresh)
        self.root.after(3000, lambda: messagebox.showinfo("Done", "Auto-connect attempt complete.", parent=parent_dlg))

    def _fav_display(self, addr, names=None, live=None):
        """'ip:port — name' for display. Name = favorite nickname, else the
        live device name of the currently-connected serial, else just the addr."""
        if names is None:
            names = load_favorite_names()
        if live is None:
            live = getattr(self, "live_names", {})
        nick = (names.get(addr) or live.get(addr) or "").strip()
        return f"{addr} — {nick}" if nick else addr

    def _update_fav_bar(self):
        favs = load_favorites()
        if not favs:
            self.fav_label.configure(text="(none)", foreground="#888")
        else:
            names = load_favorite_names()
            live = getattr(self, "live_names", {})
            text = "  ·  ".join(self._fav_display(f, names, live) for f in favs)
            self.fav_label.configure(text=text, foreground="#666")

    def _update_devices(self, devs, names=None, screens=None):
        self.devices = devs
        self.live_names = names or {}
        screens = screens or {}
        fav_names = load_favorite_names()
        self.tree.delete(*self.tree.get_children())
        self.check_vars.clear()

        for serial, model, transport in devs:
            var = tk.BooleanVar(value=True)   # default: selected
            self.check_vars[serial] = var
            status = "running" if serial in self.running and self.running[serial].poll() is None else "idle"
            # Favorite nickname wins; else the fetched device name; else model code
            name = fav_names.get(serial) or self.live_names.get(serial) or model
            self.tree.insert("", "end", iid=serial,
                             values=(serial, name, model, transport, screens.get(serial, ""), status))
            # Bind checkbox via tag — use a small trick: show a ☑/☐ prefix in serial column
            self._update_row_icon(serial)

        if not devs:
            self.log("No ADB devices found.")
        else:
            self.log(f"Found {len(devs)} device(s).")
        self._update_fav_bar()

    def _update_row_icon(self, serial):
        var = self.check_vars.get(serial)
        if var is None:
            return
        children = self.tree.get_children()
        if serial not in children:
            return
        prefix = "☑ " if var.get() else "☐ "
        vals = self.tree.item(serial, "values")
        if vals:
            vals = list(vals)
            vals[0] = prefix + vals[0].lstrip("☑☐ ").strip()
            self.tree.item(serial, values=vals)

    # ---------- device right-click context menu ----------
    def on_tree_button3(self, event):
        """Right-click on a device row: offer 'Add to Favorites' for TCP devices."""
        row = self.tree.identify_row(event.y)
        if not row or row not in self.tree.get_children():
            return
        vals = self.tree.item(row, "values")
        if not vals:
            return
        serial = vals[0].lstrip("☑☐ ").strip()
        transport = vals[3] if len(vals) > 3 else ""
        # Only offer for TCP/Wi-Fi devices
        if transport != "Wi-Fi":
            return
        # Show context menu
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(
            label="Add to favorites",
            command=lambda s=serial: self._add_tcp_to_favorites(s),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _add_tcp_to_favorites(self, serial):
        """Add a TCP device serial to favorites (non-blocking connect).
        The live device name is auto-saved as the nickname (rename later via
        Manage favorites → Rename…)."""
        favs = load_favorites()
        if serial in favs:
            messagebox.showinfo("Already exists",
                f"'{serial}' is already in favorites.", parent=self.root)
            return
        nick = (self.live_names.get(serial) or "").strip()
        if nick:
            save_favorite_name(serial, nick)
        favs.append(serial)
        save_favorites(favs)
        self.log(f"Added to favorites: {self._fav_display(serial)}")
        self._update_fav_bar()
        # Auto-connect in background
        def work():
            ok, _ = adb_connect_retry(self.adb, serial)
            self.root.after(0, self.refresh)
        threading.Thread(target=work, daemon=True).start()

    # ---------- device actions (key events / screenshot) ----------
    def _adb_shell(self, serial, shell_cmd, timeout=8):
        """Run one adb shell command; return (ok, output). Call from a worker thread."""
        try:
            out = subprocess.run(
                [self.adb, "-s", serial, "shell", shell_cmd],
                capture_output=True, timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            ).stdout.decode("utf-8", errors="replace")
            return (True, out.strip())
        except subprocess.TimeoutExpired:
            return (False, "timed out")
        except Exception as e:
            return (False, str(e))

    def send_keyevent(self, keycode, name, serials):
        """'adb shell input keyevent <keycode>' to the given device serials."""
        if not self.adb:
            return
        self.log(f"→ {name} ({keycode}) to {len(serials)} device(s)")

        def work():
            for s in serials:
                ok, out = self._adb_shell(s, f"input keyevent {keycode}")
                msg = f"[{'OK  ' if ok else 'FAIL'}] {s}: {name}" + ("" if ok else f" — {out}")
                if ok:
                    self.root.after(0, lambda m=msg: self.log(m))
                else:
                    self.root.after(0, lambda m=msg, ser=s: (
                        self.log(m), self._toast(f"{name} failed — {ser}\n{out}", False)))
            self.root.after(0, self._poll_screens_once)

        threading.Thread(target=work, daemon=True).start()

    def send_notif(self, serials):
        """Open the notification shade via 'cmd statusbar expand-notifications'.

        The old KEYCODE_EXPAND keyevent is a legacy keycode that modern
        Android no longer maps to the shade, so it silently did nothing.
        The statusbar shell command talks to SystemUI directly and works on
        AOSP and most OEM builds; fall back to the keyevent where it's absent.
        """
        if not self.adb:
            return
        self.log(f"→ notification shade to {len(serials)} device(s)")

        def work():
            for s in serials:
                ok, out = self._adb_shell(s, "cmd statusbar expand-notifications")
                unsupported = (not ok) or re.search(
                    r"(?i)error|unknown|invalid|usage|not found", out)
                if unsupported:
                    ok, out = self._adb_shell(s, "input keyevent KEYCODE_EXPAND")
                msg = f"[{'OK  ' if ok else 'FAIL'}] {s}: notification shade" + ("" if ok else f" — {out}")
                if ok:
                    self.root.after(0, lambda m=msg: self.log(m))
                else:
                    self.root.after(0, lambda m=msg, ser=s: (
                        self.log(m), self._toast(f"Notif failed — {ser}\n{out}", False)))
            self.root.after(0, self._poll_screens_once)

        threading.Thread(target=work, daemon=True).start()

    def send_rotate(self, serials):
        """Cycle screen rotation: user_rotation 0°→90°→180°→270°→0°.

        Writes 'settings put system user_rotation N' (N = 0..3). Auto-rotate
        (accelerometer_rotation=1) would instantly override the manual value,
        so it is switched off when active — and the log says so.
        """
        if not self.adb:
            return
        names = {0: "0°", 1: "90°", 2: "180°", 3: "270°"}

        def work():
            for s in serials:
                ok, out = self._adb_shell(s, "settings get system user_rotation")
                try:
                    cur = int(out.strip())
                except ValueError:
                    cur = 0
                nxt = (cur + 1) % 4
                auto = self._adb_shell(s, "settings get system accelerometer_rotation")[1]
                if auto.strip() == "1":
                    self._adb_shell(s, "settings put system accelerometer_rotation 0")
                    self.root.after(0, lambda m=f"[{s}] auto-rotate off — manual rotation now sticks": self.log(m))
                ok2, out2 = self._adb_shell(s, f"settings put system user_rotation {nxt}")
                if ok2:
                    msg = f"[OK  ] {s}: rotation {names.get(cur, '?')} → {names[nxt]}"
                    self.root.after(0, lambda m=msg: self.log(m))
                else:
                    msg = f"[FAIL] {s}: rotation change — {out2}"
                    self.root.after(0, lambda m=msg, ser=s, o=out2: (
                        self.log(m), self._toast(f"Rotate failed — {ser}\n{o}", False)))
            self.root.after(0, self._poll_screens_once)

        threading.Thread(target=work, daemon=True).start()

    def screenshot(self, serials):
        """PNG screencap of the given devices → ~/Pictures/scrcpy-screenshots/.
        Wakes the screen first (a suspended device screencaps black), retries
        once on an empty capture, and reports via log line + toast popup."""
        if not self.adb:
            return
        shot_dir = os.path.join(os.path.expanduser("~"), "Pictures", "scrcpy-screenshots")

        def work():
            os.makedirs(shot_dir, exist_ok=True)
            for s in serials:
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", s)
                path = os.path.join(shot_dir, f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}.png")
                try:
                    size, err, r = 0, "", None
                    for attempt in (1, 2):
                        # Wake first: an asleep/suspended device screencaps black.
                        self._adb_shell(s, "input keyevent KEYCODE_WAKEUP", timeout=5)
                        time.sleep(1.0 if attempt == 1 else 1.5)
                        # exec-out (not shell) keeps the PNG binary-safe on Windows.
                        with open(path, "wb") as f:
                            r = subprocess.run(
                                [self.adb, "-s", s, "exec-out", "screencap", "-p"],
                                stdout=f, stderr=subprocess.PIPE, timeout=25,
                                creationflags=CREATE_NO_WINDOW,
                            )
                        err = (r.stderr or b"").decode("utf-8", errors="replace").strip()
                        size = os.path.getsize(path)
                        if size >= 1024:
                            break
                    if size < 1024:
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                        detail = err or "empty capture — device may be deeply suspended"
                        msg = f"[FAIL] {s}: screenshot — {detail}"
                        self.root.after(0, lambda m=msg, ser=s, d=detail: (
                            self.log(m), self._toast(f"Screenshot failed — {ser}\n{d}", False)))
                    else:
                        msg = f"[OK  ] screenshot: {path} ({size // 1024} KB)"
                        self.root.after(0, lambda m=msg, p=path: (
                            self.log(m), self._toast(f"Screenshot saved →\n{p}", True)))
                except Exception as e:
                    msg = f"[FAIL] {s}: screenshot — {e}"
                    estr = str(e)
                    # capture estr: the exception var 'e' is unbound after the
                    # except block, so the deferred lambda must not reference it
                    self.root.after(0, lambda m=msg, ser=s, e=estr: (
                        self.log(m), self._toast(f"Screenshot failed — {ser}\n{e}", False)))
            self.root.after(0, self._poll_screens_once)

        threading.Thread(target=work, daemon=True).start()

    def _toast(self, text, ok=True):
        """Small transient topmost notification, bottom-right of the screen.
        Replaces any toast already showing; auto-dismisses after 5 s."""
        prev = getattr(self, "_toast_win", None)
        if prev is not None:
            try:
                prev.destroy()
            except tk.TclError:
                pass
        t = self._toast_win = tk.Toplevel(self.root)
        t.overrideredirect(True)
        try:
            t.attributes("-topmost", True)
            t.attributes("-alpha", 0.96)
        except tk.TclError:
            pass
        fg = "#146b2d" if ok else "#a51010"
        bg = "#eefbf1" if ok else "#fdeeee"
        tk.Label(t, text=text, fg=fg, bg=bg, padx=12, pady=8,
                 font=("Segoe UI", 9, "bold"), wraplength=430,
                 justify="left").pack()
        t.update_idletasks()
        sw, sh = t.winfo_screenwidth(), t.winfo_screenheight()
        w, h = t.winfo_reqwidth(), t.winfo_reqheight()
        t.geometry(f"+{max(4, sw - w - 24)}+{max(4, sh - h - 64)}")
        t.after(5000, lambda: self._toast_dismiss(t))

    def _toast_dismiss(self, t):
        try:
            if getattr(self, "_toast_win", None) is t:
                self._toast_win = None
                t.destroy()
        except (tk.TclError, AttributeError):
            pass

    # ---------- per-device control strips (docked beside each scrcpy window) ----------
    def _show_control_panel(self, serial):
        """Open (or reuse) the vertical control strip for one mirrored device."""
        old = self.control_panels.get(serial)
        if old is not None and old.winfo_exists():
            old.lift()
            # reset a "— mirror stopped" header left over from a previous exit
            lbl = self._panel_labels.get(serial)
            base = self._panel_base_names.get(serial)
            if lbl is not None and base:
                try:
                    lbl.configure(text=base)
                except tk.TclError:
                    pass
            return
        fav_names = load_favorite_names()
        name = fav_names.get(serial) or self.live_names.get(serial) or serial
        panel = tk.Toplevel(self.root)
        panel.overrideredirect(True)  # frameless: Windows enforces a 120px min
                                      # width on captioned windows; frameless
                                      # strips can hug narrow side gaps
        panel.title(name)
        try:
            panel.attributes("-topmost", True)   # never hidden behind the mirror
        except tk.TclError:
            pass
        self.control_panels[serial] = panel
        panel.protocol("WM_DELETE_WINDOW", lambda s=serial: self._close_control_panel(s))

        inner = ttk.Frame(panel, padding=(3, 4))
        inner.pack(fill="both", expand=True)
        try:
            ttk.Style().configure("Strip.TButton", font=("Segoe UI", 8), padding=2)
        except tk.TclError:
            pass
        # Header: device name + close button (frameless → no title bar),
        # and drag-to-move on the header.
        hdr = ttk.Frame(inner)
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        hdr.columnconfigure(0, weight=1)
        name_lbl = ttk.Label(hdr, text=name, font=("Segoe UI", 8, "bold"))
        name_lbl.grid(row=0, column=0, sticky="w")
        self._panel_labels[serial] = name_lbl
        self._panel_base_names[serial] = name
        ttk.Button(hdr, text="×", width=2, style="Strip.TButton",
                   command=lambda s=serial: self._close_control_panel(s)).grid(
            row=0, column=1, padx=(2, 0))
        drag_off = [0, 0]

        def _drag_start(e):
            drag_off[0] = e.x_root - panel.winfo_x()
            drag_off[1] = e.y_root - panel.winfo_y()

        def _drag_move(e):
            panel.geometry(f"+{e.x_root - drag_off[0]}+{e.y_root - drag_off[1]}")

        for wdg in (hdr, *hdr.winfo_children()):
            wdg.bind("<Button-1>", _drag_start)
            wdg.bind("<B1-Motion>", _drag_move)
        buttons = [
            ("Wake", "KEYCODE_WAKEUP", "wake"),
            ("Power", "KEYCODE_POWER", "power toggle"),
            ("Sleep", "KEYCODE_SLEEP", "sleep"),
            ("Screenshot", None, None),
            ("Home", "KEYCODE_HOME", "home"),
            ("Back", "KEYCODE_BACK", "back"),
            ("Recents", "KEYCODE_APP_SWITCH", "recents"),
            ("Menu", "KEYCODE_MENU", "menu"),
            ("Notif", None, "notification shade"),
            ("Rotate", None, "rotate screen 90°"),
            ("Vol -", "KEYCODE_VOLUME_DOWN", "volume down"),
            ("Vol +", "KEYCODE_VOLUME_UP", "volume up"),
            ("Stop", None, None),
        ]
        for r, (txt, keycode, label) in enumerate(buttons):
            if txt == "Screenshot":
                cmd = lambda s=serial: self.screenshot([s])
            elif txt == "Stop":
                cmd = lambda s=serial: self._stop_mirror(s)
            elif txt == "Notif":
                cmd = lambda s=serial: self.send_notif([s])
            elif txt == "Rotate":
                cmd = lambda s=serial: self.send_rotate([s])
            else:
                cmd = lambda kc=keycode, lb=label, s=serial: self.send_keyevent(kc, lb, [s])
            ttk.Button(inner, text=txt, command=cmd, style="Strip.TButton").grid(
                row=r + 1, column=0, sticky="nsew", padx=2, pady=2)
        inner.columnconfigure(0, weight=1)
        # buttons share the strip's full height (the strip matches the mirror's)
        for r in range(1, len(buttons) + 1):
            inner.grid_rowconfigure(r, weight=1)
        panel.update_idletasks()
        self._position_panel(panel, serial)
        self.log(f"Control strip for {name} — docked beside its scrcpy window")

    def _close_control_panel(self, serial):
        panel = self.control_panels.pop(serial, None)
        self._hwnd_cache.pop(serial, None)
        self._panel_rects.pop(serial, None)
        self._panel_labels.pop(serial, None)
        self._panel_base_names.pop(serial, None)
        if panel is not None:
            try:
                panel.destroy()
            except tk.TclError:
                pass

    def _stop_mirror(self, serial):
        p = self.running.get(serial)
        if p is not None and p.poll() is None:
            self.log(f"Stopping scrcpy for {serial}")
            try:
                p.terminate()
            except Exception:
                pass

    def _scrcpy_hwnd(self, serial):
        """HWND of the device's scrcpy window, matched by owning process PID."""
        hwnd = self._hwnd_cache.get(serial)
        if hwnd and _is_window(hwnd):
            return hwnd
        p = self.running.get(serial)
        if p is None or p.poll() is not None:
            return None
        for w, pid in _enum_windows():
            if pid == p.pid:
                self._hwnd_cache[serial] = w
                return w
        return None

    def _narrow_mirror_for_strip(self, hwnd, left, top, right, bottom, strip_w):
        """No room beside the mirror (maximized/fullscreen): narrow the mirror
        window from the right by the strip width so mirror + strip fit side by
        side on the monitor. Mirrors are never narrowed below 480 px. Returns
        True when a resize was issued — the re-dock follows on the next poll.
        """
        try:
            new_w = (right - left) - strip_w - 4
            if new_w < 480:
                return False
            if _is_zoomed(hwnd):
                # MoveWindow is ignored on maximized windows — restore first,
                # then move once the restore has been processed.
                _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                self.root.after(150, lambda: self._move_mirror(
                    hwnd, left, top, new_w, bottom - top))
                return True
            return self._move_mirror(hwnd, left, top, new_w, bottom - top)
        except Exception:
            return False

    def _move_mirror(self, hwnd, x, y, w, h):
        try:
            if _is_window(hwnd):
                return bool(_user32.MoveWindow(hwnd, x, y, w, h, True))
        except Exception:
            pass
        return False

    def _position_panel(self, panel, serial):
        """Dock the control strip COMPLETELY BESIDE the device's scrcpy
        window, glued to it: flush against the mirror's edge (zero gap),
        exactly as tall as the mirror, on the mirror's own monitor. Bounds
        come from MonitorFromWindow (the mirror's actual monitor), NOT Tk's
        winfo_screenwidth() — which only reports the PRIMARY monitor and
        used to yank the strip back to it whenever the mirror sat on an
        extended display. If the mirror is maximized/fullscreen with no
        room beside it, the mirror is narrowed by STRIP_W so mirror + strip
        fit side by side. Fallback when the mirror isn't up yet: right of
        the main window. The strip is frameless (overrideredirect), so the
        Win32 outer rect == client rect; FRAME is a small safety margin."""
        try:
            reqh = panel.winfo_reqheight()
        except tk.TclError:
            return
        FRAME = 2             # frameless: outer == client, tiny safety margin
        w = STRIP_W
        hwnd = self._scrcpy_hwnd(serial)
        if hwnd and not _is_iconic(hwnd):
            left, top, right, bottom = _window_rect(hwnd)
            self._panel_rects[serial] = (left, top, right, bottom)
            ml, mt, mr, mb = _monitor_rect(hwnd)   # mirror's monitor bounds
            if right + FRAME + w <= mr:            # room on the right → flush
                x = right + FRAME
            elif left - FRAME - w >= ml:           # room on the left → flush
                x = left - FRAME - w
            elif self._narrow_mirror_for_strip(hwnd, left, top, right, bottom, w):
                return   # mirror resized to make room; re-dock on next poll
            else:           # mirror too narrow to shrink → hug its right edge
                x = right - FRAME - w - 2
            # same height as the mirror, clamped to the monitor; on mirrors
            # shorter than the buttons need, keep the natural button height
            y = max(mt, min(top, mb - 4))
            h = min(bottom, mb) - y
            if h < reqh:
                h = min(reqh, mb - y - 2)
            x = max(ml, min(x, mr - w - FRAME))
            panel.geometry(f"{w}x{h}+{x}+{y}")
            return
        # Fallback: right of the main window (virtual-desktop clamped)
        vx0, vy0, vx1, vy1 = _virtual_screen_rect()
        x = self.root.winfo_rootx() + max(self.root.winfo_width(), 200) + 8
        y = self.root.winfo_rooty()
        if x + w + FRAME > vx1 - 10:
            x = max(vx0 + 4, vx1 - w - FRAME - 10)
        panel.geometry(f"{w}x{reqh}+{x}+{y}")

    def _track_panels(self):
        """Every 200ms: keep each control strip docked beside its (possibly
        moved or resized) scrcpy window. Only repositions when the mirror
        window itself changes, so the user can still drag the strip freely.
        This poll REPLACED a ctypes WinEvent hook, which hard-crashed CPython
        under resize-event bursts (device rotation) — see the Win32 helpers
        note above."""
        if getattr(self, "_closing", False):
            return
        for serial, panel in list(self.control_panels.items()):
            if not panel.winfo_exists():
                self.control_panels.pop(serial, None)
                continue
            hwnd = self._scrcpy_hwnd(serial)
            if hwnd and not _is_iconic(hwnd):
                rect = _window_rect(hwnd)
                if self._panel_rects.get(serial) != rect:
                    self._position_panel(panel, serial)
        self.root.after(200, self._track_panels)

    # ---------- live screen-state (awake/asleep) ----------
    def _poll_screens(self):
        """Periodic: refresh the Screen column for all listed devices."""
        if getattr(self, "_closing", False):
            return
        self._poll_screens_once()
        self.root.after(10000, self._poll_screens)

    def _poll_screens_once(self):
        if getattr(self, "_closing", False):
            return
        serials = list(self.tree.get_children())
        if serials and self.adb:
            def work():
                for s in serials:
                    st = get_screen_state(self.adb, s)
                    self.root.after(0, lambda ser=s, v=st: self._set_screen(ser, v))
            threading.Thread(target=work, daemon=True).start()

    def _set_screen(self, serial, state):
        if serial in self.tree.get_children():
            vals = list(self.tree.item(serial, "values"))
            if len(vals) >= 6:
                vals[4] = state or "?"
                self.tree.item(serial, values=vals)

    # ---------- selection ----------
    def on_tree_click(self, event):
        """Toggle checkbox on left-click only (right-click goes to context menu)."""
        if event.num == 3:
            return
        item = self.tree.identify_row(event.y)
        if not item:
            return
        # Strip any icon prefix to get the real serial
        serial = self.tree.item(item, "values")[0].lstrip("☑☐ ").strip()
        if serial in self.check_vars:
            self.check_vars[serial].set(not self.check_vars[serial].get())
            self._update_row_icon(serial)

    def select_all(self):
        for s, var in self.check_vars.items():
            var.set(True)
            self._update_row_icon(s)

    def deselect_all(self):
        for s, var in self.check_vars.items():
            var.set(False)
            self._update_row_icon(s)

    def _selected_serials(self):
        return [s for s, v in self.check_vars.items() if v.get()]

    # ---------- scrcpy launch ----------
    def mirror_selected(self):
        if not self.scrcpy:
            messagebox.showerror("scrcpy not found", "scrcpy.exe not found. Place it in the same folder.")
            return
        serials = self._selected_serials()
        if not serials:
            messagebox.showinfo("No selection", "Check at least one device and click Mirror selected.")
            return

        # Stop any already-running instances for the selected serials first
        for s in serials:
            if s in self.running and self.running[s].poll() is None:
                self.log(f"Stopping existing scrcpy for {s}")
                try:
                    self.running[s].terminate()
                except Exception:
                    pass

        extra_args = self.args_var.get().strip()
        arg_list = extra_args.split() if extra_args else []
        self.btn_mirror.configure(state="disabled")

        # Launch devices one at a time with a stagger to avoid adb contention
        self._launch_queue(list(serials), arg_list, index=0)

    def _launch_queue(self, serials, arg_list, index):
        """Launch scrcpy for serials[index], then schedule the next after a delay."""
        if index >= len(serials):
            self.btn_mirror.configure(state="normal")
            return

        serial = serials[index]
        # Pre-check: is the device still connected?
        def do_launch():
            try:
                check = subprocess.check_output(
                    [self.adb, "devices"], timeout=5,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                ).decode("utf-8", errors="replace")
                if serial not in check:
                    self.log(f"Device {serial} no longer connected — skipping.")
                    self._set_status(serial, "offline")
                    self._launch_queue(serials, arg_list, index + 1)
                    return

                cmd = [self.scrcpy, "--serial", serial] + arg_list
                p = subprocess.Popen(
                    cmd,
                    cwd=SCRIPT_DIR,
                    creationflags=CREATE_NO_WINDOW,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                self.running[serial] = p
                self._set_status(serial, "running")
                self.log(f"Launched scrcpy for {serial}")
                # Dock a control panel beside the mirror window once it appears
                self.root.after(0, lambda s=serial: self._show_control_panel(s))

                # Tail the output thread (non-blocking)
                dev_serial = serial  # capture for closure
                def tail():
                    try:
                        for line in iter(p.stdout.readline, b""):
                            txt = line.decode("utf-8", errors="replace").rstrip()
                            if txt:
                                self.root.after(0, lambda t=txt, s=dev_serial: self.log(f"[{s}] {t}"))
                    except Exception:
                        pass
                    # When the process exits, update status
                    p.wait()
                    if dev_serial in self.running:
                        rc = p.returncode
                        self.root.after(0, lambda s=dev_serial, rc=rc: self._on_exit(s, rc))
                threading.Thread(target=tail, daemon=True).start()

            except Exception as e:
                self.log(f"FAILED to launch scrcpy for {serial}: {e}")
                self._set_status(serial, "failed")

            # Schedule next device after 1.5s stagger
            self.root.after(1500, lambda: self._launch_queue(serials, arg_list, index + 1))

        threading.Thread(target=do_launch, daemon=True).start()

    def _on_exit(self, serial, rc):
        self.running.pop(serial, None)
        self._hwnd_cache.pop(serial, None)
        self._panel_rects.pop(serial, None)
        # KEEP the control strip: its buttons work over adb without the
        # mirror, so a crashed/disconnected mirror must not take the buttons
        # away ("cannot rotate further"). Mark it and park it beside the
        # main window; re-mirroring the device re-docks and resets the label.
        panel = self.control_panels.get(serial)
        if panel is not None and panel.winfo_exists():
            try:
                lbl = self._panel_labels.get(serial)
                base = self._panel_base_names.get(serial)
                if lbl is not None and base:
                    lbl.configure(text=f"{base} — mirror stopped")
                panel.lift()
                self._position_panel(panel, serial)
            except tk.TclError:
                pass
        if rc == 0:
            self._set_status(serial, "stopped")
            self.log(f"scrcpy for {serial} exited (code 0) — control strip kept (buttons still work)")
        else:
            self._set_status(serial, f"error ({rc})")
            self.log(f"scrcpy for {serial} exited with error code {rc} — control strip kept")

    def _set_status(self, serial, status):
        if serial in self.tree.get_children():
            vals = list(self.tree.item(serial, "values"))
            vals[5] = status
            self.tree.item(serial, values=vals)

    def stop_all(self):
        for serial, p in list(self.running.items()):
            try:
                p.terminate()
                self.log(f"Stopped scrcpy for {serial}")
                self._set_status(serial, "stopped")
            except Exception as e:
                self.log(f"Error stopping {serial}: {e}")
            del self.running[serial]

    # ---------- window close ----------
    def on_close(self):
        self._closing = True
        if self.running:
            if messagebox.askyesno("Quit", "Stop running scrcpy windows and quit?"):
                self.stop_all()
                self.root.destroy()
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)

    # Style for accent button
    style = ttk.Style(root)
    try:
        style.configure("Accent.TButton", foreground="#060")
    except Exception:
        pass

    # Bind tree click for checkbox toggle
    app.tree.bind("<Button-1>", app.on_tree_click)
    app.tree.bind("<Button-3>", app.on_tree_button3)

    try:
        root.mainloop()
    except KeyboardInterrupt:
        # Ctrl+C / console close on a console-launched GUI — clean exit, no traceback
        pass
    finally:
        # Ensure any child scrcpy processes we spawned are terminated
        for p in list(app.running.values()):
            try:
                p.terminate()
            except Exception:
                pass
        # Destroy the window if it's still alive (Ctrl+C may have already torn
        # the Tk interpreter down, in which case destroy() raises TclError).
        try:
            root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()
