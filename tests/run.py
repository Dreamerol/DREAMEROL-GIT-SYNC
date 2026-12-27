"""Run the test files at the same time: python tests/run.py"""

import subprocess
import sys
from pathlib import Path

FOLDER = Path(__file__).resolve().parent


def main():
    running = [
        (file.name, subprocess.Popen(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(file)],
            cwd=FOLDER.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        ))
        for file in sorted(FOLDER.glob("test_*.py"))
    ]
    failed = False
    for name, process in running:
        output = process.communicate()[0].strip()
        failed = failed or process.returncode != 0
        print(f"{name}: {output.splitlines()[-1] if not process.returncode else output}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
