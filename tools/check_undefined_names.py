"""Phase 8 static check: names referenced but never defined.

The Phase 7 bug was ``screen_reader`` calling ``_get_active_window_rect()``, which
did not exist; the surrounding ``except`` turned the resulting ``NameError`` into
an empty list, so the whole OCR tier was dead with one warning line as its only
symptom.

No linter is installed in this venv, so this is a focused AST pass over the
package.  It is deliberately conservative: it only reports a name when

* it is *loaded* inside a function,
* it is not a local, parameter, comprehension variable, or ``global``/import,
* it is not present at module scope, in builtins, or in ``__all__``-ish space.

Dynamic patterns (``getattr``, star-imports) produce noise, so a name that is
assigned anywhere in the file is accepted.

    .\\venv\\Scripts\\python.exe tools\\check_undefined_names.py
"""

from __future__ import annotations

import ast
import builtins
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "buggu"

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__"}


def _module_scope(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Names bound at module level, plus names bound *anywhere* (lenient set)."""
    module_names: set[str] = set()
    all_names: set[str] = set()

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                module_names.add(a.asname or a.name.split(".")[0])
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        module_names.add(n.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module_names.add(node.target.id)
        elif isinstance(node, (ast.If, ast.Try, ast.For, ast.While, ast.With)):
            # Names bound under a conditional are still globals.
            module_names |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}

    # Lenient pass: anything assigned/imported/defined anywhere in the file.
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            all_names.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                all_names.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            all_names.add(n.id)
        elif isinstance(n, ast.arg):
            all_names.add(n.arg)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            all_names.add(n.name)
        elif isinstance(n, ast.Global):
            all_names.update(n.names)

    return module_names | all_names, all_names


class _ScopeVisitor(ast.NodeVisitor):
    """Collect loaded names per function, excluding its own bindings."""

    def __init__(self, known: set[str]) -> None:
        self.known = known
        self.problems: list[tuple[int, str, str]] = []  # (line, name, func)
        self._func_stack: list[str] = []
        self._local_stack: list[set[str]] = []

    def _bindings(self, node: ast.AST) -> set[str]:
        out: set[str] = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                out.add(n.id)
            elif isinstance(n, ast.arg):
                out.add(n.arg)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n is not node:
                out.add(n.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    out.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                for a in n.names:
                    out.add(a.asname or a.name)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                out.add(n.name)
            elif isinstance(n, (ast.Global, ast.Nonlocal)):
                out.update(n.names)
        # Function *parameters* live on the args node.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
                out.add(arg.arg)
            if a.vararg:
                out.add(a.vararg.arg)
            if a.kwarg:
                out.add(a.kwarg.arg)
        return out

    def _visit_func(self, node: ast.AST) -> None:
        name = getattr(node, "name", "?")
        locals_ = self._bindings(node)
        # A nested function can see its enclosing locals too.
        visible = set(self.known)
        for s in self._local_stack:
            visible |= s
        self._func_stack.append(name)
        self._local_stack.append(locals_)
        for child in ast.iter_child_nodes(node):
            self.visit(child)
        self._local_stack.pop()
        self._func_stack.pop()

    visit_FunctionDef = _visit_func
    visit_AsyncFunctionDef = _visit_func

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and self._func_stack:
            name = node.id
            if name in BUILTINS:
                return
            if any(name in s for s in self._local_stack):
                return
            if name in self.known:
                return
            self.problems.append((node.lineno, name, self._func_stack[-1]))
        self.generic_visit(node)


def check_file(path: Path) -> list[tuple[int, str, str]]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except SyntaxError as exc:
        return [(exc.lineno or 0, f"SYNTAX_ERROR: {exc.msg}", "<module>")]
    module_and_all, _ = _module_scope(tree)
    visitor = _ScopeVisitor(module_and_all)
    visitor.visit(tree)
    # De-duplicate (same name/line across branches).
    return sorted(set(visitor.problems))


def main() -> int:
    files = sorted(PKG.rglob("*.py"))
    print(f"=== Phase 8 undefined-name check: {len(files)} files ===\n")
    total = 0
    for path in files:
        problems = check_file(path)
        if not problems:
            continue
        rel = path.relative_to(ROOT)
        print(f"{rel}")
        for line, name, func in problems:
            print(f"  L{line:<5} in {func}(): {name}")
        total += len(problems)
    print(f"\nundefined-name findings: {total}")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
