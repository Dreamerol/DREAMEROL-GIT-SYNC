"""Remember the chosen accounts, folders and syncs in data/, on this computer only."""

import json
import os
import threading
from pathlib import Path

from git_sync import github

DATA_FOLDER = Path(__file__).resolve().parents[1] / "data"
HISTORY_LENGTH = 50
SAVED_RESULTS = 10


def is_path(text):
    """Tell a folder on this computer from a GitHub name or address."""
    text = text.strip()
    return text.startswith(("/", "~", "\\\\", ".")) or text[1:3] in (":\\", ":/") or "\\" in text


def folder_problem(text):
    """Return why this folder cannot be used, or an empty text."""
    path = Path(text).expanduser()
    if not text.strip() or not path.is_absolute():
        return "Enter the full path of a folder."
    if not path.is_dir():
        return "This folder does not exist."
    if path.resolve() == Path(path.resolve().anchor):
        return "Choose a folder, not a whole drive."
    return ""


class Store:
    def __init__(self, folder=DATA_FOLDER):
        self.file = Path(folder) / "state.json"
        self.copies = Path(folder) / "forks"
        self._lock = threading.Lock()
        self._clear()
        try:
            data = json.loads(self.file.read_text("utf-8"))
            self.accounts = [a for a in data["accounts"] if isinstance(a, str)]
            self.folders = [f for f in data["folders"] if isinstance(f, str)]
            self.history = [h for h in data["history"] if isinstance(h, dict)]
            self.last_sync = dict(data["last_sync"])
            self.parents = dict(data["parents"])
            self.known = dict(data["known"])
            # The next two are missing in the first version.
            self.results = dict(data.get("results", {}))
            names = data.get("remembered", self._known_names())
            self.remembered = [name for name in names if isinstance(name, str)]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            # Keep a damaged file for the user instead of overwriting it.
            self._clear()
            try:
                os.replace(self.file, self.file.with_suffix(".damaged"))
            except OSError:
                pass

    def _clear(self):
        self.accounts, self.folders, self.history = [], [], []
        self.last_sync = {}
        self.parents = {}  # The original of each fork, by the number GitHub gave it.
        self.known = {}  # The last list of forks, for when GitHub does not answer.
        self.results = {}  # The last finished check of each account.
        self.remembered = []  # The accounts to choose from without writing their names.
        self._answers = {}

    def _save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.file.with_suffix(".tmp")
        names = (
            "accounts", "folders", "history", "last_sync", "parents", "known", "results",
            "remembered",
        )
        data = {name: getattr(self, name) for name in names}
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(temporary, self.file)

    def _known_names(self):
        """Return the accounts that had forks, written as GitHub writes them."""
        return [
            forks[0]["name"] if "/" in key else forks[0]["name"].split("/")[0]
            for key, forks in self.known.items()
            if forks
        ]

    def forget(self, name):
        """Remove a remembered account and its saved lists; nothing on GitHub changes."""
        with self._lock:
            self.remembered = [a for a in self.remembered if a.lower() != name.lower()]
            self.known.pop(name.lower(), None)
            self.results.pop(name.lower(), None)
            self._save()

    def add_account(self, text, answer=None):
        """Choose an account; "answer" is what GitHub just said, so it is not asked twice."""
        name = github.parse(text)
        forks = answer[0] if answer else ()
        with self._lock:
            if forks:
                new = {fork["name"] for fork in forks}
                old = [f for f in self.known.get(name.lower(), []) if f["name"] not in new]
                self.known[name.lower()] = list(forks) + old
            if answer:
                self._answers = {name.lower(): answer}
            if name.lower() not in (known.lower() for known in self.accounts):
                self.accounts.append(name)
                self._save()
        return name

    def find_forks(self, account):
        """Ask GitHub for the forks; without an answer use the last list."""
        try:
            answer = self._answers.pop(account.lower(), None)
            forks, left_out, problem = answer or github.find_forks(account, self.parents)
        except github.GitHubError as error:
            forks = self.known.get(account.lower(), [])
            note = " The last known list is shown." if forks else ""
            return forks, self._waiting(), github.GitHubError(f"{account}: {error}{note}", error.reset)
        if problem:  # The answer is not complete, so keep what was known before.
            found = {fork["name"] for fork in forks}
            missing = {item["path"] for item in left_out} - found
            kept = [f for f in self.known.get(account.lower(), []) if f["name"] in missing]
            forks = forks + kept
            names = {fork["name"] for fork in kept}
            left_out = [item for item in left_out if item["path"] not in names]
        with self._lock:
            if account in self.accounts:
                self.known[account.lower()] = forks
                # Only here GitHub has confirmed the name, so no misspelled one is remembered.
                if account.lower() not in (name.lower() for name in self.remembered):
                    self.remembered.append(account)
                self._save()
        if problem:
            problem = github.GitHubError(f"{account}: {problem}", problem.reset)
        return forks, left_out, problem

    def add_folder(self, text):
        problem = folder_problem(text)
        if problem:
            raise ValueError(problem)
        path = str(Path(text).expanduser().resolve())
        with self._lock:
            if path not in self.folders:
                self.folders.append(path)
                self._save()
        return path

    def keep_only(self, source):
        """Forget every other account and folder; nothing on the disk is deleted."""
        with self._lock:
            self.accounts = [a for a in self.accounts if a.lower() == source.lower()]
            self.folders = [f for f in self.folders if f == source]
            self._save()

    def _source(self):
        return "|".join([*self.accounts, *self.folders]).lower()

    def _waiting(self):
        """Return the forks that had no known original at the last check."""
        return [
            {"path": row["name"], "reason": row["message"], "waiting": True}
            for row in self.saved_results()[1].values()
            if row.get("status") == "waiting"
        ]

    def saved_results(self):
        """Return (time, forks) of the last finished check of the chosen account."""
        saved = self.results.get(self._source())
        try:
            return saved["checked_at"], {row["id"]: dict(row) for row in saved["repos"]}
        except (KeyError, TypeError, ValueError):
            return "", {}

    def save_results(self, checked_at, rows):
        with self._lock:
            source = self._source()
            self.results.pop(source, None)
            self.results[source] = {"checked_at": checked_at, "repos": rows}
            for old in list(self.results)[:-SAVED_RESULTS]:
                del self.results[old]
            self._save()

    def add_result(self, repo, result, message, time):
        """Remember one fork of a sync; all forks of the same sync have the same time."""
        with self._lock:
            entry = {"time": time, "name": repo.name, "result": result, "message": message}
            kept = [entry, *self.history]
            # A long sync is never cut; only older ones are dropped.
            self.history = [
                old for place, old in enumerate(kept)
                if place < HISTORY_LENGTH or old.get("time") == time
            ]
            if result == "synced":
                self.last_sync[repo.id] = time
            self._save()
