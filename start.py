"""Start DREAMEROL GIT SYNC with one command: python start.py"""

import argparse
import json
import shutil
import sys
import urllib.request
import webbrowser

import desktop_icon


def already_running(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "api/health", timeout=3) as response:
            return json.load(response).get("app") == "DREAMEROL GIT SYNC"
    except (OSError, ValueError, AttributeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Start DREAMEROL GIT SYNC.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    parser.add_argument("--icon", action="store_true", help="Put an icon on the desktop (Windows).")
    args = parser.parse_args(argv)
    if args.icon:
        return desktop_icon.create()
    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required.", file=sys.stderr)
        return 1
    if not shutil.which("git"):
        print("Git was not found. Install Git and try again.", file=sys.stderr)
        return 1

    from git_sync.center import Center
    from git_sync.server import HOST, PORT, Server
    from git_sync.store import Store

    url = f"http://{HOST}:{PORT}/"
    if already_running(url):
        print(f"DREAMEROL GIT SYNC is already running: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    center = Center(Store())
    try:
        server = Server(center, PORT)
    except OSError:
        print(f"Port {PORT} is used by another program. Close it and try again.", file=sys.stderr)
        return 1
    print(f"DREAMEROL GIT SYNC is running: {url}")
    print("Keep this window open. Press Ctrl+C to stop.", flush=True)
    center.refresh()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    if center.job:
        print("Finishing the running check or sync...", flush=True)
    center.wait()
    print("DREAMEROL GIT SYNC has stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
