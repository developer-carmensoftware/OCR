"""Fail when a comment or doc names a repo file that no longer exists.

A rename leaves every mention of the old name behind, and a reader (or an agent) then
goes looking for a file that is gone. Two checks:

- File *names* in comments and docs: a mention of `services/foo.py` passes if any
  tracked file is called `foo.py`, so a moved file with its old path still passes.
- Relative markdown links: `[x](../../frontend/src/foo.tsx)` must resolve, from the
  linking doc's folder, to a tracked file or folder. This one catches moved paths.

Run from the repo root: `python scripts/docs/check_refs.py`. Exit 1 lists each stale
mention as `file:line: name`.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
import sys
from pathlib import PurePosixPath

SCANNED = (".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".md", ".sql", ".yml", ".yaml")
SKIPPED_DIRS = (
    "changelog/",  # a dated record: it names files as they were that day
    "supabase/migrations/",  # applied migrations are never edited
    ".claude/",  # vendored skills, which name their own files
    ".scratch/",
    "graphify-out/",
)
IMPORT_LINE = re.compile(r"^\s*(from|import)\s")
# Decision logs record what was true when each decision was made, and QA reports cite
# the code as it was on the day they were written, line numbers included. This script
# names example files to explain itself.
SKIPPED_FILES = re.compile(r"(^|/)06-decision-log\.md$|^docs/.+/qa/|^scripts/docs/check_refs\.py$")

# Names that are patterns or placeholders, or files kept out of git on purpose.
ALLOWED = {
    "YYYY-MM-DD.md",
    "SECURITY_PDPA_CHECKLIST.md",  # gitignored, kept locally (.gitignore)
    "rounded.md",  # a radius token in DESIGN.md
    "admin.jobs.type.sql",  # an i18n key
    "useAuth.ts",  # a naming example in skill.md
    "report.md",  # output files in example commands
    "backup.sql",
    "data.sql",
}

REF = re.compile(r"(?<![\w/.<*{$-])([A-Za-z0-9_][\w.-]*\.(?:py|tsx?|md|sql|cjs|mjs))(?![\w-])")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True)
    return [p for p in out.stdout.splitlines() if p]


def stale_mentions(paths: list[str]) -> list[str]:
    names = {PurePosixPath(p).name for p in paths}
    found = []
    for path in paths:
        if not path.endswith(SCANNED) or skipped(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            if path.endswith(".py") and IMPORT_LINE.match(line):
                continue  # `from sqlalchemy.sql import func` names a module, not a file
            for name in REF.findall(line):
                if name not in names and name not in ALLOWED:
                    found.append(f"{path}:{number}: {name}")
    return found


def skipped(path: str) -> bool:
    return path.startswith(SKIPPED_DIRS) or bool(SKIPPED_FILES.search(path))


def broken_links(paths: list[str]) -> list[str]:
    known = set(paths) | {str(parent) for p in paths for parent in PurePosixPath(p).parents}
    found = []
    for path in paths:
        if not path.endswith(".md") or skipped(path):
            continue
        with open(path, encoding="utf-8", errors="ignore") as fh:
            lines = fh.readlines()
        in_fence = False
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for target in LINK.findall(line):
                target = target.split("#")[0]
                if not target or ":" in target:  # an anchor in this doc, or a URL
                    continue
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                if resolved not in known:
                    found.append(f"{path}:{number}: link to {target}")
    return found


def main() -> int:
    paths = tracked()
    found = stale_mentions(paths) + broken_links(paths)
    for item in found:
        print(item)
    if found:
        print(
            f"\n{len(found)} mention(s) of files that do not exist. Point them at the current "
            "file, or delete the sentence if it only tells history.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
