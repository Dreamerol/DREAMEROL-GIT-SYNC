"""Forks found by a GitHub name: an invented GitHub, but real Git repositories."""

import io
import json
import ssl
import time
import urllib.error
from email.message import Message

import pytest

import main
from git_sync import center as center_module
from git_sync import github
from git_sync import repos as engine
from git_sync.center import Center
from git_sync.store import Store, is_path


class FakeGitHub:
    def __init__(self, servers):
        self.servers = servers
        self.answers, self.asked = {}, []

    def add(self, name, parent, number, **more):
        item = {"id": number, "full_name": name, "fork": bool(parent), "owner": {"type": "User"}, **more}
        owner = name.split("/")[0]
        path = f"/users/{owner}/repos?type=owner&per_page=100&page=1"
        self.answers.setdefault(path, []).append(item)
        self.answers[f"/repos/{name}"] = {**item, "parent": {"full_name": parent}}

    def get(self, path):
        self.asked.append(path)
        answer = self.answers.get(path, github.GitHubError("GitHub does not know this name."))
        if isinstance(answer, Exception):
            raise answer
        return answer

    def clone_url(self, name, user=""):
        return (self.servers / f"{name}.git").as_posix()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    fake = FakeGitHub(tmp_path / "servers")
    monkeypatch.setattr(github, "_get", fake.get)
    monkeypatch.setattr(github, "clone_url", fake.clone_url)
    return fake


@pytest.fixture
def center(tmp_path):
    return Center(Store(tmp_path / "data"))


def refresh(center):
    center.refresh()
    center.wait()
    return center.state()


def test_name_is_enough_to_find_and_synchronize_the_forks(fake, center, make_fork):
    behind, current = make_fork("behind"), make_fork("current")
    behind.commit_to_original("second")
    fake.add("me/behind", "original/behind", 1)
    fake.add("me/current", "original/current", 2)
    fake.add("me/own-project", None, 3)
    center.change_sources(lambda store: store.add_account("https://github.com/me"))
    center.wait()
    state = center.state()
    assert {r["name"]: r["status"] for r in state["repos"]} == {
        "me/behind": "ready", "me/current": "up-to-date"
    }
    center.sync([repo["id"] for repo in state["repos"]])
    center.wait()
    assert center.state()["notice"]["text"] == "Sync finished: 1 synced."
    assert behind.tip(behind.origin) == behind.tip(behind.upstream)
    assert current.tip(current.origin) == current.tip(current.upstream)


def test_original_is_asked_only_once(fake, center, make_fork):
    make_fork()
    fake.add("me/project", "original/project", 1)
    center.store.add_account("me")
    refresh(center)
    fake.asked.clear()
    again = Center(Store(center.store.file.parent))
    assert refresh(again)["repos"][0]["status"] == "up-to-date"
    assert not [path for path in fake.asked if path.startswith("/repos/")]


def test_last_list_is_used_when_github_does_not_answer(fake, center, make_fork):
    make_fork()
    fake.add("me/project", "original/project", 1)
    center.store.add_account("me")
    refresh(center)
    for path in fake.answers:
        fake.answers[path] = github.GitHubError("GitHub does not answer.")
    state = refresh(center)
    assert state["repos"][0]["status"] == "up-to-date"
    assert state["notice"]["tone"] == "warning" and "does not answer" in state["notice"]["text"]
    # The forks themselves were checked on their servers, so the time is new.
    center.checked_at = ""
    assert refresh(center)["checked_at"]


def test_limit_in_the_middle_keeps_the_forks_already_found(fake, center, make_fork):
    make_fork("one")
    fake.add("me/one", "original/one", 1)
    fake.add("me/two", "original/two", 2)
    fake.answers["/repos/me/two"] = github.GitHubError("GitHub allows only 60 questions.")
    center.store.add_account("me")
    state = refresh(center)
    assert [(repo["name"], repo["status"]) for repo in state["repos"]] == [
        ("me/two", "waiting"), ("me/one", "up-to-date")
    ]
    assert state["skipped"] == []
    assert "60 questions" in state["notice"]["text"]


def test_archived_and_orphaned_forks_are_left_out(fake, center):
    fake.add("me/old", "original/old", 1, archived=True)
    fake.add("me/orphan", "x/y", 2)
    fake.answers["/repos/me/orphan"]["parent"] = None
    center.store.add_account("me")
    state = refresh(center)
    assert state["repos"] == []
    assert sorted(i["reason"].split(",")[0] for i in state["skipped"]) == [
        "it is archived", "its original no longer exists"
    ]


def test_one_fork_by_its_address(fake, center, make_fork):
    make_fork("one")
    fake.add("me/one", "original/one", 1)
    fake.add("me/two", "original/two", 2)
    center.store.add_account("https://github.com/me/one")
    assert [repo["name"] for repo in refresh(center)["repos"]] == ["me/one"]
    fake.add("me/own", None, 3)
    fake.answers["/repos/me/own"]["fork"] = False
    with pytest.raises(github.GitHubError, match="not a fork"):
        github.find_forks("me/own", {})


def test_own_clone_is_preferred_to_a_second_copy(fake, center, make_fork, forks_folder):
    fork = make_fork()
    fake.add("me/project", "original/project", 1)
    center.store.add_folder(str(forks_folder))
    center.store.add_account("me")
    state = refresh(center)
    assert [repo["path"] for repo in state["repos"]] == [str(fork.clone)]


def test_every_page_of_a_long_list_is_read(fake):
    base = "/users/me/repos?type=owner&per_page=100&page="
    fake.answers[base + "1"] = [{"fork": False}] * 100
    fake.answers[base + "2"] = [{"fork": True, "id": 7, "full_name": "me/last"}]
    fake.answers["/repos/me/last"] = {"parent": {"full_name": "a/last"}}
    assert [f["name"] for f in github.find_forks("me", {})[0]] == ["me/last"]


def test_command_line_with_a_github_name(fake, make_fork, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main, "Store", lambda: Store(tmp_path / "data"))
    make_fork().commit_to_original("second")
    fake.add("me/project", "original/project", 1)
    assert main.main(["--github", "me", "--dry-run"]) == 0
    assert "READY TO SYNC  me/project" in capsys.readouterr().out
    assert main.main(["--github", "nobody", "--dry-run"]) == 1
    assert main.main(["--github", "not a name"]) == 1


@pytest.mark.parametrize("text, name", [
    ("My-Name", "My-Name"),
    ("@me", "me"),
    ("https://github.com/me?tab=repositories", "me"),
    ("github.com/me/repo.git", "me/repo"),
    ("git@github.com:me/repo.git", "me/repo"),
    ("https://www.github.com/me/repo/tree/main", "me/repo"),
])
def test_name_or_any_address_is_understood(text, name):
    assert github.parse(text) == name and not is_path(text)


@pytest.mark.parametrize("text", ["", "a b", "https://gitlab.com/a/b", "me/..", "me/a%2fb"])
def test_other_text_is_refused(text):
    with pytest.raises(ValueError, match="GitHub username or profile URL"):
        github.parse(text)


@pytest.mark.parametrize("text", ["C:\\Projects", "D:/work", "/home/me", "~/work", "\\\\server\\x"])
def test_folders_are_recognized(text):
    assert is_path(text)


def test_address_for_git_names_the_right_user_but_no_organization(tmp_path):
    fork = {"name": "Me/Repo", "parent": "Them/Repo", "organization": False}
    repo = engine.open_github_fork(fork, tmp_path)
    assert repo.origin_url == "https://Me@github.com/Me/Repo.git"
    assert repo.upstream_url == "https://github.com/Them/Repo.git"
    assert repo.web_url == "https://github.com/Me/Repo"
    company = engine.open_github_fork({**fork, "organization": True}, tmp_path)
    assert company.origin_url == "https://github.com/Me/Repo.git" and company.id == repo.id


@pytest.mark.parametrize("code, headers, part, reset", [
    (404, {}, "does not know", None),
    (403, {"X-RateLimit-Reset": "1800000000"}, "60 requests per hour", 1800000000),
    (429, {}, "60 requests per hour", None),
    (500, {}, "error 500", None),
])
def test_errors_of_github_are_explained(monkeypatch, code, headers, part, reset):
    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError("url", code, "", headers, io.BytesIO())

    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(github.GitHubError, match=part) as caught:
        github._get("/users/me")
    assert caught.value.reset == reset


def test_questions_to_github_carry_no_personal_data(monkeypatch):
    seen = []

    def answer(request, timeout, context):
        seen.append((request.full_url, dict(request.header_items())))
        return io.BytesIO(json.dumps([]).encode())

    monkeypatch.setattr("urllib.request.urlopen", answer)
    github._get("/users/me/repos")
    url, headers = seen[0]
    assert url == "https://api.github.com/users/me/repos"
    assert set(headers) == {"Accept", "User-agent"} and headers["User-agent"] == "dreamerol-git-sync"


def test_server_is_always_verified_and_expired_certificates_are_left_out():
    context = github._secure_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    if github.sys.platform == "win32":
        ends = [ssl.cert_time_to_seconds(c["notAfter"]) for c in context.get_ca_certs()]
        assert ends and min(ends) > time.time()


@pytest.mark.parametrize("reason, part", [
    (ssl.SSLCertVerificationError("expired"), "could not be verified"),
    (ConnectionRefusedError(), "does not answer"),
])
def test_connection_problems_are_told_apart(monkeypatch, reason, part):
    def fail(*_args, **_kwargs):
        raise urllib.error.URLError(reason)

    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(github.GitHubError, match=part):
        github._get("/users/me")


class FakeTimer:
    started = []

    def __init__(self, seconds, action):
        self.seconds, self.action, self.cancelled = seconds, action, False

    def start(self):
        self.started.append(self)

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def timers(monkeypatch):
    monkeypatch.setattr(FakeTimer, "started", [])
    monkeypatch.setattr(center_module.threading, "Timer", FakeTimer)
    return FakeTimer.started


def test_check_continues_by_itself_after_the_limit(fake, center, make_fork, timers):
    make_fork()
    fake.add("me/project", "original/project", 1)
    answers = dict(fake.answers)
    for path in fake.answers:
        fake.answers[path] = github.GitHubError("Limit.", time.time() + 1000)
    center.store.add_account("me")
    state = refresh(center)
    assert state["repos"] == [] and state["continues_at"]
    assert f"continues by itself at {state['continues_at']}" in state["notice"]["text"]
    assert len(timers) == 1 and 900 < timers[0].seconds < 1100

    fake.answers = answers
    timers[0].action()
    center.wait()
    state = center.state()
    assert [repo["status"] for repo in state["repos"]] == ["up-to-date"]
    assert state["continues_at"] == "" and state["notice"]["tone"] == "success"


def test_hidden_profile_is_not_the_same_as_a_profile_without_repositories(fake):
    fake.answers["/users/me/repos?type=owner&per_page=100&page=1"] = []
    fake.answers["/users/me"] = {"login": "me"}
    assert github.find_forks("me", {}) == ([], [], None)
    fake.answers["/users/me"] = github.NotFound("GitHub does not know this name.")
    with pytest.raises(github.NotFound, match="does not show this profile to the public"):
        github.find_forks("me", {})


def test_fork_without_a_known_original_is_shown_until_github_names_it(
    fake, center, make_fork, timers
):
    make_fork()
    fake.add("me/project", "original/project", 1)
    center.store.add_account("me")
    refresh(center)
    make_fork("new")
    fake.add("me/new", "original/new", 2)
    answers = dict(fake.answers)
    limit = github.GitHubError("Limit.", 1)
    fake.answers["/repos/me/new"] = limit

    def seen(some):
        return [(repo["name"], repo["status"]) for repo in some.state()["repos"]]

    expected = [("me/new", "waiting"), ("me/project", "up-to-date")]
    state = refresh(center)
    assert seen(center) == expected and state["skipped"] == [] and state["checked_at"]
    with pytest.raises(ValueError, match="READY TO SYNC"):
        center.sync([state["repos"][0]["id"]])
    # It does not disappear after a restart, nor when GitHub gives no list at all.
    again = center_module.Center(type(center.store)(center.store.file.parent))
    assert seen(again) == expected
    for path in fake.answers:
        fake.answers[path] = limit
    refresh(again)
    assert seen(again) == expected

    fake.answers = answers
    refresh(again)
    assert seen(again) == [("me/new", "up-to-date"), ("me/project", "up-to-date")]


def test_automatic_check_never_starts_a_sync(fake, center, make_fork, timers, monkeypatch):
    fork = make_fork()
    fork.commit_to_original("second")
    before = fork.tip(fork.origin)
    fake.add("me/project", "original/project", 1)
    answers = dict(fake.answers)
    for path in fake.answers:
        fake.answers[path] = github.GitHubError("Limit.", 1)
    synced = []
    monkeypatch.setattr(center_module.engine, "sync", synced.append)
    center.store.add_account("me")
    refresh(center)

    fake.answers = answers
    timers[0].action()
    center.wait()
    assert [repo["status"] for repo in center.state()["repos"]] == ["ready"]
    assert synced == [] and center.state()["history"] == []
    assert fork.tip(fork.origin) == before != fork.tip(fork.upstream)


def test_waiting_ends_when_another_account_is_chosen(fake, center, timers):
    fake.answers["/users/me/repos?type=owner&per_page=100&page=1"] = github.GitHubError("Limit.", 1)
    center.store.add_account("me")
    refresh(center)
    assert timers[0].seconds == center_module.SHORTEST_PAUSE  # Never asks without a pause.
    fake.add("you/own-project", None, 1)
    center.change_sources(lambda store: store.keep_only(store.add_account("you")))
    center.wait()
    assert timers[0].cancelled and len(timers) == 1 and center.state()["continues_at"] == ""


@pytest.mark.parametrize("kind, size, good", [
    ("image/png", 10, True), ("image/svg+xml", 10, False), ("text/html", 10, False),
    ("image/png", github.LARGEST_PICTURE + 1, False),
])
def test_only_a_real_and_small_picture_is_accepted(monkeypatch, kind, size, good):
    class Answer(io.BytesIO):
        headers = Message()

    Answer.headers["Content-Type"] = kind
    monkeypatch.setattr("urllib.request.urlopen", lambda *_args, **_kwargs: Answer(b"x" * size))
    github.picture.cache_clear()
    if good:
        assert github.picture("me") == (kind, b"x" * size)
    else:
        with pytest.raises(github.GitHubError):
            github.picture("me")
    github.picture.cache_clear()


def test_limit_in_the_middle_does_not_shorten_the_known_list(fake, tmp_path):
    for number, name in enumerate(("one", "two", "three")):
        fake.add(f"me/{name}", f"original/{name}", number)
    store = Store(tmp_path / "data")
    store.add_account("me")
    assert len(store.find_forks("me")[0]) == 3
    store.parents.clear()
    fake.answers["/repos/me/two"] = github.GitHubError("Limit.", 1)
    fake.add("me/new", "original/new", 9)
    fake.answers["/repos/me/new"] = github.GitHubError("Limit.", 1)

    store.add_account("me", github.find_forks("me", {}))
    forks, left_out, problem = store.find_forks("me")
    assert {fork["name"] for fork in forks} == {"me/one", "me/two", "me/three"}
    assert [item["path"] for item in left_out] == ["me/new"] and problem.reset == 1
    assert len(Store(tmp_path / "data").known["me"]) == 3


SEARCH = "/search/repositories?q=user:me+fork:only&per_page=100&page=1"


def test_refresh_works_during_the_limit_when_the_originals_are_known(fake, center, make_fork):
    make_fork()
    fake.add("me/project", "original/project", 1)
    center.store.add_account("me")
    refresh(center)
    items = fake.answers["/users/me/repos?type=owner&per_page=100&page=1"]
    for path in fake.answers:
        fake.answers[path] = github.GitHubError("Limit.", time.time() + 1000)
    fake.answers[SEARCH] = {"incomplete_results": False, "items": items}
    state = refresh(center)
    assert [repo["status"] for repo in state["repos"]] == ["up-to-date"]
    assert state["notice"] == {"tone": "success", "text": "Check finished."}
    assert state["continues_at"] == ""


def test_incomplete_search_is_not_taken_for_the_whole_list(fake):
    fake.answers["/users/me/repos?type=owner&per_page=100&page=1"] = github.GitHubError("Limit.", 5)
    fake.answers[SEARCH] = {"incomplete_results": True, "items": []}
    with pytest.raises(github.GitHubError, match="Limit.") as caught:
        github.find_forks("me", {})
    assert caught.value.reset == 5
