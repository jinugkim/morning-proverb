"""Anti-AI-Slop AST invariants preventing dummy stubs, silent failures, and assertionless tests."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = frozenset({".venv", "venv", ".git", "__pycache__", "node_modules", "build", "dist", "tests", "scripts", "docs"})
SLOP_MARKER_RE = re.compile(r"\b(?:PLACEHOLDER|DUMMY_IMPL|STUB_IMPL)\b")
BLANKET_NOQA_RE = re.compile(r"#\s*noqa\b(?!\s*:\s*[A-Z0-9,\s]+)")
BLANKET_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b(?!\s*\[[^\]]+\])")


def _iter_prod_py_files() -> list[Path]:
    out: list[Path] = []
    for p in sorted(REPO_ROOT.rglob("*.py")):
        rel_parts = p.relative_to(REPO_ROOT).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel_parts):
            continue
        out.append(p)
    return out


def _iter_test_py_files() -> list[Path]:
    tests_dir = REPO_ROOT / "tests"
    if not tests_dir.exists():
        return []
    return sorted(
        p for p in tests_dir.rglob("test_*.py")
        if not any(part in {".venv", "venv", ".git", "__pycache__"} for part in p.parts)
    )


def _strip_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def _is_abstract_or_overload(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in func.decorator_list:
        if isinstance(dec, ast.Name) and dec.id in {"abstractmethod", "overload"}:
            return True
        if isinstance(dec, ast.Attribute) and dec.attr in {"abstractmethod", "overload"}:
            return True
    return False


def _is_protocol_or_abc(cls: ast.ClassDef) -> bool:
    for base in cls.bases:
        if isinstance(base, ast.Name) and base.id in {"Protocol", "ABC"}:
            return True
        if isinstance(base, ast.Attribute) and base.attr in {"Protocol", "ABC"}:
            return True
    return False


def _stub_reason(stmts: list[ast.stmt]) -> str | None:
    if not stmts:
        return "empty body"
    if len(stmts) == 1:
        s = stmts[0]
        if isinstance(s, ast.Pass):
            return "stub 'pass'"
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
            return "stub '...'"
        if isinstance(s, ast.Raise) and s.exc is not None:
            exc = s.exc
            if (isinstance(exc, ast.Name) and exc.id == "NotImplementedError") or (
                isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name) and exc.func.id == "NotImplementedError"
            ):
                return "stub 'raise NotImplementedError'"
    return None


def test_no_dummy_stubs_or_debug_leftovers() -> None:
    violations: list[str] = []
    for py_file in _iter_prod_py_files():
        rel = py_file.relative_to(REPO_ROOT)
        text = py_file.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(py_file))
        parent_map = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                parent = parent_map.get(node)
                in_abc = isinstance(parent, ast.ClassDef) and _is_protocol_or_abc(parent)
                if not _is_abstract_or_overload(node) and not in_abc:
                    if reason := _stub_reason(_strip_docstring(node.body)):
                        violations.append(f"{rel}:{node.lineno}: {node.name}() -> {reason}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "breakpoint":
                violations.append(f"{rel}:{node.lineno}: breakpoint() leftover")
            elif isinstance(node, ast.ExceptHandler):
                if node.type is None:
                    violations.append(f"{rel}:{node.lineno}: bare 'except:' forbidden")
                elif isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"} and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    violations.append(f"{rel}:{node.lineno}: silent 'except {node.type.id}: pass'")
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT and SLOP_MARKER_RE.search(tok.string):
                violations.append(f"{rel}:{tok.start[0]}: slop marker {tok.string.strip()}")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if BLANKET_NOQA_RE.search(line):
                violations.append(f"{rel}:{lineno}: blanket '# noqa'")
            if BLANKET_TYPE_IGNORE_RE.search(line):
                violations.append(f"{rel}:{lineno}: blanket '# type: ignore'")
    assert not violations, "Anti-AI-Slop 위반:\n" + "\n".join(violations)


def _has_verification(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and (node.func.attr in {"raises", "fail", "warns"} or node.func.attr.startswith("assert")):
                return True
            if isinstance(node.func, ast.Name) and node.func.id.startswith("assert_"):
                return True
    return False


def test_no_assertionless_or_tautological_tests() -> None:
    violations: list[str] = []
    for py_file in _iter_test_py_files():
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                if not _has_verification(node):
                    violations.append(f"{rel}:{node.lineno}: {node.name}() has no assert/pytest.raises")
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Assert) and isinstance(sub.test, ast.Constant) and sub.test.value is True:
                        violations.append(f"{rel}:{sub.lineno}: tautological 'assert True' in {node.name}()")
    assert not violations, "더미/무효 테스트 감지:\n" + "\n".join(violations)
