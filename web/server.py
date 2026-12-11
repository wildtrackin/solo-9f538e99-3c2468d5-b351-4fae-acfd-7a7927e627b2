#!/usr/bin/env python3
"""OW Search 联调台 — web backend.

Serves the static console (web/static) and a small JSON API that drives the
REAL RTL simulation (scripts/ow_runner.py) and Yosys synthesis
(scripts/ow_synth.py).  Pure Python standard library so the same container
image only needs iverilog + yosys + python3.

Endpoints:
  GET  /                      console page
  GET  /static/<file>         static assets
  GET  /api/health            toolchain availability/versions
  GET  /api/presets           deterministic demo scenarios
  POST /api/run               run one RTL simulation with a config
  GET  /api/synth[?refresh=1] synthesis result (cached)
  GET  /api/artifact/<rid>/<name>   download a run artifact (ow_sim.vcd)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import owgolden  # noqa: E402
from ow_runner import run_simulation, SimConfig, iverilog, vvp, _tool  # noqa: E402
from ow_synth import run_synthesis  # noqa: E402

WEB_DIR = Path(__file__).resolve().parent / "static"
RUN_DIR = Path(os.environ.get("OW_RUN_DIR", ROOT / "build" / "web_runs"))
SYNTH_DIR = ROOT / "build" / "synth"
RUN_DIR.mkdir(parents=True, exist_ok=True)

_SYNTH_LOCK = threading.Lock()
_SYNTH_CACHE: dict | None = None


def synth_payload(force: bool = False) -> dict:
    global _SYNTH_CACHE
    with _SYNTH_LOCK:
        if _SYNTH_CACHE is None or force:
            _SYNTH_CACHE = run_synthesis(SYNTH_DIR).to_dict()
        return _SYNTH_CACHE


def _tool_version(exe: str, args: list[str]) -> str:
    try:
        import subprocess
        p = subprocess.run([exe] + args, capture_output=True, text=True,
                          timeout=20)
        txt = (p.stdout + p.stderr).strip().splitlines()
        return txt[0] if txt else ""
    except Exception as e:  # noqa: BLE001
        return f"unavailable: {e}"


def health_payload() -> dict:
    tools = {}
    for key, fn, ver_args in (
        ("iverilog", iverilog, ["-V"]),
        ("vvp", vvp, ["-V"]),
        ("yosys", lambda: _tool("yosys", "YOSYS"), ["-V"]),
    ):
        try:
            exe = fn()
            tools[key] = {"path": exe, "version": _tool_version(exe, ver_args)}
        except FileNotFoundError:
            tools[key] = {"path": None, "version": "NOT FOUND"}
    return {"tools": tools, "root": str(ROOT)}


def presets_payload() -> dict:
    return {"presets": owgolden.preset_scenarios()}


_HEX16 = re.compile(r"^[0-9A-Fa-f]{16}$")


def run_payload(body: dict) -> dict:
    ids = body.get("ids", [])
    if not isinstance(ids, list) or len(ids) > 4:
        raise ValueError("ids must be a list of 0..4 ROM hex strings")
    clean_ids = []
    for i, x in enumerate(ids):
        if not isinstance(x, str) or not _HEX16.match(x.strip()):
            raise ValueError(f"probe {i}: ID must be exactly 16 hex chars")
        clean_ids.append(x.strip().upper())
    delay = int(body.get("fetch_delay", 0))
    if delay < 0 or delay > 10_000_000:
        raise ValueError("fetch_delay out of range")
    fault_in = body.get("fault")
    fault = None
    if fault_in and bool(fault_in.get("enabled", True)):
        dev = int(fault_in["dev"])
        rnd = int(fault_in["round"])
        bit = int(fault_in["bit"])
        if not (0 <= dev < max(1, len(clean_ids))):
            raise ValueError("fault target probe index out of range")
        if not (1 <= rnd <= 16):
            raise ValueError("fault round must be 1..16")
        if not (1 <= bit <= 64):
            raise ValueError("fault bit must be 1..64")
        fault = {"dev": dev, "round": rnd, "bit": bit}

    cfg = SimConfig.from_dict(
        {"ids": clean_ids, "fault": fault, "fetch_delay": delay})
    run_id = uuid.uuid4().hex[:12]
    wd = RUN_DIR / run_id
    want_vcd = bool(body.get("vcd", False))
    res = run_simulation(cfg, workdir=str(wd), vcd=want_vcd,
                         keep_workdir=True, wall_timeout=300)
    out = res.to_dict()
    out["run_id"] = run_id
    out["injected_fault"] = fault
    out["fetch_delay"] = delay
    if not want_vcd:
        shutil.rmtree(wd, ignore_errors=True)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "OWConsole/1.0"

    def log_message(self, fmt, *args):  # quieter logs
        sys.stderr.write("[web] %s - %s\n" % (self.address_string(),
                                               fmt % args))

    # -- helpers -----------------------------------------------------------
    def _json(self, obj: dict, status: int = 200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _file(self, path: Path, ctype: str, download_name: str | None = None):
        try:
            data = path.read_bytes()
        except OSError:
            self.send_error(404, "artifact not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition",
                             f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(data)

    def _static(self, rel: str):
        if rel in ("", "/"):
            rel = "index.html"
        rel = rel.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error(403)
            return
        if not target.is_file():
            self.send_error(404)
            return
        ctype = {".html": "text/html; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8",
                 ".svg": "image/svg+xml",
                 ".png": "image/png", ".ico": "image/x-icon"}.get(
            target.suffix, "application/octet-stream")
        self._file(target, ctype)

    # -- routing -----------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/health":
            return self._json(health_payload())
        if path == "/api/presets":
            return self._json(presets_payload())
        if path == "/api/synth":
            try:
                return self._json(synth_payload(force=qs.get("refresh", ["0"])[0]
                                                == "1"))
            except Exception as e:  # noqa: BLE001
                return self._json({"ok": False, "error": str(e)}, 500)
        m = re.match(r"^/api/artifact/([0-9a-f]{12})/([A-Za-z0-9_.\-]+)$",
                     path)
        if m:
            rid, name = m.group(1), m.group(2)
            if name not in ("ow_sim.vcd", "ow.vvp"):
                return self.send_error(403)
            f = RUN_DIR / rid / name
            ctype = ("application/octet-stream" if name.endswith(".vcd")
                     else "application/octet-stream")
            return self._file(f, ctype, download_name=name)
        if path == "/favicon.ico":
            return self._static("favicon.svg")
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/run":
            self.send_error(404)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 2_000_000:
                return self._json({"ok": False, "error": "bad body size"}, 400)
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            payload = run_payload(body)
            return self._json(payload)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            return self._json({"ok": False, "error": f"配置错误: {e}"}, 400)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            return self._json({"ok": False, "error": f"仿真失败: {e}"}, 500)


def main():
    host = os.environ.get("OW_HOST", "0.0.0.0")
    port = int(os.environ.get("OW_PORT", "8080"))
    # Warm the synthesis cache in the background so the first page view is fast.
    threading.Thread(target=lambda: synth_payload(False), daemon=True).start()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"OW 联调台 listening on http://{host}:{port}  "
          f"(root={ROOT}, runs={RUN_DIR})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
