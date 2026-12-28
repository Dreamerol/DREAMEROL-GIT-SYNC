"""The local web server of the dashboard. It answers only this computer."""

import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from git_sync import github
from git_sync.center import Busy
from git_sync.store import is_path

APP_NAME = "DREAMEROL GIT SYNC"
HOST = "127.0.0.1"
PORT = 8002
LARGEST_BODY = 100_000
FILES = {
    "/": ("welcome.html", "text/html; charset=utf-8"),
    "/welcome.css": ("welcome.css", "text/css; charset=utf-8"),
    "/welcome.jpg": ("welcome.jpg", "image/jpeg"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/dashboard": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/theme_guard.js": ("theme_guard.js", "text/javascript; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/hero.jpg": ("hero.jpg", "image/jpeg"),
}
DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def page_version():
    """Change with every new version of the page, so that an open page can load itself again."""
    return max((DASHBOARD / name).stat().st_mtime_ns for name, _ in FILES.values()) // 1000


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "DreamerolGitSync"
    sys_version = ""
    timeout = 30

    def log_message(self, *_):
        pass

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        if status >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _own_address(self):
        """Refuse other web sites, also when their name points to this computer."""
        port = self.server.server_address[1]
        own = {f"{HOST}:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in own and (
            origin is None or origin in {f"http://{name}" for name in own}
        )

    def do_GET(self):
        if not self._own_address():
            return self._send(HTTPStatus.FORBIDDEN, {"error": "Forbidden."})
        path = self.path.split("?", 1)[0]
        if path in FILES:
            name, content_type = FILES[path]
            return self._send(HTTPStatus.OK, (DASHBOARD / name).read_bytes(), content_type)
        if path == "/api/health":
            return self._send(HTTPStatus.OK, {"app": APP_NAME})
        if path == "/api/state":
            state = {**self.server.center.state(), "version": page_version()}
            return self._send(HTTPStatus.OK, state)
        if path == "/avatar":
            # Only for accounts of this app, so that no page can ask for any other name.
            store = self.server.center.store
            wanted = parse_qs(urlsplit(self.path).query).get("of", [""])[0].lower()
            names = [n for n in store.accounts + store.remembered if n.lower() == wanted]
            try:
                if not names:
                    raise github.GitHubError("This account is not known.")
                content_type, data = github.picture(names[0].split("/")[0])
                return self._send(HTTPStatus.OK, data, content_type)
            except github.GitHubError:
                pass
        return self._send(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    do_HEAD = do_GET

    def do_POST(self):
        # Another site cannot add this header without our permission.
        if not self._own_address() or self.headers.get("X-Dreamerol") != "1":
            return self._send(HTTPStatus.FORBIDDEN, {"error": "Forbidden."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= LARGEST_BODY:
                raise ValueError
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self._send(HTTPStatus.BAD_REQUEST, {"error": "The request is not valid."})
        try:
            self._act(self.path, data)
        except Busy:
            message = "Wait until the running check or sync finishes."
            return self._send(HTTPStatus.CONFLICT, {"error": message})
        except LookupError:
            return self._send(HTTPStatus.NOT_FOUND, {"error": "Not found."})
        except ValueError as error:
            return self._send(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except OSError:
            message = "The settings could not be saved in the data folder."
            return self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": message})
        return self._send(HTTPStatus.OK, self.server.center.state())

    def _act(self, path, data):
        center = self.server.center
        if path == "/api/refresh":
            center.refresh()
        elif path == "/api/sync":
            ids = data.get("ids")
            if data.get("confirm") is not True:
                raise ValueError("The sync was not confirmed.")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise ValueError("Choose at least one fork.")
            center.sync(ids)
        elif path == "/api/sign-out":
            center.change_sources(lambda store: store.keep_only(""))
        elif path == "/api/forget":
            center.store.forget(str(data.get("name", "")))
        elif path == "/api/source":
            text = str(data.get("text", ""))
            if is_path(text):
                center.change_sources(lambda store: store.keep_only(store.add_folder(text)))
            else:
                self._add_account(github.parse(text))
        else:
            raise LookupError(path)

    def _add_account(self, name):
        # Ask first, so that a misspelled name is not saved. When GitHub cannot answer now,
        # the name is kept and the app asks again later.
        center, answer = self.server.center, None
        try:
            answer = github.find_forks(name, center.store.parents)
        except github.NotFound as error:
            raise ValueError(f"{name}: {error}") from None
        except github.GitHubError:
            pass
        if answer and answer[0]:  # Write the name as GitHub writes it.
            real = answer[0][0]["name"]
            name = real if "/" in name else real.split("/")[0]
        center.change_sources(lambda store: store.keep_only(store.add_account(name, answer)))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let two programs share the port.
    allow_reuse_address = sys.platform != "win32"

    allow_reuse_port = False

    def __init__(self, center, port):
        self.center = center
        super().__init__((HOST, port), Handler)
