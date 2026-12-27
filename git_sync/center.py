"""The state behind the dashboard: one job at a time, in the background."""

import threading
import time
from datetime import datetime, timezone

from git_sync import github
from git_sync import repos as engine

SHORTEST_PAUSE = 60
STOP_SECONDS = 20


class Busy(Exception):
    """Another check or sync is still running."""


class Center:
    def __init__(self, store):
        self.store = store
        self._lock = threading.RLock()
        self._thread = None
        self._timer = None
        self.continues_at = ""  # When a check stopped by the limit of GitHub goes on.
        self._stop = threading.Event()
        self.repos, self.skipped = [], []
        self.job = None
        self.notice = {"tone": "", "text": ""}
        self.checked_at, self._saved = store.saved_results()

    def state(self):
        with self._lock:
            rows = self._rows()
            return {
                "accounts": list(self.store.accounts),
                "remembered": list(self.store.remembered),
                "folders": list(self.store.folders),
                "repos": [
                    {**row, "last_sync": self.store.last_sync.get(row["id"], "")}
                    for row in rows
                ],
                "checked_at": self.checked_at,
                "skipped": [item for item in self.skipped if not item.get("waiting")],
                "job": dict(self.job) if self.job else None,
                "notice": dict(self.notice),
                "continues_at": self.continues_at,
                "history": self._history(rows),
            }

    def _rows(self):
        """Return the forks; "old" marks a saved result that is not checked again yet."""
        waiting = self._waiting_rows()
        if self.repos:
            return waiting + [self._row(repo) for repo in self.repos]
        ids = {row["id"] for row in waiting}
        return waiting + [
            {**row, "old": True} for row in self._saved.values() if row["id"] not in ids
        ]

    def _waiting_rows(self):
        """Return the forks whose original GitHub has not named yet, so that none is missing."""
        return [
            {
                "id": f"waiting-{item['path']}",
                "name": item["path"],
                "path": item["path"],
                "status": engine.WAITING,
                "message": "GitHub has not named its original yet.",
                "upstream": "not known yet",
                "web_url": f"https://github.com/{item['path']}",
                "upstream_web_url": "",
                "compare_url": "",
                "old": False,
            }
            for item in self.skipped
            if item.get("waiting")
        ]

    def _row(self, repo):
        saved = self._saved.get(repo.id)
        if saved and repo.status == engine.PENDING:
            return {**saved, "old": True}
        if saved and repo.status == engine.ERROR and saved["status"] != engine.ERROR:
            message = f"Saved result. The new check failed: {repo.message}"
            return {**saved, "old": True, "message": message}
        return {**repo.public(), "old": False}

    def _history(self, rows):
        """Return the forks of the last sync of the chosen account, in the order of the sync."""
        names = {row["name"] for row in rows}
        owners = {account.split("/")[0].lower() for account in self.store.accounts}
        own = [
            entry for entry in self.store.history
            if entry["name"] in names or entry["name"].split("/")[0].lower() in owners
        ]
        return [entry for entry in reversed(own) if entry["time"] == own[0]["time"]]

    def _start(self, kind, work):
        with self._lock:
            if self.job:
                raise Busy
            self.job = {"kind": kind, "done": 0, "total": 0, "current": ""}
            self.notice = {"tone": "", "text": ""}
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(work,))
            self._thread.start()

    def _run(self, work):
        try:
            tone, text = work()
        except Exception as error:  # The dashboard must never stay locked.
            tone, text = "error", f"Something went wrong: {type(error).__name__}. Press REFRESH."
        with self._lock:
            self.notice = {"tone": tone, "text": text}
            self.job = None

    def wait(self):
        """Wait for the running job, so that a push is never cut in the middle."""
        thread = self._thread
        if thread:
            thread.join()

    def _change_job(self, **changes):
        with self._lock:
            self.job.update(changes)

    def _one_done(self, _repo=None):
        with self._lock:
            self.job["done"] += 1

    def refresh(self):
        self._start("check", self._check_everything)

    def _continue_later(self, reset):
        """Check again by itself as soon as GitHub answers again."""
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer, self.continues_at = None, ""
            if reset is None:
                return
            pause = max(SHORTEST_PAUSE, reset - time.time() + 5)
            self.continues_at = github.clock(time.time() + pause)
            self._timer = threading.Timer(pause, self._continue)
            self._timer.daemon = True
            self._timer.start()

    def _continue(self):
        try:
            self.refresh()
        except Busy:
            self._continue_later(time.time())

    def _check_everything(self):
        found, skipped = engine.discover(self.store.folders)
        problems = []
        for account in list(self.store.accounts):
            forks, left_out, problem = self.store.find_forks(account)
            skipped += left_out + engine.add_github_forks(found, forks, self.store.copies)
            problems += [problem] if problem else []
        self._continue_later(max((p.reset for p in problems if p.reset), default=None))
        trouble = " ".join(str(problem) for problem in problems)
        if self.continues_at:
            trouble += f" The app continues by itself at {self.continues_at}."
        with self._lock:
            # The last results stay on the screen until each fork is checked again.
            self._saved = {row["id"]: row for row in self._rows()} if found or trouble else {}
            self.repos, self.skipped = found, skipped
            self.job["total"] = len(found)
        if not self.store.folders and not self.store.accounts:
            return "", ""
        if not found:
            return "warning", trouble or self._nothing_found()
        engine.check_all(found, self._one_done, self._stop.is_set)
        if self._stop.is_set():
            return "", ""
        failed = sum(repo.status == engine.ERROR for repo in found)
        self._save_results(complete=not failed)
        text = "Check finished."
        if failed:
            text += f" {failed} of {len(found)} could not be checked."
        return "warning" if failed or trouble else "success", f"{text} {trouble}".strip()

    def _nothing_found(self):
        if self.store.folders:
            return "No forks were found."
        name = self.store.accounts[0]
        return f"{name} has no public forks yet. Fork a repository on GitHub, then press REFRESH."

    def _save_results(self, complete=False):
        """Remember the results; the time changes only when no check failed."""
        if complete:
            self.checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        good = [
            self._saved[repo.id] if repo.status == engine.ERROR else repo.public()
            for repo in self.repos
            if repo.status != engine.ERROR or repo.id in self._saved
        ]
        try:
            self.store.save_results(self.checked_at, self._waiting_rows() + good)
        except OSError:
            pass  # The results are on the screen; only the next start is slower.

    def sync(self, ids):
        with self._lock:
            chosen = [r for r in self.repos if r.id in set(ids) and r.status == engine.READY]
        if not chosen:
            raise ValueError("No chosen fork is READY TO SYNC.")
        self._start("sync", lambda: self._sync(chosen))

    def _sync(self, chosen):
        self._change_job(total=len(chosen))
        results = []
        unsaved = False
        # One time for all forks of this sync, so that the history can show them together.
        started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        for repo in chosen:
            self._change_job(current=repo.name)
            result, message = engine.sync(repo)
            results.append(result)
            try:
                self.store.add_result(repo, result, message, started)
            except OSError:
                unsaved = True
            self._one_done()
        self._save_results()
        text = ", ".join(
            f"{results.count(kind)} {kind}"
            for kind in ("synced", "skipped", "failed")
            if results.count(kind)
        )
        text = f"Sync finished: {text}." + (" The history could not be saved." if unsaved else "")
        tone = "error" if "failed" in results else "warning" if "skipped" in results else "success"
        return tone, text

    def change_sources(self, change):
        """Choose another account or folder and check again. A sync is never interrupted."""
        with self._lock:
            checking = self.job and self.job["kind"] == "check"
            if checking:
                self._stop.set()
            thread = self._thread
        if checking:
            thread.join(STOP_SECONDS)
        with self._lock:
            if self.job:
                raise Busy
            change(self.store)
            self._continue_later(None)
            self.repos, self.skipped = [], []
            self.checked_at, self._saved = self.store.saved_results()
            self.refresh()
