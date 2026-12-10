"""
OSRS fleet dashboard: one page showing every slot's screen and status.

Runs on the fleet VM as the osrs-dashboard service (root, so it can restart
slots). Open http://localhost:8000 on Windows.

Only the Python standard library plus mss + Pillow (already in the bot venv).
"""

from __future__ import annotations

import io
import json
import os
import re
import select
import socket
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONF_PATH = Path("/etc/osrs/fleet.conf")
HERE = Path(__file__).resolve().parent
COMPONENTS = ["xvfb", "wm", "vnc", "client", "app"]


def read_conf() -> dict:
    conf = {"SLOTS": "8", "DASHBOARD_PORT": "8000"}
    if CONF_PATH.exists():
        for line in CONF_PATH.read_text().splitlines():
            m = re.match(r'\s*([A-Z_]+)=(.*)', line)
            if m:
                conf[m.group(1)] = m.group(2).strip().strip('"')
    return conf


CONF = read_conf()
SLOTS = int(CONF.get("SLOTS", 8))
PORT = int(CONF.get("DASHBOARD_PORT", 8000))

WS_PORT = 5980  # websockify (osrs-websockify.service)

STATIC_TYPES = {".js": "application/javascript", ".html": "text/html; charset=utf-8",
                ".css": "text/css", ".txt": "text/plain"}


# ---------------------------------------------------------------- status

def _run(cmd: list[str], env: dict | None = None, timeout: float = 4) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              env=env).stdout.strip()
    except Exception:
        return ""


def unit_states(n: int) -> dict:
    units = [f"osrs-{c}@{n}.service" for c in COMPONENTS]
    out = _run(["systemctl", "is-active", *units]).splitlines()
    out += ["unknown"] * (len(units) - len(out))
    return dict(zip(COMPONENTS, out))


def window_title(n: int) -> str:
    env = dict(os.environ, DISPLAY=f":{n}")
    return _run(["xdotool", "search", "--name", "^RuneLite", "getwindowname"], env=env).split("\n")[0]


def bot_status(n: int) -> dict:
    """Ask the slot's web UI which bot (if any) is running."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{8010 + n}/api/bots/status", timeout=2) as r:
            data = json.load(r)
        for bot_id, st in data.items():
            if st.get("status") in ("running", "paused"):
                return {"bot": bot_id, "status": st.get("status"),
                        "runtime": st.get("runtime_formatted", "")}
        return {"bot": None, "status": "idle", "runtime": ""}
    except Exception:
        return {"bot": None, "status": "offline", "runtime": ""}


def window_geometry(n: int) -> dict | None:
    """Position and size of the slot's RuneLite window on its screen."""
    env = dict(os.environ, DISPLAY=f":{n}")
    out = _run(["xdotool", "search", "--name", "^RuneLite", "getwindowgeometry", "--shell"], env=env)
    vals = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        return {k.lower(): int(vals[k]) for k in ("X", "Y", "WIDTH", "HEIGHT")}
    except (KeyError, ValueError):
        return None


def bot_list() -> list[dict]:
    """Bots the slots can run (asked from the first slot app that answers)."""
    for n in range(1, SLOTS + 1):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{8010 + n}/api/bots", timeout=3) as r:
                data = json.load(r)
            return [{"id": k, "name": v.get("name", k)} for k, v in data.items()]
        except Exception:
            continue
    return []


def slot_info(n: int) -> dict:
    title = window_title(n)
    account = ""
    if title.startswith("RuneLite - "):
        account = title[len("RuneLite - "):]
    return {
        "slot": n,
        "units": unit_states(n),
        "window": title,
        "account": account,
        "bot": bot_status(n),
        "ui_port": 8010 + n,
        "vnc_port": 5900 + n,
        "proxy": os.path.exists(f"/etc/osrs/proxy/slot{n}.on"),
    }


# ---------------------------------------------------------------- screenshots

_shot_cache: dict[tuple[int, int], tuple[float, bytes]] = {}
_shot_lock = threading.Lock()


def screenshot(n: int, width: int = 640) -> bytes | None:
    with _shot_lock:
        hit = _shot_cache.get((n, width))
        if hit and time.time() - hit[0] < 1.5:
            return hit[1]
    try:
        import mss
        from PIL import Image
        with mss.mss(display=f":{n}") as sct:
            raw = sct.grab(sct.monitors[0])
            img = Image.frombytes("RGB", raw.size, raw.rgb)
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        data = buf.getvalue()
    except Exception:
        return None
    with _shot_lock:
        _shot_cache[(n, width)] = (time.time(), data)
    return data


# ---------------------------------------------------------------- actions

ACTIONS = {
    "restart-client": lambda n: ["systemctl", "restart", f"osrs-client@{n}.service"],
    "restart-app": lambda n: ["systemctl", "restart", f"osrs-app@{n}.service"],
    "restart-slot": lambda n: ["systemctl", "restart", f"osrs-slot@{n}.target"],
    "stop-slot": lambda n: ["systemctl", "stop", f"osrs-slot@{n}.target"],
    "start-slot": lambda n: ["systemctl", "start", f"osrs-slot@{n}.target"],
    # Give slot N the Jagex login RuneLite last saved on Windows (credentials.properties).
    "creds": lambda n: ["/opt/osrs/bin/fleetctl", "creds", str(n)],
    # Copy slot 1's RuneLite plugins/settings to slot N (logins are not copied).
    "copy-settings": lambda n: ["/opt/osrs/bin/fleetctl", "copy-settings", "1", str(n)],
    # Remove slot N's login + the game's machine id (random.dat, cache) - for a fresh account.
    "forget": lambda n: ["/opt/osrs/bin/fleetctl", "forget", str(n)],
    # Firefox on slot N's screen, through slot N's proxy (only if it has one) - make accounts there.
    "browser": lambda n: ["/opt/osrs/bin/fleetctl", "browser", str(n), "https://www.runescape.com/"],
    "browser-close": lambda n: ["/opt/osrs/bin/fleetctl", "browser-close", str(n)],
    "jagex-close": lambda n: ["/opt/osrs/bin/fleetctl", "jagex-close", str(n)],
    "jagex-register": lambda n: ["/opt/osrs/bin/fleetctl", "jagex-register", str(n)],
}


def _app_http(method: str, n: int, path: str, body: dict | None = None, timeout: float = 10):
    """Call slot N's bot app (its web UI API on 8010+N)."""
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{8010 + n}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def start_update(*args: str) -> dict:
    """Run `fleetctl update` (or another fleetctl command) outside this service - it
    restarts the dashboard at the end. Its log: /api/update-log/<unit>."""
    unit = f"osrs-update-{int(time.time())}"
    res = subprocess.run(["systemd-run", "--no-block", f"--unit={unit}",
                          "/opt/osrs/bin/fleetctl", *(args or ("update",))],
                         capture_output=True, text=True)
    return {"ok": res.returncode == 0, "unit": unit, "error": res.stderr.strip()}


def journal(unit: str, lines: int = 100) -> str:
    return _run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"],
                timeout=10)


def proxy_cmd(*args: str, timeout: int = 180) -> dict:
    """Run osrs-proxy (see fleet/linux/osrs-proxy); it prints one JSON line."""
    try:
        res = subprocess.run(["/opt/osrs/bin/osrs-proxy", *args], capture_output=True,
                             text=True, timeout=timeout)
        return json.loads(res.stdout.strip().splitlines()[-1])
    except Exception as e:
        return {"ok": False, "error": str(e)}


def stop_bot(n: int) -> bool:
    st = bot_status(n)
    if not st["bot"]:
        return False
    req = urllib.request.Request(f"http://127.0.0.1:{8010 + n}/api/bot/{st['bot']}/stop",
                                 method="POST", data=b"{}",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _proxy_ws(self, n: int):
        """Pass a browser WebSocket for slot N's screen through to websockify, so the
        screen view works from this page's own address (port 8000)."""
        try:
            up = socket.create_connection(("127.0.0.1", WS_PORT), timeout=5)
        except OSError:
            return self._send(502, b"screen bridge not running", "text/plain")
        head = f"GET /?token=slot{n} HTTP/1.1\r\n"
        for k, v in self.headers.items():
            head += f"{k}: {v}\r\n"
        up.sendall((head + "\r\n").encode())
        down = self.connection
        up.settimeout(None)
        down.settimeout(None)
        socks = [down, up]
        try:
            while True:
                readable, _, _ = select.select(socks, [], [], 60)
                if not readable:
                    continue
                for src in readable:
                    data = src.recv(65536)
                    if not data:
                        return
                    (up if src is down else down).sendall(data)
        except OSError:
            pass
        finally:
            up.close()
            self.close_connection = True

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if (m := re.fullmatch(r"/ws/slot(\d+)", path)) and "websocket" in self.headers.get("Upgrade", "").lower():
            return self._proxy_ws(int(m.group(1)))
        if path in ("/", "/index.html"):
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path in ("/launcher", "/view"):
            # one page: launch controls on top, the launched accounts' screens below
            self._send(200, (HERE / "launcher.html").read_bytes(), "text/html; charset=utf-8")
        elif path.startswith("/novnc/"):
            f = (HERE / path[1:]).resolve()
            if HERE / "novnc" in f.parents and f.is_file():
                self._send(200, f.read_bytes(), STATIC_TYPES.get(f.suffix, "application/octet-stream"))
            else:
                self._send(404, b"not found", "text/plain")
        elif path == "/api/launch":
            self._json(LAUNCHER.status())
        elif path == "/api/stats":
            # RAM / CPU of the VM and of every slot (averages over ?min=N minutes, default 10)
            mm = re.search(r"(?:^|&)min=([0-9.]+)", query)
            self._json(STATS.snapshot(float(mm.group(1)) if mm else 10))
        elif m := re.fullmatch(r"/api/stats/slot/(\d+)", path):
            # every process of slot N with its memory (PSS = its fair share of shared memory)
            import pwd
            from stats import slot_processes
            try:
                uid = pwd.getpwnam(f"bot{int(m.group(1))}").pw_uid
            except KeyError:
                return self._json({"error": "no such slot"}, 404)
            self._json({"processes": slot_processes(uid)})
        elif path == "/api/bots":
            self._json({"bots": bot_list()})
        elif m := re.fullmatch(r"/api/slot/(\d+)/botcfg/([a-z0-9_]+)", path):
            # slot N's saved settings of a bot (the launcher's bot settings dialog)
            n = int(m.group(1))
            if not 1 <= n <= SLOTS:
                return self._json({"error": "bad slot"}, 400)
            try:
                self._json(_app_http("GET", n, f"/api/bot/{m.group(2)}/config"))
            except Exception as e:
                self._json({"error": str(e)}, 502)
        elif m := re.fullmatch(r"/api/slot/(\d+)/session/([a-z_]+)", path):
            # slot N's game session API (state, words on the screen...)
            n = int(m.group(1))
            if not 1 <= n <= SLOTS:
                return self._json({"error": "bad slot"}, 400)
            try:
                self._json(_app_http("GET", n, f"/api/session/{m.group(2)}" + (f"?{query}" if query else ""), timeout=30))
            except Exception as e:
                self._json({"error": str(e)}, 502)
        elif m := re.fullmatch(r"/api/slot/(\d+)/world", path):
            # Which login world slot N's RuneLite is set to (Default World plugin).
            import glob
            n = int(m.group(1))
            out = {}
            for f in glob.glob(f"/home/bot{n}/.runelite/profiles2/*.properties") + \
                    glob.glob(f"/home/bot{n}/.runelite/settings.properties"):
                out[f] = [l for l in Path(f).read_text(errors="replace").splitlines()
                          if l.startswith(("defaultworld.", "runelite.defaultworldplugin"))]
            self._json({"files": out, "f2p_worlds": __import__("launcher").f2p_worlds()})
        elif m := re.fullmatch(r"/api/slot/(\d+)/rlsettings", path):
            # read-only: RuneLite settings lines of slot N that contain ?q=... (e.g. gpu, fps)
            import glob, urllib.parse
            n = int(m.group(1))
            q = urllib.parse.parse_qs(query).get("q", [""])[0].lower()
            out = {}
            for f in glob.glob(f"/home/bot{n}/.runelite/profiles2/*.properties") + \
                    glob.glob(f"/home/bot{n}/.runelite/settings.properties"):
                lines = [l for l in Path(f).read_text(errors="replace").splitlines()
                         if q and q in l.lower() and "password" not in l.lower() and "token" not in l.lower()]
                out[f] = lines[:200]
            self._json(out)
        elif m := re.fullmatch(r"/api/slot/(\d+)/proxy", path):
            n = int(m.group(1))
            if not 1 <= n <= SLOTS:
                return self._json({"error": "bad slot"}, 400)
            self._json(proxy_cmd("show", str(n), timeout=20))
        elif path == "/api/geometry":
            self._json({str(n): window_geometry(n) for n in range(1, SLOTS + 1)})
        elif path == "/api/slots":
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=SLOTS) as ex:
                slots = list(ex.map(slot_info, range(1, SLOTS + 1)))
            self._json({"slots": slots})
        elif m := re.fullmatch(r"/api/slot/(\d+)/log/(xvfb|wm|vnc|client|app)", path):
            # Last lines of one slot part's log (what `fleetctl logs N part` shows).
            n, comp = int(m.group(1)), m.group(2)
            lm = re.search(r"(?:^|&)n=(\d+)", query)
            lines = min(20000, int(lm.group(1))) if lm else 100
            if not 1 <= n <= SLOTS:
                return self._json({"error": "bad slot"}, 400)
            self._send(200, journal(f"osrs-{comp}@{n}.service", lines).encode(), "text/plain; charset=utf-8")
        elif m := re.fullmatch(r"/api/journal/(osrs-[a-z@0-9.-]+)", path):
            # Log + status of any fleet service, e.g. /api/journal/osrs-websockify
            unit = m.group(1)
            status = _run(["systemctl", "status", "--no-pager", "-n", "0", unit], timeout=5)
            self._send(200, (status + "\n\n" + journal(unit, 60)).encode(), "text/plain; charset=utf-8")
        elif m := re.fullmatch(r"/api/update-log/(osrs-update-\d+)", path):
            self._send(200, journal(m.group(1), 200).encode(), "text/plain; charset=utf-8")
        elif m := re.fullmatch(r"/shot/(\d+)\.png", path):
            # full-size, lossless (exact pixel colours, for checking what a bot sees)
            n = int(m.group(1))
            try:
                import mss
                from PIL import Image
                with mss.mss(display=f":{n}") as sct:
                    raw = sct.grab(sct.monitors[0])
                    img = Image.frombytes("RGB", raw.size, raw.rgb)
                buf = io.BytesIO()
                img.save(buf, "PNG")
                self._send(200, buf.getvalue(), "image/png")
            except Exception as e:
                self._send(404, str(e).encode(), "text/plain")
        elif m := re.fullmatch(r"/shot/(\d+)\.jpg", path):
            n = int(m.group(1))
            wm = re.search(r"(?:^|&)w=(\d+)", query)
            width = min(1920, max(160, int(wm.group(1)))) if wm else 640
            data = screenshot(n, width) if 1 <= n <= SLOTS else None
            if data:
                self._send(200, data, "image/jpeg")
            else:
                self._send(404, b"", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}") if n else {}
        except json.JSONDecodeError:
            return {}

    def do_POST(self):
        if m := re.fullmatch(r"/api/slot/(\d+)/session/([a-z_]+)(?:\?(.*))?", self.path):
            # slot N's session actions: login, click, key (a hand for setting an account up)
            n = int(m.group(1))
            if not 1 <= n <= SLOTS:
                return self._json({"error": "bad slot"}, 400)
            try:
                return self._json(_app_http("POST", n, f"/api/session/{m.group(2)}" + (f"?{m.group(3)}" if m.group(3) else ""),
                                            body={}, timeout=120))
            except Exception as e:
                return self._json({"error": str(e)}, 502)
        if self.path.startswith("/api/launch"):
            body = self._body()
            try:
                if self.path == "/api/launch":
                    return self._json(LAUNCHER.launch(
                        [int(x) for x in body.get("slots", [])], str(body.get("bot", "")),
                        float(body.get("minutes", 0)), bool(body.get("spread", True))))
                if self.path == "/api/launch/stop":
                    return self._json(LAUNCHER.stop([int(x) for x in body.get("slots", [])] or None))
                if self.path == "/api/launch/clear":
                    return self._json(LAUNCHER.clear_finished())
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"error": "bad path"}, 404)
        if self.path == "/api/update":
            # Copy the new code from the Windows folder into the VM and restart the bot apps.
            return self._json(start_update())
        if self.path == "/api/fleet/slots":
            # {"n": 12}: run 12 slots (new ones get slot 1's RuneLite + bot settings)
            n = int(self._body().get("n", 0))
            if not 1 <= n <= 30:
                return self._json({"ok": False, "error": "n must be 1..30"}, 400)
            return self._json(start_update("slots", str(n)))
        if self.path == "/api/fleet/proxy-import":
            # {"slots": "1-5", "forget": true}: proxy list from the Windows fleet folder -> those slots.
            # Runs in the background; its log: /api/update-log/<unit>.
            b = self._body()
            spec = str(b.get("slots", ""))
            if not re.fullmatch(r"[0-9,\-]*", spec):
                return self._json({"ok": False, "error": "slots like 1-5 or 1,2,3"}, 400)
            args = (["proxy", "import"] + ([spec] if spec else []) + (["--forget"] if b.get("forget") else [])
                    + (["--socks5"] if str(b.get("prefer", "")).lower() == "socks5" else []))
            return self._json(start_update(*args))
        if m := re.fullmatch(r"/api/slot/(\d+)/botcfg/([a-z0-9_]+)", self.path):
            # {"drop_items": true, ...}: change some of slot N's saved settings of a bot
            n = int(m.group(1))
            if not 1 <= n <= SLOTS:
                return self._json({"ok": False, "error": "bad slot"}, 400)
            try:
                r = _app_http("POST", n, f"/api/bot/{m.group(2)}/config", self._body())
                return self._json({"ok": bool(r and r.get("success")), "result": r})
            except Exception as e:
                return self._json({"ok": False, "error": str(e)}, 502)
        if m := re.fullmatch(r"/api/slot/(\d+)/fit-window", self.path):
            from launcher import fit_window
            return self._json({"ok": True, "moved": fit_window(int(m.group(1)))})
        if m := re.fullmatch(r"/api/slot/(\d+)/rlset", self.path):
            # {"settings": {"npcindicators.npcToHighlight": "Cow"}}: write RuneLite settings
            # of slot N (stops its RuneLite, writes, starts it again - it logs out).
            from launcher import set_rl_settings
            n = int(m.group(1))
            want = self._body().get("settings") or {}
            if not 1 <= n <= SLOTS or not want or not all(
                    re.fullmatch(r"[A-Za-z0-9_.]+", str(k)) and "\n" not in str(v) for k, v in want.items()):
                return self._json({"ok": False, "error": "settings: {key: value}"}, 400)
            subprocess.run(["systemctl", "stop", f"osrs-client@{n}.service"], capture_output=True, timeout=60)
            try:
                changed = set_rl_settings(n, {str(k): str(v) for k, v in want.items()}, all_profiles=False)
            finally:
                subprocess.run(["systemctl", "start", "--no-block", f"osrs-client@{n}.service"], capture_output=True)
            return self._json({"ok": changed > 0, "files": changed})
        if self.path == "/api/fleet/restart-vm":
            # restart the whole VM (all slots go down for ~30 s; RuneLite logs out)
            res = subprocess.run(["/opt/osrs/bin/fleetctl", "restart-vm"], capture_output=True, text=True, timeout=60)
            return self._json({"ok": res.returncode == 0, "out": res.stdout, "error": res.stderr.strip()})
        if self.path == "/api/fleet/wslconfig":
            # {"memory_gb": 24, "processors": 14}: Windows' .wslconfig (used after a VM restart)
            b = self._body()
            mem, cpu = int(b.get("memory_gb", 0)), int(b.get("processors", 0))
            if not (8 <= mem <= 128 and 2 <= cpu <= 64):
                return self._json({"ok": False, "error": "memory_gb 8..128, processors 2..64"}, 400)
            res = subprocess.run(["/opt/osrs/bin/fleetctl", "wslconfig", str(mem), str(cpu)],
                                 capture_output=True, text=True, timeout=30)
            return self._json({"ok": res.returncode == 0, "out": res.stdout, "error": res.stderr.strip()})
        m = re.fullmatch(r"/api/slot/(\d+)/([a-z-]+)", self.path)
        if not m:
            return self._json({"ok": False, "error": "bad path"}, 404)
        n, action = int(m.group(1)), m.group(2)
        if not 1 <= n <= SLOTS:
            return self._json({"ok": False, "error": "bad slot"}, 400)
        if action == "proxy":
            # {"url": "socks5://login:pass@host:port"} = own proxy for this slot, {"off": true} = home IP.
            # RuneLite restarts so the game connects through the new route.
            b = self._body()
            if b.get("off"):
                r = proxy_cmd("off", str(n))
            elif b.get("url"):
                r = proxy_cmd("set", str(n), str(b["url"]))
            else:
                return self._json({"ok": False, "error": "give url or off"}, 400)
            if r.get("ok"):
                subprocess.run(["systemctl", "restart", f"osrs-client@{n}.service"], capture_output=True)
            return self._json(r)
        if action == "proxy-test":
            return self._json(proxy_cmd("test", str(n), timeout=60))
        if action == "stop-bot":
            LAUNCHER.stop([n])  # so the launcher doesn't restart it
            return self._json({"ok": stop_bot(n)})
        if action == "jagex-login":
            # Jagex Launcher (Linux) on slot N's screen through its proxy; after Play the slot
            # gets that login. Runs in the background; its log: /api/journal/<unit>.
            LAUNCHER.stop([n])  # no bot/launch run fighting over the slot meanwhile
            unit = f"osrs-jagexw-{n}-{int(time.time())}"
            res = subprocess.run(["systemd-run", "--no-block", f"--unit={unit}",
                                  "/opt/osrs/bin/fleetctl", "jagex-login", str(n)],
                                 capture_output=True, text=True)
            return self._json({"ok": res.returncode == 0, "unit": unit, "error": res.stderr.strip()})
        if action == "type":
            # {"text": "..."} types it on slot N's screen (where the cursor is); {"key": "Return"}
            # presses one key. For the Jagex login: noVNC doesn't pass Shift (@, capitals).
            b = self._body()
            if b.get("key"):
                if not re.fullmatch(r"[A-Za-z0-9_+]{1,30}", str(b["key"])):
                    return self._json({"ok": False, "error": "bad key"}, 400)
                cmd, inp = ["/opt/osrs/bin/fleetctl", "type", str(n), str(b["key"])], None
            else:
                text = str(b.get("text") or "")
                if not text or len(text) > 200 or "\n" in text:
                    return self._json({"ok": False, "error": "text: 1-200 characters, one line"}, 400)
                cmd, inp = ["/opt/osrs/bin/fleetctl", "type", str(n)], text
            res = subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=60)
            return self._json({"ok": res.returncode == 0, "error": res.stderr.strip()})
        if action not in ACTIONS:
            return self._json({"ok": False, "error": "unknown action"}, 400)
        res = subprocess.run(ACTIONS[action](n), capture_output=True, text=True)
        self._json({"ok": res.returncode == 0, "error": res.stderr.strip()})


from launcher import Launcher  # noqa: E402  (same folder)

LAUNCHER = Launcher(window_title, SLOTS)

from stats import Stats  # noqa: E402

STATS = Stats(SLOTS)


def main():
    # Listen on localhost only; WSL forwards it to Windows' localhost.
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Fleet dashboard on http://localhost:{PORT} ({SLOTS} slots)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
