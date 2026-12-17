"""Prove that a branch changed only comments and docstrings in its code files.

For a comment-cleanup PR: every changed `.py` file must parse to the same AST once
docstrings and other bare string statements are removed, and every changed
`.ts`/`.tsx`/`.js` file must print the same with comments removed. A file that differs
is a code change, which belongs in its own commit with its own test.

Run from the repo root: `python scripts/docs/comments_only.py [BASE]`, BASE defaulting
to `origin/main`. Compares BASE to the working tree, so uncommitted edits count. Needs
`frontend/node_modules` (for TypeScript) when TS files changed.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

PY = (".py",)
TS = (".ts", ".tsx", ".js", ".mjs", ".cjs")

_PRINT_TS = r"""
const ts = require(process.argv[1]);
const files = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const printer = ts.createPrinter({ removeComments: true });
const out = files.map(([name, src]) => {
  const kind = name.endsWith('.tsx') ? ts.ScriptKind.TSX : name.endsWith('.ts') ? ts.ScriptKind.TS : ts.ScriptKind.JS;
  const sf = ts.createSourceFile(name, src, ts.ScriptTarget.Latest, false, kind);
  return printer.printFile(sf);
});
process.stdout.write(JSON.stringify(out));
"""


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout


def old_text(base: str, path: str) -> str | None:
    done = subprocess.run(
        ["git", "show", f"{base}:{path}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return done.stdout if done.returncode == 0 else None


def py_shape(src: str) -> str:
    tree = ast.parse(src)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            kept = [
                s
                for s in body
                if not (
                    isinstance(s, ast.Expr)
                    and isinstance(s.value, ast.Constant)
                    and isinstance(s.value.value, str)
                )
            ]
            node.body = kept or [ast.Pass()]
    return ast.dump(tree, include_attributes=False)


def ts_shapes(pairs: list[tuple[str, str]]) -> list[str]:
    typescript = Path("frontend/node_modules/typescript").resolve()
    done = subprocess.run(
        ["node", "-e", _PRINT_TS, str(typescript)],
        input=json.dumps(pairs),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    # A JSX comment `{/* … */}` prints as an empty `{}`; blank lines carry no meaning.
    return [
        "\n".join(
            line.strip() for line in re.sub(r"\{\s*\}", "", text).splitlines() if line.strip()
        )
        for text in json.loads(done.stdout)
    ]


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    changed = [p for p in git("diff", "--name-only", base).splitlines() if p.endswith(PY + TS)]
    changed += [
        p
        for p in git("ls-files", "--others", "--exclude-standard").splitlines()
        if p.endswith(PY + TS)
    ]
    differ: list[str] = []
    ts_pairs: list[tuple[str, str, str]] = []
    for path in sorted(set(changed)):
        before = old_text(base, path)
        after = Path(path).read_text(encoding="utf-8") if Path(path).exists() else None
        if before is None or after is None:
            differ.append(f"{path} (added)" if before is None else f"{path} (deleted)")
        elif path.endswith(PY):
            if py_shape(before) != py_shape(after):
                differ.append(path)
        else:
            ts_pairs.append((path, before, after))
    if ts_pairs:
        shapes = ts_shapes([(p, s) for p, b, a in ts_pairs for s in (b, a)])
        for i, (path, _, _) in enumerate(ts_pairs):
            if shapes[2 * i] != shapes[2 * i + 1]:
                differ.append(path)
    for path in differ:
        print(f"code changed: {path}")
    checked = len(set(changed))
    print(
        f"{checked} code file(s) checked against {base}, {len(differ)} with code changes.",
        file=sys.stderr,
    )
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
