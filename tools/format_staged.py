"""Run inside pre-commit, which temporarily hides unstaged changes."""

import subprocess
import sys


def main(files: list[str]) -> int:
    if not files:
        return 0
    ruff = [sys.executable, "-m", "ruff"]
    lint = subprocess.run(
        [*ruff, "check", "--fix", "--no-unsafe-fixes", "--", *files],
        check=False,
    )
    fmt = subprocess.run([*ruff, "format", "--", *files], check=False)
    diff = subprocess.run(
        ["git", "diff", "--no-ext-diff", "--exit-code", "--", *files],
        check=False,
    )
    if diff.returncode == 1:
        print(
            "Review the diff and stage the intended changes before retrying."
        )
    return lint.returncode or fmt.returncode or diff.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
