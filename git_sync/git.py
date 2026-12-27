"""Run Git commands safely: no prompts in the terminal, a time limit, no secrets in messages."""

import os
import re
import signal
import subprocess
import tempfile

CHECK_SECONDS = 120
PUSH_SECONDS = 300
DOWNLOAD_SECONDS = 1800
# Set by Git itself, for example inside a hook; they would redirect our commands.
REDIRECTING_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


class GitError(Exception):
    """A Git command failed; the message is safe to show."""


def redact(text):
    """Remove user names, passwords and tokens from web addresses."""
    return re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@']+@", r"\1", text)


def _environment(interactive):
    env = {k: v for k, v in os.environ.items() if k not in REDIRECTING_VARIABLES}
    env.update(LC_ALL="C", LANGUAGE="", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    if not interactive:
        # A check must not open sign-in windows; a sync the user confirmed may.
        env["GCM_INTERACTIVE"] = "never"
    return env


def _stop(process):
    """Stop Git together with its helpers, which would otherwise keep running."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()
    process.wait()


def run(folder, *args, timeout=CHECK_SECONDS, interactive=False, ok_codes=(0,)):
    """Run "git args" in the folder and return its output."""
    env = _environment(interactive)
    if not env.get("GIT_SSH_COMMAND") and not env.get("GIT_SSH") and args[0] in NETWORK_COMMANDS:
        if not run(folder, "config", "--get", "core.sshCommand", ok_codes=(0, 1)):
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    options = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    # Files instead of pipes: a helper that outlives Git cannot block us.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(
                ["git", "-C", str(folder), *args],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                env=env,
                **options,
            )
        except FileNotFoundError:
            raise GitError("Git was not found. Install Git and try again.") from None
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            _stop(process)
            raise GitError(f"Git did not answer within {timeout} seconds.") from None
        out.seek(0)
        err.seek(0)
        output = out.read().decode("utf-8", "replace").strip()
        errors = err.read().decode("utf-8", "replace").strip()
    if code not in ok_codes:
        raise GitError(explain(errors or output))
    return output


NETWORK_COMMANDS = ("fetch", "ls-remote", "push")

EXPLANATIONS = (
    (
        r"without [`']?workflows?[`']? (scope|permission)",
        "GitHub refused the change of a workflow file. Your Git sign-in needs the "
        "\"workflow\" permission.",
    ),
    (
        r"could not read (username|password)|authentication failed|terminal prompts disabled"
        r"|permission denied \(|invalid username or|cannot prompt because",
        "Git is not signed in for this repository. Synchronize again and sign in when Git "
        "asks, or run \"git push\" once in a clone of your fork.",
    ),
    (
        r"error: 403|permission to .* denied|write access to repository not granted",
        "Your Git sign-in has no permission to change this repository.",
    ),
    (
        r"repository .*not found|does not appear to be a git repository|error: 404",
        "The repository was not found, or your Git sign-in cannot see it.",
    ),
    (
        r"could not resolve host|failed to connect|connection (timed out|refused|reset)"
        r"|network is unreachable",
        "No connection to the server. Check the internet connection.",
    ),
    (
        r"host key verification failed",
        "SSH does not know this server yet. Run \"git fetch\" once in the folder and confirm it.",
    ),
    (
        r"non-fast-forward|\(fetch first\)|\(stale info\)",
        "The fork received new commits in the meantime. Nothing was changed.",
    ),
    (
        r"protected branch|gh006|gh013|repository rule violations",
        "The branch of the fork is protected on the server. Nothing was changed.",
    ),
    (
        r"dubious ownership",
        "This folder belongs to another user of the computer, so Git does not open it.",
    ),
)


def explain(message):
    """Turn the message of Git into one plain sentence, without secrets."""
    for pattern, explanation in EXPLANATIONS:
        if re.search(pattern, message, re.IGNORECASE):
            return explanation
    lines = [line.strip() for line in redact(message).splitlines() if line.strip()]
    important = [line for line in lines if re.match(r"(fatal|error|remote: error|!)", line)]
    return "Git: " + ((important or lines or ["the command failed."])[0])[:300]
