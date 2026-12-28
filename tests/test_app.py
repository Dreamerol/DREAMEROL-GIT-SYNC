"""The local server, the saved state, the command line and the start script."""

import http.client
import json
import socket
import threading

import pytest

import main
import start
from git_sync import center as center_module
from git_sync import server as server_module
from git_sync import store as store_module
from git_sync.center import Center
from git_sync.server import Server
from git_sync.store import Store

POST = {"X-Dreamerol": "1", "Content-Type": "application/json"}


class App:
    def __init__(self, folder):
        self.center = Center(Store(folder))
        self.server = Server(self.center, port=0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def ask(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = None if body is None else json.dumps(body)
            connection.request(method, path, data, headers or {})
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def post(self, path, /, **body):
        status, data, _ = self.ask("POST", path, body, POST)
        self.center.wait()
        return status, json.loads(data)

    def state(self):
        return json.loads(self.ask("GET", "/api/state")[1])


@pytest.fixture
def app(tmp_path):
    app = App(tmp_path / "data")
    yield app
    app.center.wait()
    app.server.shutdown()
    app.server.server_close()


def test_whole_way_from_the_folder_to_the_history(app, make_fork, forks_folder):
    fork = make_fork("behind")
    fork.commit_to_original("second")
    make_fork("current")
    assert app.post("/api/source", text=str(forks_folder))[0] == 200
    state = app.state()
    assert state["job"] is None and state["notice"]["tone"] == "success"
    ids = {repo["name"]: repo["id"] for repo in state["repos"]}
    assert {r["name"]: r["status"] for r in state["repos"]} == {
        "me/behind": "ready", "me/current": "up-to-date"
    }
    assert app.post("/api/sync", ids=list(ids.values()), confirm=True)[0] == 200
    state = app.state()
    assert fork.tip(fork.origin) == fork.tip(fork.upstream)
    assert [(h["name"], h["result"]) for h in state["history"]] == [("me/behind", "synced")]
    assert state["notice"] == {"tone": "success", "text": "Sync finished: 1 synced."}
    assert Store(app.center.store.file.parent).last_sync[ids["me/behind"]]


def test_history_shows_all_forks_of_the_last_sync_only(app, make_fork, forks_folder, monkeypatch):
    monkeypatch.setattr(store_module, "HISTORY_LENGTH", 1)  # A long sync is never cut.
    first, second = make_fork("first"), make_fork("second")

    def sync(message, *forks):
        for fork in forks:
            fork.commit_to_original(message)
        app.post("/api/source", text=str(forks_folder))
        ready = [r["id"] for r in app.state()["repos"] if r["status"] == "ready"]
        app.post("/api/sync", ids=ready, confirm=True)
        return app.state()["history"]

    together = sync("one", first, second)
    assert [h["name"] for h in together] == ["me/first", "me/second"]
    assert together[0]["time"] == together[1]["time"]
    assert [h["name"] for h in sync("two", second)] == ["me/second"]


def test_sync_needs_a_confirmation_and_a_ready_fork(app, make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    app.post("/api/source", text=str(forks_folder))
    before = fork.tip(fork.origin)
    chosen = app.state()["repos"][0]["id"]
    assert app.post("/api/sync", ids=[chosen])[0] == 400
    assert app.post("/api/sync", ids=[], confirm=True)[0] == 400
    assert app.post("/api/sync", ids="all", confirm=True)[0] == 400
    assert app.post("/api/sync", ids=["unknown"], confirm=True)[0] == 400
    assert fork.tip(fork.origin) == before


def test_other_web_sites_are_refused(app):
    host = f"127.0.0.1:{app.port}"
    assert app.ask("GET", "/api/state", headers={"Host": "evil.example"})[0] == 403
    assert app.ask("GET", "/api/state", headers={"Host": f"evil.example:{app.port}"})[0] == 403
    assert app.ask("POST", "/api/refresh", {}, {"Host": host})[0] == 403
    evil = {**POST, "Origin": "https://evil.example"}
    assert app.ask("POST", "/api/refresh", {}, evil)[0] == 403
    assert app.ask("POST", "/api/refresh", {}, {**POST, "Origin": f"http://{host}"})[0] == 200


def test_only_the_files_of_the_dashboard_are_served(app):
    status, page, headers = app.ask("GET", "/")
    assert status == 200 and b'href="/dashboard">GET STARTED' in page
    assert b"SYNC CHOSEN" in app.ask("GET", "/dashboard")[1]
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    for path in server_module.FILES:
        assert app.ask("GET", path)[0] == 200
    for path in ("/../start.py", "/%2e%2e/start.py", "/data/state.json", "/index.html"):
        assert app.ask("GET", path)[0] == 404


def test_both_pages_have_the_bookmark_picture():
    for name in ("welcome.html", "index.html"):
        page = (server_module.DASHBOARD / name).read_text("utf-8")
        assert '<link rel="icon" type="image/svg+xml" href="/favicon.svg">' in page


def test_open_page_can_see_a_new_version(app, monkeypatch, tmp_path):
    before = app.state()["version"]
    assert before and app.state()["version"] == before
    for name, _ in server_module.FILES.values():
        (tmp_path / name).write_text("new", "utf-8")
    monkeypatch.setattr(server_module, "DASHBOARD", tmp_path)
    assert app.state()["version"] > before


def test_wrong_requests_get_an_answer(app):
    assert app.ask("POST", "/api/refresh", [], POST)[0] == 400
    assert app.ask("POST", "/api/refresh", None, {**POST, "Content-Length": "999999"})[0] == 400
    assert app.post("/api/unknown")[0] == 404


def test_only_one_job_runs_at_a_time(app, monkeypatch, forks_folder):
    release = threading.Event()

    def slow(_folders):
        release.wait(10)
        return [], []

    monkeypatch.setattr(center_module.engine, "discover", slow)
    monkeypatch.setattr(center_module, "STOP_SECONDS", 0.1)
    try:
        assert app.ask("POST", "/api/refresh", {}, POST)[0] == 200
        assert app.state()["job"]["kind"] == "check"
        assert app.ask("POST", "/api/refresh", {}, POST)[0] == 409
        body = {"text": str(forks_folder)}
        assert app.ask("POST", "/api/source", body, POST)[0] == 409
        assert app.state()["folders"] == []
    finally:
        release.set()


def test_unexpected_error_does_not_lock_the_dashboard(app, monkeypatch):
    monkeypatch.setattr(center_module.engine, "discover", lambda _: 1 / 0)
    app.post("/api/refresh")
    state = app.state()
    assert state["job"] is None and state["notice"]["tone"] == "error"


def test_folder_must_exist_and_must_not_be_a_drive(tmp_path):
    store = Store(tmp_path / "data")
    for wrong in ("", "relative", str(tmp_path / "missing"), tmp_path.anchor):
        with pytest.raises(ValueError):
            store.add_folder(wrong)
    store.add_folder(str(tmp_path))
    store.add_folder(str(tmp_path))
    assert Store(tmp_path / "data").folders == [str(tmp_path.resolve())]


@pytest.mark.parametrize("content", ["{broken", "[]", '{"folders": 1}'])
def test_damaged_state_is_kept_aside(tmp_path, content):
    (tmp_path / "state.json").write_text(content)
    assert Store(tmp_path).folders == []
    assert (tmp_path / "state.damaged").read_text() == content


def test_command_line_preview_cancel_and_sync(make_fork, forks_folder, capsys):
    fork = make_fork()
    fork.commit_to_original("second")
    before = fork.tip(fork.origin)
    assert main.main([str(forks_folder), "--dry-run"], ask=None) == 0
    assert "READY TO SYNC  me/project: 1 commit behind" in capsys.readouterr().out
    assert main.main([str(forks_folder)], ask=lambda _: "yes") == 0
    assert "Nothing was changed" in capsys.readouterr().out
    assert fork.tip(fork.origin) == before
    assert main.main([str(forks_folder), "--repo", "me/other"], ask=None) == 1
    assert main.main([str(forks_folder), "--repo", "ME/project"], ask=lambda _: "SYNC") == 0
    assert "Synced 1 upstream commit." in capsys.readouterr().out
    assert fork.tip(fork.origin) == fork.tip(fork.upstream)


def test_command_line_reports_a_failed_check(make_fork, forks_folder, tmp_path):
    from conftest import git

    git(make_fork().clone, "remote", "set-url", "upstream", str(tmp_path / "nowhere"))
    assert main.main([str(forks_folder), "--dry-run"]) == 1
    assert main.main([str(tmp_path / "missing")]) == 1


def test_second_start_opens_the_running_app(app, monkeypatch, capsys):
    monkeypatch.setattr(server_module, "PORT", app.port)
    opened = []
    monkeypatch.setattr(start.webbrowser, "open", opened.append)
    assert start.main([]) == 0
    assert opened == [f"http://127.0.0.1:{app.port}/"]
    assert "already running" in capsys.readouterr().out


def test_port_of_another_program_is_reported(monkeypatch, capsys):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        monkeypatch.setattr(server_module, "PORT", other.getsockname()[1])
        monkeypatch.setattr(start, "already_running", lambda _url: False)
        monkeypatch.setattr(Server, "serve_forever", lambda _self: pytest.fail("it started"))
        assert start.main(["--no-browser"]) == 1
    assert "used by another program" in capsys.readouterr().err


def test_misspelled_github_name_is_not_saved(app, monkeypatch):
    def unknown(_name, _parents):
        raise server_module.github.NotFound("GitHub does not know this name, or it is private.")

    monkeypatch.setattr(server_module.github, "find_forks", unknown)
    status, answer = app.post("/api/source", text="github.com/misspelled")
    assert status == 400 and answer["error"].startswith("misspelled: GitHub does not know")
    assert app.post("/api/source", text="not a name")[0] == 400
    assert app.state()["accounts"] == []


def test_new_choice_replaces_the_old_one_and_deletes_nothing(app, monkeypatch, forks_folder):
    monkeypatch.setattr(server_module.github, "find_forks", lambda _name, _parents: ([], [], None))
    def chosen():
        state = app.state()
        return state["accounts"], state["folders"]

    app.post("/api/source", text="github.com/me")
    assert chosen() == (["me"], [])
    assert app.state()["notice"]["text"].startswith("me has no public forks yet.")
    app.post("/api/source", text=str(forks_folder))
    assert chosen() == ([], [str(forks_folder.resolve())])
    app.post("/api/source", text="Other")
    assert chosen() == (["Other"], [])
    assert app.post("/api/source", text="C:\\does-not-exist")[0] == 400
    assert chosen() == (["Other"], []) and forks_folder.is_dir()


def test_forks_stay_when_github_stops_answering_right_after_the_first_list(app, monkeypatch):
    fork = {"name": "me/one", "parent": "them/one", "organization": False}
    answers = [([fork], [], "")]

    def once(_name, _parents):
        if answers:
            return answers.pop()
        raise server_module.github.GitHubError("GitHub allows only 60 questions.")

    monkeypatch.setattr(server_module.github, "find_forks", once)
    monkeypatch.setattr(center_module.engine, "check_all", lambda repos, *_args, **_kwargs: repos)
    app.post("/api/source", text="Me")
    app.center.wait()
    assert answers == [] and app.state()["notice"]["tone"] == "success"  # Asked only once.
    app.post("/api/refresh")
    state = app.state()
    assert state["accounts"] == ["me"]  # As GitHub writes it.
    assert [repo["name"] for repo in state["repos"]] == ["me/one"]
    assert "60 questions" in state["notice"]["text"]


def test_name_is_kept_when_github_cannot_answer_now(app, monkeypatch):
    def limited(_name, _parents):
        raise server_module.github.GitHubError("GitHub allows only 60 questions.")

    monkeypatch.setattr(server_module.github, "find_forks", limited)
    app.post("/api/source", text="me")
    app.center.wait()
    assert app.state()["accounts"] == ["me"]
    assert app.state()["notice"]["text"] == "me: GitHub allows only 60 questions."


def test_profile_picture_of_the_chosen_account(app, monkeypatch):
    monkeypatch.setattr(server_module.github, "find_forks", lambda _name, _parents: ([], [], None))
    asked = []

    def picture(owner):
        asked.append(owner)
        if len(asked) > 1:
            raise server_module.github.GitHubError("The profile picture is not available.")
        return "image/png", b"picture"

    monkeypatch.setattr(server_module.github, "picture", picture)
    assert app.ask("GET", "/avatar")[0] == 404 and asked == []
    app.post("/api/source", text="github.com/me/project")
    assert app.ask("GET", "/avatar?of=someone-else")[0] == 404 and asked == []
    status, data, headers = app.ask("GET", "/avatar?of=me%2Fproject")
    assert (status, data, headers["Content-Type"]) == (200, b"picture", "image/png")
    assert app.ask("GET", "/avatar?of=Me%2FProject")[0] == 404
    assert asked == ["me", "me"]


def test_accounts_are_remembered_after_sign_out(app, monkeypatch):
    fork = {"name": "Me/one", "parent": "them/one", "organization": False}
    answers = {"me": ([fork], [], None), "you": ([], [], None)}

    def find_forks(name, _parents):
        if name.lower() not in answers:
            raise server_module.github.GitHubError("GitHub allows only 60 questions.")
        return answers[name.lower()]

    monkeypatch.setattr(server_module.github, "find_forks", find_forks)
    monkeypatch.setattr(center_module.engine, "add_github_forks", lambda *_: [])
    monkeypatch.setattr(server_module.github, "picture", lambda _: ("image/png", b"picture"))
    for name in ("me", "you", "not-confirmed", "ME"):
        app.post("/api/source", text=name)
        app.center.wait()
    app.post("/api/sign-out")
    app.center.wait()
    state = app.state()
    assert state["accounts"] == [] and state["remembered"] == ["Me", "you"]
    assert app.ask("GET", "/avatar?of=you")[0] == 200
    assert app.ask("GET", "/avatar?of=not-confirmed")[0] == 404

    app.post("/api/forget", name="me")
    store = app.center.store
    assert app.state()["remembered"] == ["you"] and "me" not in store.known
    assert type(store)(store.file.parent).remembered == ["you"]


def test_sign_out_and_back_shows_the_forks_again_during_the_limit(app, monkeypatch):
    fork = {"name": "me/one", "parent": "them/one", "organization": False}
    monkeypatch.setattr(center_module.engine, "check_all", lambda repos, *_args, **_kwargs: repos)
    monkeypatch.setattr(server_module.github, "find_forks", lambda _name, _parents: ([fork], [], None))
    app.post("/api/source", text="me")
    assert len(app.state()["repos"]) == 1
    assert app.post("/api/sign-out")[0] == 200
    state = app.state()
    assert (state["accounts"], state["folders"], state["repos"]) == ([], [], [])
    assert state["notice"]["text"] == ""

    def limited(_name, _parents):
        raise server_module.github.GitHubError("Limit.")

    monkeypatch.setattr(server_module.github, "find_forks", limited)
    app.post("/api/source", text="me")
    assert [repo["name"] for repo in app.state()["repos"]] == ["me/one"]
