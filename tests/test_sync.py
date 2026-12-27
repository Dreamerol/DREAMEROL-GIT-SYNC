"""Comparing and synchronizing forks with real Git repositories."""

import pytest
from conftest import git, only

from git_sync import repos as engine


def local_state(clone):
    files = {
        str(p.relative_to(clone)): p.read_bytes()
        for p in clone.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(clone).parts
    }
    return (
        files,
        git(clone, "status", "--porcelain=v2", "--branch"),
        git(clone, "for-each-ref"),
        git(clone, "stash", "list"),
        (clone / ".git" / "FETCH_HEAD").exists(),
    )


def test_fork_with_the_same_commit_is_up_to_date(make_fork, forks_folder):
    make_fork()
    assert engine.check(only(forks_folder)).status == engine.UP_TO_DATE


def test_fork_behind_is_ready_and_the_sync_brings_the_commits(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    fork.commit_to_original("third")
    repo = engine.check(only(forks_folder))
    assert (repo.status, repo.ahead, repo.behind) == (engine.READY, 0, 2)
    assert engine.sync(repo) == ("synced", "Synced 2 upstream commits.")
    assert fork.tip(fork.origin) == fork.tip(fork.upstream)
    assert engine.check(repo).status == engine.UP_TO_DATE


def test_check_changes_nothing_in_the_local_folder(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    (fork.clone / "first.txt").write_text("unsaved work")
    (fork.clone / "new.txt").write_text("not in Git")
    git(fork.clone, "switch", "-q", "-c", "my-work")
    before = local_state(fork.clone)
    engine.check(only(forks_folder))
    assert local_state(fork.clone) == before


def test_sync_keeps_files_branches_and_unsaved_work(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    (fork.clone / "first.txt").write_text("unsaved work")
    head, branch = git(fork.clone, "rev-parse", "HEAD"), git(fork.clone, "rev-parse", "main")
    status = git(fork.clone, "status", "--porcelain")
    assert engine.sync(only(forks_folder))[0] == "synced"
    assert (fork.clone / "first.txt").read_text() == "unsaved work"
    assert not (fork.clone / "second.txt").exists()
    assert git(fork.clone, "rev-parse", "HEAD") == head
    assert git(fork.clone, "rev-parse", "main") == branch
    assert git(fork.clone, "status", "--porcelain") == status


@pytest.mark.parametrize("original_moved", [False, True])
def test_fork_with_its_own_commits_is_never_changed(make_fork, forks_folder, original_moved):
    fork = make_fork()
    fork.commit_to_fork("mine")
    if original_moved:
        fork.commit_to_original("second")
    before = fork.tip(fork.origin)
    repo = only(forks_folder)
    result, message = engine.sync(repo)
    assert result == "skipped" and "1 commit of its own" in message
    assert (repo.status, repo.ahead, repo.behind) == (engine.UNSYNCABLE, 1, int(original_moved))
    assert fork.tip(fork.origin) == before


def test_commit_that_reaches_the_fork_during_the_sync_is_not_lost(
    make_fork, forks_folder, monkeypatch
):
    fork = make_fork()
    fork.commit_to_original("second")
    real_run = engine.run

    def run(folder, *args, **kwargs):
        if args[0] == "push":
            fork.commit_to_fork("surprise")
        return real_run(folder, *args, **kwargs)

    monkeypatch.setattr(engine, "run", run)
    result, message = engine.sync(only(forks_folder))
    assert result == "failed" and "Nothing was changed" in message
    assert git(fork.origin, "log", "-1", "--format=%s", "main") == "surprise"


def test_unsafe_git_settings_of_the_user_do_not_change_the_push(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    git(fork.clone, "tag", "-a", "private", "-m", "local tag")
    git(fork.clone, "branch", "private-branch")
    git(fork.clone, "config", "push.followTags", "true")
    git(fork.clone, "config", "push.default", "matching")
    git(fork.clone, "config", "remote.origin.push", "+refs/heads/*:refs/heads/*")
    assert engine.sync(only(forks_folder))[0] == "synced"
    assert git(fork.origin, "for-each-ref", "--format=%(refname)") == "refs/heads/main"


def test_forced_push_setting_cannot_overwrite_the_fork(make_fork, forks_folder, monkeypatch):
    fork = make_fork()
    fork.commit_to_fork("mine")
    fork.commit_to_original("second")
    git(fork.clone, "config", "remote.origin.push", "+refs/heads/main:refs/heads/main")
    before = fork.tip(fork.origin)

    def wrong_check(repo):
        repo.status, repo.branch, repo.behind = engine.READY, "main", 1
        repo.upstream_sha = fork.tip(fork.upstream)
        engine._download(repo, "upstream")
        return repo

    monkeypatch.setattr(engine, "check", wrong_check)
    assert engine.sync(only(forks_folder))[0] == "failed"
    assert fork.tip(fork.origin) == before


def test_hook_of_the_user_can_stop_the_push(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    hook = fork.clone / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'error: not today' >&2\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    before = fork.tip(fork.origin)
    assert engine.sync(only(forks_folder)) == ("failed", "Git: error: not today")
    assert fork.tip(fork.origin) == before
