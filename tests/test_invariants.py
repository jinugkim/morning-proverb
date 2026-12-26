"""Policy-as-Test architectural and security invariants for morning-proverb."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

DEPRECATED_MODEL_RE = re.compile(
    r"gemini-(?:1\.[05]|2\.[05]|3\.6-flash)",
    re.IGNORECASE,
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
    ("Google OAuth Client Secret", re.compile(r"GOCSPX-[0-9A-Za-z_-]{20,}")),
    ("Google OAuth Access Token", re.compile(r"ya29\.[0-9A-Za-z._-]{20,}")),
    ("Private Key Header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)


def _iter_source_py_files() -> list[Path]:
    return sorted(
        p for p in REPO_ROOT.rglob("*.py")
        if not any(part in {".venv", "venv", ".git", "__pycache__", "tests"} for part in p.parts)
    )


def test_no_deprecated_gemini_models_in_source() -> None:
    violations: list[str] = []
    for py_file in _iter_source_py_files():
        text = py_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = DEPRECATED_MODEL_RE.search(line)
            if match:
                rel = py_file.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {match.group(0)}")
    assert not violations, "폐기된 Gemini 모델 ID 감지:\n" + "\n".join(violations)


def test_no_hardcoded_secrets_in_source() -> None:
    violations: list[str] = []
    for py_file in _iter_source_py_files():
        text = py_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    rel = py_file.relative_to(REPO_ROOT)
                    violations.append(f"{rel}:{lineno}: {label}")
    assert not violations, "평문 시크릿 패턴 감지:\n" + "\n".join(violations)


def test_ast_no_silent_except_pass_or_missing_subprocess_timeout() -> None:
    violations: list[str] = []
    for py_file in _iter_source_py_files():
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if (
                    len(node.body) == 1
                    and isinstance(node.body[0], ast.Pass)
                    and isinstance(node.type, ast.Name)
                    and node.type.id == "Exception"
                ):
                    violations.append(f"{rel}:{node.lineno}: silent 'except Exception: pass'")
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "run"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
            ):
                if "timeout" not in {kw.arg for kw in node.keywords}:
                    violations.append(f"{rel}:{node.lineno}: subprocess.run() missing timeout=")
    assert not violations, "AST 품질 게이트 위반:\n" + "\n".join(violations)
