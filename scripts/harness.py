#!/usr/bin/env python3
"""Deterministic Quality & Harness Control runner (`Local == Pre-Commit == CI`)."""

from __future__ import annotations

import argparse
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
    results.append(_gate_command("pytest-suite", [sys.executable, "-m", "pytest", "-q"], timeout=300))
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
                for line in r.detail.splitlines()[:25]:
                    print(f"      {line}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
