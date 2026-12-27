"""Saved results: shown at once, marked as old, and never used for a sync."""

import json
import threading

import pytest

from git_sync import github
from git_sync import repos as engine
from git_sync.center import Busy, Center
from git_sync.store import SAVED_RESULTS, Store


@pytest.fixture
def center(tmp_path):
    return Center(Store(tmp_path / "data"))


def choose(center, folder):
    center.change_sources(lambda store: store.keep_only(store.add_folder(str(folder))))


def rows(center):
    return [(r["name"], r["status"], r["old"]) for r in center.state()["repos"]]


@pytest.fixture
def gate(monkeypatch):
    """Hold every check until the test opens the gate."""
    real, gate = engine.check, threading.Event()

    def slow(repo):
        gate.wait(10)
        real(repo)

    monkeypatch.setattr(engine, "check", slow)
    yield gate
    gate.set()


def test_results_are_shown_at_once_after_a_restart(center, make_fork, forks_folder):
    make_fork("one").commit_to_original("second")
    choose(center, forks_folder)
    center.wait()
    before = center.state()
    assert rows(center) == [("me/one", "ready", False)] and before["checked_at"]

    again = Center(Store(center.store.file.parent))
    assert rows(again) == [("me/one", "ready", True)]
    assert again.state()["checked_at"] == before["checked_at"]
    with pytest.raises(ValueError, match="READY TO SYNC"):
        again.sync([before["repos"][0]["id"]])  # An old result is never enough.


def test_rows_stay_during_a_refresh(center, make_fork, forks_folder, gate):
    fork = make_fork("one")
    gate.set()
    choose(center, forks_folder)
    center.wait()
    gate.clear()
    fork.commit_to_original("second")
    center.refresh()
    while not center.state()["job"]["total"]:
        pass
    assert rows(center) == [("me/one", "up-to-date", True)]
    gate.set()
    center.wait()
    assert rows(center) == [("me/one", "ready", False)]


def test_other_folder_can_be_chosen_during_a_check(center, make_fork, forks_folder, gate, tmp_path):
    for number in range(12):
        make_fork(f"project-{number}")
    choose(center, forks_folder)
    threading.Timer(0.3, gate.set).start()
    empty = tmp_path / "empty"
    empty.mkdir()
    choose(center, empty)
    center.wait()
    assert rows(center) == [] and center.state()["folders"] == [str(empty.resolve())]
    assert center.state()["checked_at"] == ""


def test_sync_is_never_interrupted_by_another_choice(center, make_fork, forks_folder, monkeypatch):
    fork = make_fork("one")
    fork.commit_to_original("second")
    choose(center, forks_folder)
    center.wait()
    release, real = threading.Event(), engine.sync

    def slow(repo):
        release.wait(10)
        return real(repo)

    monkeypatch.setattr(engine, "sync", slow)
    center.sync([center.state()["repos"][0]["id"]])
    try:
        with pytest.raises(Busy):
            choose(center, forks_folder)
    finally:
        release.set()
    center.wait()
    assert fork.tip(fork.origin) == fork.tip(fork.upstream)
    assert Store(center.store.file.parent).saved_results()[1].popitem()[1]["status"] == "up-to-date"


def test_failed_check_keeps_the_last_good_result_and_its_time(
    center, make_fork, forks_folder, monkeypatch
):
    make_fork("good")
    make_fork("bad").commit_to_original("second")
    choose(center, forks_folder)
    center.wait()
    center.checked_at = "2026-01-01T00:00:00+00:00"
    real = engine.check

    def fail(repo):
        if repo.name == "me/bad":
            repo.status, repo.message = engine.ERROR, "The server does not answer."
        else:
            real(repo)

    monkeypatch.setattr(engine, "check", fail)
    for _ in range(2):  # The second time nothing may have changed either.
        center.refresh()
        center.wait()
        state = center.state()
        assert rows(center) == [("me/bad", "ready", True), ("me/good", "up-to-date", False)]
        assert state["checked_at"] == "2026-01-01T00:00:00+00:00"
        assert "1 of 2 could not be checked" in state["notice"]["text"]
        assert state["repos"][0]["message"].endswith("failed: The server does not answer.")
    with pytest.raises(ValueError, match="READY TO SYNC"):
        center.sync([state["repos"][0]["id"]])
    time, saved = Store(center.store.file.parent).saved_results()
    assert time == "2026-01-01T00:00:00+00:00"
    assert sorted(row["status"] for row in saved.values()) == ["ready", "up-to-date"]

    monkeypatch.setattr(engine, "check", real)
    center.refresh()
    center.wait()
    assert center.state()["checked_at"] > "2026-01-01T00:00:00+00:00"
    assert [row[2] for row in rows(center)] == [False, False]


def test_another_account_never_shows_the_results_of_the_first(
    center, make_fork, gate, monkeypatch
):
    make_fork("shared")
    lists = {
        "me": [{"name": "me/shared", "parent": "original/shared", "organization": False}],
        "you": [{"name": "you/shared", "parent": "original/shared", "organization": False}],
    }
    limited = set()

    def find_forks(name, _parents):
        if name in limited:
            raise github.GitHubError("Limit.", 1)
        return lists[name], [], None

    servers = center.store.file.parents[1] / "servers"
    monkeypatch.setattr(github, "find_forks", find_forks)
    monkeypatch.setattr(
        github, "clone_url", lambda name, user="": (servers / f"{name}.git").as_posix()
    )

    def account(name):
        center.change_sources(lambda store: store.keep_only(store.add_account(name)))

    def foreign(owner):
        state = center.state()
        names = [row["name"] for row in state["repos"]] + [h["name"] for h in state["history"]]
        return [name for name in names if not name.startswith(owner + "/")]

    gate.set()
    account("me")
    center.wait()
    center.store.history = [{"name": "me/shared", "result": "synced", "message": "", "time": ""}]
    assert center.state()["checked_at"] and len(center.state()["history"]) == 1

    # The new account has no saved results, and its check has not finished yet.
    gate.clear()
    account("you")
    state = center.state()
    assert foreign("you") == [] and state["checked_at"] == "" and state["history"] == []
    # Back in the middle of that check: at once the own saved results.
    threading.Timer(0.2, gate.set).start()
    account("me")
    assert foreign("me") == [] and rows(center)[0][0] == "me/shared"
    assert center.state()["checked_at"]
    center.wait()
    assert foreign("me") == []

    # Also when GitHub does not answer for the new account.
    limited.add("you")
    account("you")
    center.wait()
    assert foreign("you") == [] and center.state()["checked_at"] == ""
    # And after signing out nothing is left on the screen.
    center.change_sources(lambda store: store.keep_only(""))
    center.wait()
    state = center.state()
    assert (state["repos"], state["history"], state["checked_at"], state["continues_at"]) == (
        [], [], "", ""
    )


def test_settings_of_the_first_version_are_still_read(tmp_path):
    store = Store(tmp_path)
    store.add_account("me")
    data = json.loads(store.file.read_text("utf-8"))
    del data["results"], data["remembered"]
    data["known"] = {"me": [{"name": "Me/one"}], "empty": [], "you/two": [{"name": "You/two"}]}
    store.file.write_text(json.dumps(data), "utf-8")
    again = Store(tmp_path)
    assert again.accounts == ["me"] and again.saved_results() == ("", {})
    assert again.remembered == ["Me", "You/two"]
    assert not list(tmp_path.glob("*.damaged"))


def test_only_the_last_accounts_are_kept_and_damaged_results_are_ignored(tmp_path):
    store = Store(tmp_path)
    for number in range(SAVED_RESULTS + 3):
        store.keep_only(store.add_account(f"user-{number}"))
        store.save_results("now", [{"id": "x"}])
    assert len(Store(tmp_path).results) == SAVED_RESULTS
    assert store.saved_results() == ("now", {"x": {"id": "x"}})
    store.results = {"user-12": {"checked_at": "now", "repos": [None]}}
    assert store.saved_results() == ("", {})
