"""Running Git: messages without secrets, a time limit, no foreign settings."""

import time

import pytest
from conftest import git

from git_sync.git import GitError, explain, redact, run


def test_secrets_are_removed_from_addresses():
    text = redact("fatal: unable to access 'https://me:t0ken@github.com/a/b.git/': error")
    assert text == "fatal: unable to access 'https://github.com/a/b.git/': error"
    assert "t0ken" not in explain("fatal: strange https://t0ken@example.com/x problem")


@pytest.mark.parametrize("message, part", [
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "not signed in"),
    ("git@github.com: Permission denied (publickey).", "not signed in"),
    ("remote: Permission to a/b.git denied to c.\nfatal: The requested URL returned error: 403", "no permission"),
    ("remote: Repository not found.\nfatal: repository 'https://github.com/a/b/' not found", "was not found"),
    ("fatal: unable to access 'x': Could not resolve host: github.com", "No connection"),
    ("! [remote rejected] main -> main (refusing to allow an OAuth App to create or update "
     "workflow `.github/workflows/a.yml` without `workflow` scope)", "\"workflow\" permission"),
    ("! [rejected] a -> main (non-fast-forward)", "received new commits"),
    ("remote: error: GH006: Protected branch update failed for refs/heads/main.", "protected"),
])
def test_known_problems_are_explained(message, part):
    assert part in explain(message)


def test_time_limit_stops_git_and_its_helpers(tmp_path):
    git(tmp_path, "init", "-q")
    started = time.monotonic()
    with pytest.raises(GitError, match="within 1 seconds"):
        run(tmp_path, "-c", "alias.wait=!sleep 30", "wait", timeout=1)
    assert time.monotonic() - started < 10


def test_variables_of_another_git_command_are_ignored(tmp_path, monkeypatch):
    for name in ("one", "two"):
        git(tmp_path, "init", "-q", name)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "two" / ".git"))
    assert run(tmp_path / "one", "rev-parse", "--show-toplevel").endswith("one")


def test_missing_git_is_explained(tmp_path, monkeypatch):
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError))
    with pytest.raises(GitError, match="Install Git"):
        run(tmp_path, "status")
