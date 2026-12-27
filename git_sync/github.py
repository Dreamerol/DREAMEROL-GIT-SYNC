"""Find the public forks of a GitHub account. Reads public data only, without a sign-in."""

import functools
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

API = "https://api.github.com"
PAGE_SIZE = 100
MOST_PAGES = 20
PICTURES = ("image/png", "image/jpeg", "image/gif", "image/webp")
LARGEST_PICTURE = 1_000_000
OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38})"
REPO = r"(?!\.{1,2}(?:/|$))[A-Za-z0-9._-]{1,100}"


class GitHubError(Exception):
    """GitHub gave no useful answer; the message is safe to show.

    "reset" is the time when GitHub answers again, if the hourly limit was reached.
    """

    def __init__(self, message, reset=None):
        super().__init__(message)
        self.reset = reset


class NotFound(GitHubError):
    """GitHub answered, and there is nothing to use under this name."""


def parse(text):
    """Return "owner" or "owner/repo" from a name or any GitHub address."""
    clean = re.sub(r"^(?:https?|ssh)://", "", text.strip(), flags=re.IGNORECASE)
    clean = re.sub(r"^(?:[^@/]*@)?(?:www\.)?github\.com[:/]", "", clean, flags=re.IGNORECASE)
    clean = re.split(r"[?#]", clean)[0].strip("/").removeprefix("@")
    parts = clean.split("/")
    owner, repo = parts[0], parts[1].removesuffix(".git") if len(parts) > 1 else ""
    if not re.fullmatch(OWNER, owner) or (repo and not re.fullmatch(REPO, repo)):
        raise ValueError("Enter a GitHub username or profile URL, for example github.com/YourName.")
    return f"{owner}/{repo}" if repo else owner


def _valid_windows_certificates():
    for store in ("CA", "ROOT"):
        for data, encoding, trust in ssl.enum_certificates(store):
            if encoding != "x509_asn":
                continue
            if trust is not True and ssl.Purpose.SERVER_AUTH.oid not in trust:
                continue
            single = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            try:
                single.load_verify_locations(cadata=data)
            except ssl.SSLError:
                continue
            details = single.get_ca_certs()
            if details and ssl.cert_time_to_seconds(details[0]["notAfter"]) > time.time():
                yield data


@functools.cache
def _secure_context():
    """Return the usual strict check of the server.

    Windows keeps expired certificates beside their valid successors. Python can choose
    the expired one and refuse GitHub, so only the valid ones are used.
    """
    if sys.platform != "win32":
        return ssl.create_default_context()
    context = ssl.create_default_context(cadata=b"".join(_valid_windows_certificates()))
    context.set_default_verify_paths()  # Honours SSL_CERT_FILE of company networks.
    return context


def _get(path):
    request = urllib.request.Request(
        API + path,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "dreamerol-git-sync"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20, context=_secure_context()) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise NotFound("GitHub does not know this name, or it is private.") from None
        if error.code in (403, 429):
            raise _limit_error(error.headers) from None
        raise GitHubError(f"GitHub answered with error {error.code}. Try again later.") from None
    except (OSError, ValueError) as error:
        if isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError):
            raise GitHubError(
                "The secure connection to GitHub could not be verified. Check the date of this "
                "computer and install the Windows updates."
                if sys.platform == "win32"
                else "The secure connection to GitHub could not be verified."
            ) from None
        raise GitHubError("GitHub does not answer. Check the internet connection.") from None


@functools.lru_cache(maxsize=16)
def picture(owner):
    """Return (type, data) of the public profile picture. It does not count for the limit."""
    request = urllib.request.Request(
        f"https://github.com/{owner}.png?size=96", headers={"User-Agent": "dreamerol-git-sync"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10, context=_secure_context()) as response:
            kind, data = response.headers.get_content_type(), response.read(LARGEST_PICTURE + 1)
    except (OSError, ValueError):
        raise GitHubError("The profile picture is not available.") from None
    if kind not in PICTURES or len(data) > LARGEST_PICTURE:
        raise GitHubError("The profile picture is not available.")
    return kind, data


def _limit_error(headers):
    try:
        reset = int(headers.get("X-RateLimit-Reset"))
    except (TypeError, ValueError):
        reset = None
    return GitHubError("GitHub allows only 60 requests per hour without a sign-in.", reset)


def clock(reset):
    return datetime.fromtimestamp(reset).strftime("%H:%M")


def _repositories(source):
    if "/" in source:
        return [_get(f"/repos/{source}")]
    try:
        return _pages(f"/users/{source}/repos?type=owner")
    except GitHubError as error:
        if error.reset is None:
            raise
        # The search of GitHub has a limit of its own, so it can still give the list.
        try:
            return _pages(f"/search/repositories?q=user:{source}+fork:only")
        except GitHubError:
            raise error from None


def _pages(path):
    found = []
    for page in range(1, MOST_PAGES + 1):
        answer = _get(f"{path}&per_page={PAGE_SIZE}&page={page}")
        if isinstance(answer, dict):
            if answer.get("incomplete_results"):
                raise GitHubError("GitHub did not give the whole list.")
            answer = answer["items"]
        found += answer
        if len(answer) < PAGE_SIZE:
            break
    return found


def find_forks(source, parents):
    """Return (forks, left_out, problem) for "owner" or "owner/repo".

    "parents" remembers the original of each fork, because every question counts
    against the hourly limit of GitHub.
    """
    found = _repositories(source)
    items = [item for item in found if item.get("fork")]
    if not items and "/" in source:
        raise NotFound(f"{source} is not a fork.")
    if not found:
        # GitHub hides some profiles from everybody else; their list is empty, not missing.
        try:
            _get(f"/users/{source}")
        except NotFound:
            raise NotFound(
                "GitHub does not show this profile to the public, so its forks cannot be found."
            ) from None

    def find_parent(item):
        key = str(item["id"])
        if key not in parents:
            detail = item if "parent" in item else _get(f"/repos/{item['full_name']}")
            parents[key] = (detail.get("parent") or {}).get("full_name", "")
        return parents[key]

    def one(item):
        name = item["full_name"]
        if item.get("archived"):
            return None, {"path": name, "reason": "it is archived, so it cannot change"}, None
        try:
            parent = find_parent(item)
        except GitHubError as error:
            left = {"path": name, "reason": "its original is not known yet", "waiting": True}
            return None, left, error
        if not re.fullmatch(f"{OWNER}/{REPO}", name) or not re.fullmatch(f"{OWNER}/{REPO}", parent):
            return None, {"path": name, "reason": "its original no longer exists"}, None
        organization = (item.get("owner") or {}).get("type") == "Organization"
        return {"name": name, "parent": parent, "organization": organization}, None, None

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(one, items))
    return (
        [fork for fork, _, _ in results if fork],
        [left for _, left, _ in results if left],
        next((problem for _, _, problem in results if problem), None),
    )


def clone_url(name, user=""):
    """Return the address for Git; the user name selects the right saved sign-in."""
    return f"https://{user + '@' if user else ''}github.com/{name}.git"
