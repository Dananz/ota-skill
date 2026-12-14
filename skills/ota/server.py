#!/usr/bin/env python3
"""Static server for the OTA install pages. Loopback only, Tailscale adds HTTPS."""
import json
import subprocess
import sys
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


def listener_folder(port):
    """Where the process listening on a port was started."""
    def lsof(*args):
        return subprocess.run(["/usr/sbin/lsof", "-nP", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              universal_newlines=True).stdout.split("\n")
    pids = [line for line in lsof(f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t") if line]
    if not pids:
        return None
    return next((line[1:] for line in lsof("-a", "-p", pids[0], "-d", "cwd", "-Fn") if line.startswith("n")), None)


def metro_is_live(port, folder):
    """Metro answers on this port, and it belongs to this checkout."""
    where = listener_folder(port)
    if not where or Path(where).resolve() != Path(folder).resolve():
        return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/status", timeout=2) as reply:
            return b"packager-status" in reply.read(200)
    except (OSError, ValueError):
        return False


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".plist": "text/xml",
        ".ipa": "application/octet-stream",
        ".woff2": "font/woff2",
    }

    def _allowed(self):
        parts = [p for p in unquote(urlsplit(self.path).path).split("/") if p]
        if any(p.startswith(".") for p in parts):
            self.send_error(404)
            return False
        return True

    def do_HEAD(self):
        if self._allowed():
            super().do_HEAD()

    def do_GET(self):
        if not self._allowed():
            return
        path = unquote(urlsplit(self.path).path)
        if not path.lower().rstrip("/").endswith("/build.json"):  # the disk ignores case
            super().do_GET()
            return
        try:
            info = json.loads(Path(self.translate_path(self.path)).read_text())
        except (OSError, ValueError):
            self.send_error(404)
            return
        if info.get("expo"):
            expo = info["expo"]
            info["expo"] = {"launch": expo["launch"], "live": metro_is_live(expo["port"], expo["folder"])}
        info.pop("fingerprint", None)
        body = json.dumps(info).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def list_directory(self, path):
        self.send_error(404)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def make_server(directory, port):
    return ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(directory)))


if __name__ == "__main__":
    make_server(sys.argv[1], int(sys.argv[2])).serve_forever()
