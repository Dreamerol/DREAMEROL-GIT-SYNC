"""Real Git repositories in a temporary folder; no network and no GitHub."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from git_sync import repos as engine  # noqa: E402


@pytest.fixture(autouse=True)
def own_git_settings(tmp_path, monkeypatch):
    """Tests use neither the Git settings nor the sign-ins of this computer."""
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n name = Test\n email = test@example.invalid\n"
        "[init]\n defaultBranch = main\n templateDir =\n[core]\n autocrlf = false\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in list(os.environ):
        if name.startswith("GIT_") and name not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
            monkeypatch.delenv(name)


def git(folder, *args):
    result = subprocess.run(
        ["git", "-C", str(folder), *args], capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


class Fork:
    """An original, its fork, and a clone of the fork on "this computer"."""

    def __init__(self, base, name="project", branch="main", samples=None):
        self.branch = branch
        self.upstream, self.origin, self.writer, self.clone = self.places(base, name)
        if samples is not None:
            sample = samples / branch.replace("/", "-")
            if not sample.exists():
                sample.mkdir()
                Fork(sample, "sample", branch)
            return self._copy(Fork.places(sample, "sample"), sample, base)
        for folder in (self.upstream, self.origin.parent, self.writer.parent, self.clone.parent):
            folder.mkdir(parents=True, exist_ok=True)
        git(self.upstream, "init", "-q", "--bare", "-b", branch)
        git(base, "clone", "-q", self.upstream.as_posix(), str(self.writer))
        git(self.writer, "checkout", "-q", "-B", branch)
        self.commit_to_original("first")
        git(base, "clone", "-q", "--bare", self.upstream.as_posix(), str(self.origin))
        git(base, "clone", "-q", self.origin.as_posix(), str(self.clone))
        git(self.clone, "remote", "add", "upstream", self.upstream.as_posix())

    @staticmethod
    def places(base, name):
        return (
            base / "servers" / "original" / f"{name}.git",
            base / "servers" / "me" / f"{name}.git",
            base / "writer" / name,
            base / "forks" / name,
        )

    def _copy(self, sources, sample, base):
        """Copy a finished sample; only the addresses in its settings change."""
        targets = (self.upstream, self.origin, self.writer, self.clone)
        for source, target in zip(sources, targets):
            shutil.copytree(source, target)
        for folder in targets:
            config = folder / (".git/config" if (folder / ".git").exists() else "config")
            text = config.read_text("utf-8")
            for source, target in zip(sources, targets):
                text = text.replace(source.as_posix(), target.as_posix())
            assert sample.as_posix() not in text
            config.write_text(text, "utf-8", newline="\n")

    def _commit(self, message):
        (self.writer / f"{message}.txt").write_text(message)
        git(self.writer, "add", ".")
        git(self.writer, "commit", "-q", "-m", message)

    def commit_to_original(self, message):
        self._commit(message)
        git(self.writer, "push", "-q", str(self.upstream), f"HEAD:refs/heads/{self.branch}")

    def commit_to_fork(self, message):
        """Someone changes the fork itself, on top of its own last commit."""
        git(self.writer, "fetch", "-q", str(self.origin), self.branch)
        before = git(self.writer, "rev-parse", "HEAD")
        git(self.writer, "reset", "-q", "--hard", "FETCH_HEAD")
        self._commit(message)
        git(self.writer, "push", "-q", str(self.origin), f"HEAD:refs/heads/{self.branch}")
        git(self.writer, "reset", "-q", "--hard", before)

    def tip(self, server):
        return git(server, "rev-parse", f"refs/heads/{self.branch}")


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    return tmp_path_factory.mktemp("samples")


@pytest.fixture
def make_fork(tmp_path, samples):
    return lambda *args, **kwargs: Fork(tmp_path, *args, samples=samples, **kwargs)


@pytest.fixture
def forks_folder(tmp_path):
    folder = tmp_path / "forks"
    folder.mkdir(exist_ok=True)
    return folder


def only(folder):
    found, skipped = engine.discover([folder])
    assert len(found) == 1, skipped
    return found[0]
