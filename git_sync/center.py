"""The state behind the dashboard: one job at a time, in the background."""

import threading
import time

from git_sync import github
from git_sync import repos as engine

SHORTEST_PAUSE = 60


class Busy(Exception):
    """Another check or sync is still running."""


class Center:
    def __init__(self, store):
        self.store = store
        self._lock = threading.RLock()
        self._thread = None
        self._timer = None
        self.continues_at = ""  # When a check stopped by the limit of GitHub goes on.
        self.repos, self.skipped = [], []
        self.job = None
        self.notice = {"tone": "", "text": ""}

    def state(self):
        with self._lock:
            return {
                "accounts": list(self.store.accounts),
                "folders": list(self.store.folders),
                "repos": [
                    {**repo.public(), "last_sync": self.store.last_sync.get(repo.id, "")}
                    for repo in self.repos
                ],
                "skipped": list(self.skipped),
                "job": dict(self.job) if self.job else None,
                "notice": dict(self.notice),
                "continues_at": self.continues_at,
                "history": self.store.history[:20],
            }

    def _start(self, kind, work):
        with self._lock:
            if self.job:
                raise Busy
            self.job = {"kind": kind, "done": 0, "total": 0, "current": ""}
            self.notice = {"tone": "", "text": ""}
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
            self.repos, self.skipped = found, skipped
            self.job["total"] = len(found)
        if not self.store.folders and not self.store.accounts:
            return "", ""
        if not found:
            return "warning", trouble or "No forks were found."
        engine.check_all(found, self._one_done)
        failed = sum(repo.status == engine.ERROR for repo in found)
        text = "Check finished."
        if failed:
            text += f" {failed} of {len(found)} could not be checked."
        return "warning" if failed or trouble else "success", f"{text} {trouble}".strip()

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
        for repo in chosen:
            self._change_job(current=repo.name)
            result, message = engine.sync(repo)
            results.append(result)
            try:
                self.store.add_result(repo, result, message)
            except OSError:
                unsaved = True
            self._one_done()
        text = ", ".join(
            f"{results.count(kind)} {kind}"
            for kind in ("synced", "skipped", "failed")
            if results.count(kind)
        )
        text = f"Sync finished: {text}." + (" The history could not be saved." if unsaved else "")
        tone = "error" if "failed" in results else "warning" if "skipped" in results else "success"
        return tone, text

    def change_sources(self, change):
        """Choose another account or folder and check again."""
        with self._lock:
            if self.job:
                raise Busy
            change(self.store)
            self.refresh()
