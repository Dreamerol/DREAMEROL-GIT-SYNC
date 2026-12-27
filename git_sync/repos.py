"""Find forks, compare them with their originals and synchronize them on the server.

The files, branches and uncommitted work in the local folders are never touched.
A check only downloads commits. A sync sends the commits of the original to the
fork with a plain push, which the server refuses if it would lose anything.
"""

import hashlib
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from git_sync import github
from git_sync.git import DOWNLOAD_SECONDS, PUSH_SECONDS, GitError, redact, run

UP_TO_DATE = "up-to-date"
READY = "ready"
UNSYNCABLE = "unsyncable"
ERROR = "error"
PENDING = "pending"
WAITING = "waiting"  # GitHub has not named the original of this fork yet.

SEARCH_DEPTH = 4
SKIPPED_FOLDERS = {"node_modules", "venv", "env", "__pycache__", "$recycle.bin"}
PARALLEL_CHECKS = 6


@dataclass
class Repo:
    """One fork, with a local copy that Git works in."""

    path: str
    name: str
    upstream: str
    origin_url: str = field(repr=False)
    upstream_url: str = field(repr=False)
    id: str = ""
    status: str = PENDING
    message: str = ""
    branch: str = ""
    ahead: int = 0
    behind: int = 0
    fork_sha: str = ""
    upstream_sha: str = ""
    web_url: str = ""
    upstream_web_url: str = ""
    compare_url: str = ""

    def public(self):
        """Return what the dashboard may see; remote addresses can hold secrets."""
        data = asdict(self)
        for private in ("origin_url", "upstream_url"):
            del data[private]
        return data


def identity(url):
    """Return the same text for every way to write the address of one repository."""
    url = url.strip()
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme.lower() == "file":
            return _local_identity(re.sub(r"^/(?=[A-Za-z]:)", "", parts.path))
        host, path = (parts.hostname or "").lower(), parts.path
    else:
        # git@host:owner/repo; one letter before the colon is a Windows drive.
        match = re.match(r"(?:[^@/\\]+@)?([^:/\\]{2,}):(.+)$", url)
        if not match:
            return _local_identity(url)
        host, path = match[1].lower(), match[2]
    return f"{host}/{_without_suffix(path).lower()}"


def _without_suffix(path):
    return path.strip("/").removesuffix(".git").rstrip("/")


def _local_identity(path):
    return os.path.normcase(os.path.realpath(path)).replace("\\", "/").removesuffix("/.git")


def _display_name(url):
    """Return owner/repository, or only the last part of a local address."""
    clean = _without_suffix(redact(url).replace("\\", "/"))
    parts = [part for part in re.split(r"[/:]", clean) if part]
    return "/".join(parts[-2:]) if parts else "unknown"


def _web_url(url):
    host, _, path = identity(url).partition("/")
    if host != "github.com" or path.count("/") != 1:
        return ""
    return "https://github.com/" + quote(_display_name(url))


def find_clones(folder, depth=SEARCH_DEPTH):
    """Yield the Git repositories in the folder, without looking inside them."""
    folder = Path(folder)
    if (folder / ".git").is_dir():
        yield folder
        return
    if depth == 0:
        return
    try:
        children = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for child in children:
        if child.name.startswith(".") or child.name.lower() in SKIPPED_FOLDERS:
            continue
        try:
            # A link or junction could lead outside the chosen folder.
            real = child.is_dir() and os.path.realpath(child) == os.path.join(
                os.path.realpath(folder), child.name
            )
        except OSError:
            continue
        if real:
            yield from find_clones(child, depth - 1)


def _addresses(path, remote, push=False):
    args = ["remote", "get-url", "--all", *(["--push"] if push else []), remote]
    try:
        return run(path, *args).splitlines()
    except GitError:
        return []


def open_clone(path):
    """Return a Repo, or a text that says why this folder is not used."""
    names = run(path, "remote").split()
    if "origin" not in names:
        return "it has no \"origin\" remote"
    if "upstream" not in names:
        return "it has no \"upstream\" remote"
    origin, upstream = _addresses(path, "origin"), _addresses(path, "upstream")
    if not origin or not upstream:
        return "its \"origin\" or \"upstream\" remote has no address"
    if identity(origin[0]) == identity(upstream[0]):
        return "\"origin\" and \"upstream\" are the same repository"
    if {identity(url) for url in _addresses(path, "origin", push=True)} != {identity(origin[0])}:
        return "\"origin\" sends changes to another address than it reads from"
    return _new_repo(path, origin[0], upstream[0])


def _new_repo(path, origin, upstream):
    return Repo(
        path=str(path),
        name=_display_name(origin),
        upstream=_display_name(upstream),
        origin_url=origin,
        upstream_url=upstream,
        id=hashlib.sha256(identity(origin).encode()).hexdigest()[:16],
        web_url=_web_url(origin),
        upstream_web_url=_web_url(upstream),
    )


def open_github_fork(fork, copies):
    """Return a Repo for a fork on GitHub, with an own working copy of the app.

    The copy starts empty. Commits are downloaded only when the fork differs.
    """
    owner = fork["name"].split("/")[0]
    origin = github.clone_url(fork["name"], "" if fork["organization"] else owner)
    upstream = github.clone_url(fork["parent"])
    path = Path(copies) / fork["name"].replace("/", "__").lower()
    if not (path / ".git").is_dir():
        path.mkdir(parents=True, exist_ok=True)
        run(path, "init", "--quiet", "--template=")
    for name, url in (("origin", origin), ("upstream", upstream)):
        if run(path, "config", "--local", "--get", f"remote.{name}.url", ok_codes=(0, 1)) != url:
            run(path, "config", "--local", f"remote.{name}.url", url)
    return _new_repo(path, origin, upstream)


def add_github_forks(repos, forks, copies):
    """Add the forks that no chosen folder already has; return those that failed."""
    known = {identity(repo.origin_url) for repo in repos}
    new = [f for f in forks if identity(github.clone_url(f["name"])) not in known]

    def one(fork):
        try:
            return open_github_fork(fork, copies)
        except (GitError, OSError) as error:
            reason = str(error) if isinstance(error, GitError) else "its copy could not be saved"
            return {"path": fork["name"], "reason": reason}

    with ThreadPoolExecutor(PARALLEL_CHECKS) as pool:
        results = list(pool.map(one, new))
    repos += [result for result in results if isinstance(result, Repo)]
    repos.sort(key=lambda repo: repo.name.lower())
    return [result for result in results if not isinstance(result, Repo)]


def discover(folders):
    """Return the forks in the folders and the repositories that are left out."""
    repos, skipped = {}, []
    for folder in folders:
        for path in find_clones(folder):
            try:
                found = open_clone(path)
            except GitError as error:
                found = str(error)
            if isinstance(found, str):
                skipped.append({"path": str(path), "reason": found})
            elif found.id in repos:
                if repos[found.id].path != found.path:
                    skipped.append(
                        {"path": found.path, "reason": f"the same fork is in {repos[found.id].path}"}
                    )
            else:
                repos[found.id] = found
    return sorted(repos.values(), key=lambda r: r.name.lower()), skipped


def _default_branch(repo):
    """Return the default branch of the original and its last commit."""
    lines = run(repo.path, "ls-remote", "--symref", "upstream", "HEAD").splitlines()
    branch = sha = ""
    for line in lines:
        value, _, name = line.partition("\t")
        if name == "HEAD":
            if value.startswith("ref: refs/heads/"):
                branch = value.removeprefix("ref: refs/heads/")
            else:
                sha = value
    if not branch or not sha:
        raise GitError("The original repository is empty or has no default branch.")
    return branch, sha


def _fork_commit(repo):
    ref = f"refs/heads/{repo.branch}"
    for line in run(repo.path, "ls-remote", "origin", ref).splitlines():
        sha, _, name = line.partition("\t")
        if name == ref:
            return sha
    return ""


def _download(repo, remote):
    """Download commits only: no local branch, tag or FETCH_HEAD changes."""
    run(
        repo.path, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
        "--no-recurse-submodules", "--no-auto-maintenance", "--refmap=", remote,
        f"refs/heads/{repo.branch}", timeout=DOWNLOAD_SECONDS,
    )


def _compare_url(repo):
    if not repo.web_url or not repo.upstream_web_url:
        return ""
    owner = repo.name.split("/")[0]
    branch = quote(repo.branch, safe="")
    return f"{repo.upstream_web_url}/compare/{branch}...{quote(owner)}:{branch}"


def _commits(number):
    return f"{number} commit" + ("" if number == 1 else "s")


def check(repo):
    """Compare the fork on the server with its original and set the status."""
    repo.ahead = repo.behind = 0
    repo.compare_url = repo.fork_sha = repo.upstream_sha = ""
    try:
        repo.branch, repo.upstream_sha = _default_branch(repo)
        repo.fork_sha = _fork_commit(repo)
        if not repo.fork_sha:
            repo.status = UNSYNCABLE
            repo.message = f"The fork has no branch \"{repo.branch}\", the main branch of the original."
            return repo
        if repo.fork_sha == repo.upstream_sha:
            repo.status, repo.message = UP_TO_DATE, "Nothing to synchronize."
            return repo
        if run(repo.path, "rev-parse", "--is-shallow-repository") == "true":
            raise GitError(
                "The local copy is not complete. Run \"git fetch --unshallow\" in its folder."
            )
        _download(repo, "upstream")
        _download(repo, "origin")
        counts = run(
            repo.path, "rev-list", "--left-right", "--count",
            f"{repo.fork_sha}...{repo.upstream_sha}", "--",
        )
        repo.ahead, repo.behind = (int(number) for number in counts.split())
    except GitError as error:
        repo.status, repo.message = ERROR, str(error)
        return repo
    if repo.ahead:
        repo.status = UNSYNCABLE
        repo.message = f"The fork has {_commits(repo.ahead)} of its own, so it is not changed."
        repo.compare_url = _compare_url(repo)
    else:
        repo.status = READY
        repo.message = f"{_commits(repo.behind)} behind the original."
    return repo


def check_all(repos, on_done=lambda repo: None, stopped=lambda: False):
    """Check several forks at the same time; "stopped" can end the check early."""
    def one(repo):
        if stopped():
            return
        check(repo)
        on_done(repo)

    with ThreadPoolExecutor(PARALLEL_CHECKS) as pool:
        list(pool.map(one, repos))
    return repos


def sync(repo):
    """Check the fork again and, only if it is safe, send it the new commits.

    Returns (result, message); result is "synced", "skipped" or "failed".
    """
    check(repo)
    if repo.status == ERROR:
        return "failed", repo.message
    if repo.status != READY:
        return "skipped", repo.message
    count = repo.behind
    try:
        # Never forced: the server accepts it only if the fork loses no commit.
        run(
            repo.path, "push", "--no-force", "--no-follow-tags", "--recurse-submodules=no",
            "origin", f"{repo.upstream_sha}:refs/heads/{repo.branch}",
            timeout=PUSH_SECONDS, interactive=True,
        )
    except GitError as error:
        repo.status, repo.message = ERROR, str(error)
        return "failed", repo.message
    try:
        now = _fork_commit(repo)
    except GitError:
        now = repo.upstream_sha  # Git already confirmed the push.
    if now != repo.upstream_sha:
        repo.status = ERROR
        repo.message = "The fork changed again right after the sync. Check it once more."
        return "failed", repo.message
    repo.fork_sha, repo.behind = now, 0
    repo.status, repo.message = UP_TO_DATE, "Nothing to synchronize."
    return "synced", f"Synced {count} upstream commit{'' if count == 1 else 's'}."
