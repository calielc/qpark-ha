"""Choose the next release version from the commits since the last version tag.

The commits follow Conventional Commits (a squash merge uses the pull request title):
  "type!: ..." or a "BREAKING CHANGE:" line -> major
  "feat: ..."                               -> minor
  anything else                              -> patch

Prints GitHub Actions outputs: version, previous (tag, empty when none) and bump.
"""

from __future__ import annotations

import re
import subprocess
import sys

TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
TITLE = re.compile(r"^(?P<type>[a-z]+)(\([^)]*\))?(?P<breaking>!)?: \S")


def bump_for(messages: list[str]) -> str:
    """The largest bump any of the commit messages asks for."""
    bump = "patch"
    for message in messages:
        subject = message.strip().splitlines()[0] if message.strip() else ""
        m = TITLE.match(subject)
        if (m and m["breaking"]) or re.search(r"^BREAKING[ -]CHANGE:", message, re.MULTILINE):
            return "major"
        if m and m["type"] == "feat":
            bump = "minor"
    return bump


def next_version(previous: str | None, bump: str) -> str:
    major, minor, patch = (int(x) for x in TAG.match(previous).groups()) if previous else (0, 0, 0)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def is_title(title: str) -> bool:
    return TITLE.match(title) is not None


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def main() -> int:
    if sys.argv[1:2] == ["--check-title"]:
        title = sys.argv[2] if len(sys.argv) > 2 else ""
        if is_title(title):
            return 0
        print(
            f'The title "{title}" must have the form "type: description", for example '
            '"feat: add export" (minor), "fix: ..." (patch) or "feat!: ..." (major).',
            file=sys.stderr,
        )
        return 1
    tags = [t for t in _git("tag", "--merged", "HEAD", "--sort=-v:refname").split() if TAG.match(t)]
    previous = tags[0] if tags else None
    log_range = f"{previous}..HEAD" if previous else "HEAD"
    messages = [m for m in _git("log", "--format=%B%x00", log_range).split("\0") if m.strip()]
    bump = bump_for(messages)
    print(f"version={next_version(previous, bump)}")
    print(f"previous={previous or ''}")
    print(f"bump={bump}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
