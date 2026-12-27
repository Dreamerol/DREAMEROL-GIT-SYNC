"""Finding forks, their addresses, and problems during a check."""

import os
import subprocess

import pytest
from conftest import git, only

from git_sync import repos as engine


def test_main_branch_can_have_any_name(make_fork, forks_folder):
    fork = make_fork(branch="release/2.x")
    fork.commit_to_original("second")
    repo = only(forks_folder)
    assert engine.sync(repo)[0] == "synced"
    assert repo.branch == "release/2.x"


def test_fork_without_the_main_branch_of_the_original(make_fork, forks_folder):
    fork = make_fork()
    git(fork.origin, "branch", "-m", "main", "old")
    repo = engine.check(only(forks_folder))
    assert repo.status == engine.UNSYNCABLE and "no branch \"main\"" in repo.message


def test_original_that_disappeared_is_an_error_and_does_not_stop_the_others(
    make_fork, forks_folder
):
    make_fork("good")
    git(make_fork("lost").clone, "remote", "set-url", "upstream", str(forks_folder / "nowhere"))
    found, _ = engine.discover([forks_folder])
    done = []
    engine.check_all(found, lambda repo: done.append(repo.name))
    assert {r.name: r.status for r in found} == {
        "me/good": engine.UP_TO_DATE, "me/lost": engine.ERROR
    }
    assert sorted(done) == ["me/good", "me/lost"]


def test_empty_original_is_an_error(make_fork, forks_folder, tmp_path):
    fork = make_fork()
    git(tmp_path, "init", "-q", "--bare", str(tmp_path / "empty.git"))
    git(fork.clone, "remote", "set-url", "upstream", str(tmp_path / "empty.git"))
    repo = engine.check(only(forks_folder))
    assert repo.status == engine.ERROR and "empty" in repo.message


def test_incomplete_local_copy_is_explained(make_fork, forks_folder):
    fork = make_fork()
    fork.commit_to_original("second")
    git(fork.origin, "fetch", "-q", str(fork.upstream), "main:main")
    git(forks_folder, "clone", "-q", "--depth=1", fork.origin.as_uri(), "shallow")
    git(forks_folder / "shallow", "remote", "add", "upstream", str(fork.upstream))
    fork.commit_to_original("third")
    repo = engine.check(only(forks_folder / "shallow"))
    assert repo.status == engine.ERROR and "--unshallow" in repo.message


def test_repositories_that_are_not_forks_are_left_out_with_a_reason(make_fork, forks_folder):
    git(make_fork("no-upstream").clone, "remote", "remove", "upstream")
    git(make_fork("no-origin").clone, "remote", "remove", "origin")
    same = make_fork("same")
    git(same.clone, "remote", "set-url", "upstream", same.origin.as_posix() + "/")
    elsewhere = make_fork("elsewhere")
    git(elsewhere.clone, "remote", "set-url", "--push", "origin", str(same.origin))
    found, skipped = engine.discover([forks_folder])
    assert found == []
    reasons = {os.path.basename(item["path"]): item["reason"] for item in skipped}
    assert "no \"upstream\"" in reasons["no-upstream"]
    assert "no \"origin\"" in reasons["no-origin"]
    assert "same repository" in reasons["same"]
    assert "another address" in reasons["elsewhere"]


def test_search_goes_into_folders_but_not_into_repositories_or_links(make_fork, forks_folder):
    fork = make_fork("group/deep")
    git(fork.clone, "clone", "-q", str(fork.origin), "inside")
    (forks_folder / "node_modules" / "package" / ".git").mkdir(parents=True)
    (forks_folder / ".hidden" / "package" / ".git").mkdir(parents=True)
    outside = make_fork("outside").clone.rename(forks_folder.parent / "outside")
    link = forks_folder / "link"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(outside)
    assert list(engine.find_clones(forks_folder)) == [fork.clone]


def test_two_clones_of_one_fork_count_once(make_fork, forks_folder):
    fork = make_fork()
    git(forks_folder, "clone", "-q", str(fork.origin), "second")
    git(forks_folder / "second", "remote", "add", "upstream", str(fork.upstream))
    found, skipped = engine.discover([forks_folder, forks_folder])
    assert len(found) == 1 and "the same fork is in" in skipped[0]["reason"]


@pytest.mark.parametrize("url", [
    "https://github.com/Me/Repo",
    "https://github.com/me/repo.git/",
    "https://name:secret@GitHub.com/me/repo.git",
    "git@github.com:me/repo.git",
    "ssh://git@github.com:22/me/repo.git",
])
def test_every_way_to_write_an_address_is_the_same_repository(url):
    assert engine.identity(url) == "github.com/me/repo"


def test_public_data_has_links_but_no_secrets(make_fork, forks_folder):
    fork = make_fork()
    git(fork.clone, "remote", "set-url", "origin", "https://name:t0ken@github.com/Me/Repo.git")
    git(fork.clone, "remote", "set-url", "upstream", "git@github.com:Them/Repo.git")
    repo = only(forks_folder)
    repo.branch = "a/b"
    assert (repo.name, repo.upstream) == ("Me/Repo", "Them/Repo")
    assert repo.web_url == "https://github.com/Me/Repo"
    assert engine._compare_url(repo) == "https://github.com/Them/Repo/compare/a%2Fb...Me:a%2Fb"
    assert "t0ken" not in str(repo.public()) + repr(repo)
