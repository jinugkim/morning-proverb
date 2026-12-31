#!/usr/bin/env python3
"""Deterministic Quality, Anti-AI-Slop & Ratchet Harness Control runner (`Local == Pre-Commit == CI`)."""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_STAGED_FILE_RE = re.compile(r"(^|/)(\.env(\..+)?|.*\.(pem|key|p12)|token\.json)$")
ALLOWED_ENV_EXAMPLE_RE = re.compile(r"(^|/)\.env\.example$")
SECRET_DIFF_RE = re.compile(
    r"^\+.*(AIza[0-9A-Za-z_-]{35}|GOCSPX-[0-9A-Za-z_-]{20,}|ya29\.[0-9A-Za-z._-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b")
NOQA_RE = re.compile(r"#\s*noqa\b")
SKIP_DIRS = frozenset({".venv", "venv", ".git", "__pycache__", "node_modules", "build", "dist", "tests", "scripts", "docs"})


@dataclass(frozen=True)
class GateResult:
    name: str
    passed: bool
    duration_ms: int
    detail: str


def _resolve_tool(name: str) -> str | None:
    sibling = Path(sys.executable).parent / name
    if sibling.is_file():
        return str(sibling)
    return shutil.which(name)


def _run_subprocess(cmd: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=REPO_ROOT, text=True, capture_output=True, timeout=timeout, check=False)


def _iter_prod_py_files(root: Path) -> list[Path]:
    src_dir = root / "src"
    if src_dir.is_dir():
        return sorted(
            p for p in src_dir.rglob("*.py")
            if not any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts)
        )
    return sorted(
        p for p in root.rglob("*.py")
        if not any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts)
    )


def measure_quality_metrics(root: Path) -> dict[str, int]:
    broad_except = 0
    type_ignores = 0
    noqa_count = 0
    max_file_lines = 0
    for py_file in _iter_prod_py_files(root):
        text = py_file.read_text(encoding="utf-8")
        line_count = len(text.splitlines())
        if line_count > max_file_lines:
            max_file_lines = line_count
        type_ignores += len(TYPE_IGNORE_RE.findall(text))
        noqa_count += len(NOQA_RE.findall(text))
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ExceptHandler)
                and isinstance(node.type, ast.Name)
                and node.type.id in {"Exception", "BaseException"}
            ):
                broad_except += 1

    test_count = 0
    tests_dir = root / "tests"
    if tests_dir.is_dir():
        for py_file in sorted(tests_dir.rglob("test_*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    test_count += 1

    return {
        "broad_except_exception": broad_except,
        "type_ignores": type_ignores,
        "noqa": noqa_count,
        "max_file_lines": max_file_lines,
        "test_count": test_count,
    }


def _gate_quality_ratchet(root: Path = REPO_ROOT) -> GateResult:
    t0 = time.monotonic()
    ratchet_file = root / ".harness-ratchet.json"
    if not ratchet_file.is_file():
        return GateResult("quality-ratchet", False, int((time.monotonic() - t0) * 1000), "Missing .harness-ratchet.json")
    cfg = json.loads(ratchet_file.read_text(encoding="utf-8"))
    metrics = measure_quality_metrics(root)
    violations: list[str] = []
    for limit_key, metric_key in (
        ("max_broad_except_exception", "broad_except_exception"),
        ("max_type_ignores", "type_ignores"),
        ("max_noqa", "noqa"),
        ("max_file_lines", "max_file_lines"),
    ):
        if limit_key in cfg and metrics[metric_key] > int(cfg[limit_key]):
            violations.append(f"{metric_key}={metrics[metric_key]} exceeds {limit_key}={cfg[limit_key]}")
    if "min_test_count" in cfg and metrics["test_count"] < int(cfg["min_test_count"]):
        violations.append(f"test_count={metrics['test_count']} below min_test_count={cfg['min_test_count']}")
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if violations:
        return GateResult("quality-ratchet", False, elapsed_ms, "Ratchet regression:\n" + "\n".join(violations))
    return GateResult(
        "quality-ratchet",
        True,
        elapsed_ms,
        f"broad_except={metrics['broad_except_exception']}/{cfg.get('max_broad_except_exception', '-')} "
        f"type_ignores={metrics['type_ignores']}/{cfg.get('max_type_ignores', '-')} "
        f"noqa={metrics['noqa']}/{cfg.get('max_noqa', '-')} "
        f"max_lines={metrics['max_file_lines']}/{cfg.get('max_file_lines', '-')} "
        f"tests={metrics['test_count']}>={cfg.get('min_test_count', 0)}",
    )


def _gate_staged_secret_hygiene() -> GateResult:
    t0 = time.monotonic()
    staged_proc = _run_subprocess(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"], timeout=30)
    if staged_proc.returncode != 0:
        return GateResult("staged-secret-hygiene", False, int((time.monotonic() - t0) * 1000), staged_proc.stderr.strip())
    staged_files = [line.strip() for line in staged_proc.stdout.splitlines() if line.strip()]
    forbidden = [f for f in staged_files if FORBIDDEN_STAGED_FILE_RE.search(f) and not ALLOWED_ENV_EXAMPLE_RE.search(f)]
    if forbidden:
        return GateResult("staged-secret-hygiene", False, int((time.monotonic() - t0) * 1000), "Forbidden files: " + ", ".join(forbidden))
    diff_proc = _run_subprocess(
        [
            "git",
            "diff",
            "--cached",
            "--unified=0",
            "--",
            ":(exclude)tests/test_invariants.py",
            ":(exclude)tests/test_anti_slop.py",
            ":(exclude)scripts/harness.py",
        ],
        timeout=30,
    )
    for line in diff_proc.stdout.splitlines():
        if SECRET_DIFF_RE.search(line):
            return GateResult("staged-secret-hygiene", False, int((time.monotonic() - t0) * 1000), "Plaintext secret in staged diff")
    return GateResult("staged-secret-hygiene", True, int((time.monotonic() - t0) * 1000), f"Checked {len(staged_files)} staged file(s)")


def _gate_command(name: str, cmd: list[str], *, timeout: int = 300) -> GateResult:
    t0 = time.monotonic()
    proc = _run_subprocess(cmd, timeout=timeout)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    combined = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part.strip())
    if proc.returncode == 0:
        return GateResult(name, True, elapsed_ms, combined.splitlines()[-1] if combined else "ok")
    return GateResult(name, False, elapsed_ms, combined or f"exit={proc.returncode}")


def run_harness(mode: str) -> tuple[bool, list[GateResult]]:
    results: list[GateResult] = []
    if mode == "pre-commit":
        results.append(_gate_staged_secret_hygiene())
        if not results[-1].passed:
            return False, results

    results.append(_gate_quality_ratchet(REPO_ROOT))

    ruff_bin = _resolve_tool("ruff")
    pyright_bin = _resolve_tool("pyright")
    pytest_bin = _resolve_tool("pytest")
    missing = [n for n, b in (("ruff", ruff_bin), ("pytest", pytest_bin)) if not b]
    if mode in {"full", "ci"} and not pyright_bin:
        missing.append("pyright")
    if missing:
        results.append(GateResult("tool-availability", False, 0, f"Missing tools: {', '.join(missing)}"))
        return False, results

    assert ruff_bin is not None
    results.append(_gate_command("ruff-lint", [ruff_bin, "check", "."], timeout=120))
    if mode in {"full", "ci"}:
        assert pyright_bin is not None
        results.append(_gate_command("pyright-types", [pyright_bin, "--pythonpath", sys.executable], timeout=180))
    if (REPO_ROOT / "tests" / "test_anti_slop.py").is_file():
        results.append(_gate_command("anti-ai-slop", [sys.executable, "-m", "pytest", "tests/test_anti_slop.py", "-q"], timeout=120))
        pytest_cmd = [sys.executable, "-m", "pytest", "-q", "--ignore=tests/test_anti_slop.py"]
    else:
        pytest_cmd = [sys.executable, "-m", "pytest", "-q"]
    results.append(_gate_command("pytest-suite", pytest_cmd, timeout=300))
    return all(r.passed for r in results), results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic quality & harness control runner")
    parser.add_argument("--mode", choices=("pre-commit", "full", "ci"), default="full")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    t0 = time.monotonic()
    passed, results = run_harness(args.mode)
    total_ms = int((time.monotonic() - t0) * 1000)
    if args.as_json:
        print(json.dumps({"passed": passed, "mode": args.mode, "total_duration_ms": total_ms, "gates": [asdict(r) for r in results]}, ensure_ascii=False, indent=2))
    else:
        print(f"[harness:{args.mode}] {'PASS' if passed else 'FAIL'} ({total_ms}ms)")
        for r in results:
            print(f"  - [{'PASS' if r.passed else 'FAIL'}] {r.name} ({r.duration_ms}ms)")
            if not r.passed:
                for line in r.detail.splitlines()[:20]:
                    print(f"      {line}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
