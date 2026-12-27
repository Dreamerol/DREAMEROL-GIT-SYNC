"""DREAMEROL GIT SYNC in the command line: python main.py --github NAME [--dry-run]"""

import argparse
import os
import sys

from git_sync import github
from git_sync import repos as engine
from git_sync.store import Store, folder_problem

LABELS = {
    engine.UP_TO_DATE: "UP TO DATE",
    engine.READY: "READY TO SYNC",
    engine.UNSYNCABLE: "UNSYNCABLE",
    engine.ERROR: "NOT CHECKED",
}


def build_parser():
    parser = argparse.ArgumentParser(
        description="Bring your forks up to date with the Git on this computer."
    )
    parser.add_argument(
        "folders",
        nargs="*",
        metavar="FOLDER",
        help="Folder with cloned forks (default: what is saved in the dashboard).",
    )
    parser.add_argument(
        "--github",
        action="append",
        default=[],
        metavar="NAME",
        help="GitHub name or address with public forks (repeat for more).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Only show the state of the forks.")
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="OWNER/REPO",
        help="Only this fork (repeat for more).",
    )
    return parser


def main(argv=None, ask=input):
    args = build_parser().parse_args(argv)
    store = Store()
    chosen = bool(args.folders or args.github)
    folders = args.folders if chosen else store.folders
    try:
        accounts = [github.parse(n) for n in args.github] if chosen else store.accounts
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    if not folders and not accounts:
        print("Name your GitHub account: python main.py --github NAME", file=sys.stderr)
        return 1
    folders = [os.path.abspath(folder) for folder in folders]
    for folder in folders:
        problem = folder_problem(folder)
        if problem:
            print(f"{folder}: {problem}", file=sys.stderr)
            return 1

    repos, skipped = engine.discover(folders)
    trouble = False
    for account in accounts:
        forks, left_out, problem = store.find_forks(account)
        skipped += left_out + engine.add_github_forks(repos, forks, store.copies)
        if problem:
            trouble = True
            again = f" Try again after {github.clock(problem.reset)}." if problem.reset else ""
            print(f"{problem}{again}", file=sys.stderr)
    for item in skipped:
        print(f"Left out: {item['path']} ({item['reason']})")
    if args.repo:
        wanted = {name.lower() for name in args.repo}
        missing = wanted - {repo.name.lower() for repo in repos}
        if missing:
            print("Not found: " + ", ".join(sorted(missing)), file=sys.stderr)
            return 1
        repos = [repo for repo in repos if repo.name.lower() in wanted]
    if not repos:
        print("No forks were found.")
        return int(trouble)

    engine.check_all(repos)
    for repo in repos:
        print(f"{LABELS[repo.status]:14} {repo.name}: {repo.message}")
    failed = trouble or any(repo.status == engine.ERROR for repo in repos)
    ready = [repo for repo in repos if repo.status == engine.READY]
    if args.dry_run or not ready:
        return int(failed)

    print("\nThese forks will be changed:")
    for repo in ready:
        print(f" - {repo.name} ({repo.branch})")
    try:
        answer = ask("Type SYNC to continue, or anything else to cancel: ")
    except EOFError:
        answer = ""
    if answer.strip() != "SYNC":
        print("Cancelled. Nothing was changed.")
        return 0
    for repo in ready:
        result, message = engine.sync(repo)
        print(f"{result.upper():14} {repo.name}: {message}")
        failed = failed or result == "failed"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
