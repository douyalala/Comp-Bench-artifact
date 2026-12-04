"""JSON structured output for ``comp-bench --format json``.

This module is the **sole addition** required to give comp-bench structured
JSON output.  It is imported lazily by ``cli.main()`` only when the user
passes ``--format json`` (or ``-f json``).

Architecture
------------
* **Data commands** (``env``, ``pids``, ``bids``, ``info``): handled via
  direct import of ``core.*`` functions — zero subprocess overhead.
* **Action commands** (``init``, ``checkout``, ``compile``, ``test``,
  ``clear-coverage``, ``get-coverage``, ``get-test-coverage``): the original
  CLI is re-invoked as a subprocess; structured data is extracted from
  the exit code and any result files the command wrote
  (``instance_info.json``, ``coverage.json``).
* **Unknown / new commands**: automatically served by a generic fallback
  extractor that returns ``exit_code`` + raw ``stdout`` / ``stderr``.
  No per-command work needed when new commands are added to ``cli.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

# framework/ directory (parent of core/)
_FRAMEWORK_DIR = Path(__file__).resolve().parent.parent


# ── JSON envelope ────────────────────────────────────────────────────────────

def _get_version() -> str:
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=False,
            cwd=str(_FRAMEWORK_DIR.parent),
        )
        return r.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _envelope(command: str, *, data=None, error=None, duration_s: float = 0.0) -> dict:
    return {
        "ok": error is None,
        "command": command,
        "data": data,
        "meta": {"version": _get_version(), "duration_s": round(duration_s, 3)},
        "error": error,
    }


def _error(code: str, message: str, hint: str | None = None) -> dict:
    return {"code": code, "message": message, "hint": hint}


# ── Direct handlers (data commands — no Docker) ─────────────────────────────

def _handle_env(_args) -> dict:
    import platform
    from .env import _docker_version, _image_local_status, _comp_bench_commit
    from .config import BASE_IMAGES, MEDIAN_COMMITS

    images = {}
    for proj, img in sorted(BASE_IMAGES.items()):
        images[proj] = {"image": img, "status": _image_local_status(img)}

    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "docker_version": _docker_version(),
        "comp_bench_sha": _comp_bench_commit(),
        "images": images,
        "median_commits": dict(sorted(MEDIAN_COMMITS.items())),
    }


def _handle_pids(_args) -> dict:
    from .dataset import get_pids
    pids = get_pids()
    return {"project_ids": pids, "count": len(pids)}


def _handle_bids(args) -> dict:
    from .dataset import get_bids
    bids = get_bids(args.project)
    return {"project": args.project, "instance_ids": bids, "count": len(bids)}


def _handle_info(args) -> dict:
    from .dataset import find_instance
    return find_instance(args.project, args.instance_id)


_DIRECT_HANDLERS: dict[str, callable] = {
    "env":  _handle_env,
    "pids": _handle_pids,
    "bids": _handle_bids,
    "info": _handle_info,
}


# ── Subprocess execution (action commands) ───────────────────────────────────

def _run_cli(argv: list[str]) -> subprocess.CompletedProcess:
    """Re-invoke the original CLI as a child process."""
    cmd = [sys.executable, "-m", "core.cli"] + argv
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_FRAMEWORK_DIR)
    return subprocess.run(
        cmd, capture_output=True, text=True,
        env=env,
    )


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


# ── Per-command data extractors ──────────────────────────────────────────────

def _extract_init(args, r) -> dict:
    return {
        "project": args.project,
        "status": "SUCCESS" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
    }


def _extract_checkout(args, r) -> dict:
    from .config import INSTANCE_INFO_FILE

    data: dict = {
        "instance_id": args.instance_id,
        "project": args.project,
        "work_dir": args.work_dir,
        "status": "SUCCESS" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
    }
    if r.returncode == 0:
        info_path = Path(args.work_dir) / args.instance_id / INSTANCE_INFO_FILE
        meta = _read_json(info_path)
        if meta:
            data["container_name"] = meta.get("container_name")
            data["base_commit"] = meta.get("base_commit")
            data["test_cases"] = meta.get("test_cases", [])
            data["instance_work_dir"] = str(info_path.parent)
    return data


def _extract_compile(args, r) -> dict:
    from .config import INSTANCE_INFO_FILE

    data: dict = {
        "status": "SUCCESS" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
        "coverage": getattr(args, "coverage", False),
    }
    meta = _read_json(Path(args.work_dir) / INSTANCE_INFO_FILE)
    if meta:
        data["instance_id"] = meta.get("instance_id")
        data["project"] = meta.get("project")
        if getattr(args, "coverage", False):
            data["coverage_build_dir"] = meta.get("coverage_build_dir")
            data["coverage_compiler"] = meta.get("coverage_compiler")
    return data


def _extract_test(args, r) -> dict:
    from .config import INSTANCE_INFO_FILE

    data: dict = {
        "status": "PASS" if r.returncode == 0 else "FAIL",
        "exit_code": r.returncode,
        "coverage": getattr(args, "coverage", False),
    }
    meta = _read_json(Path(args.work_dir) / INSTANCE_INFO_FILE)
    if meta:
        data["instance_id"] = meta.get("instance_id")
        data["project"] = meta.get("project")
    tc = getattr(args, "test_cases", None)
    if tc:
        data["test_cases"] = [t.strip() for t in tc.split(",") if t.strip()]
    elif meta:
        data["test_cases"] = meta.get("test_cases", [])
    return data


def _extract_clear_coverage(args, r) -> dict:
    from .config import INSTANCE_INFO_FILE

    data: dict = {
        "status": "cleared" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
    }
    meta = _read_json(Path(args.work_dir) / INSTANCE_INFO_FILE)
    if meta:
        data["instance_id"] = meta.get("instance_id")
    return data


def _extract_get_coverage(args, r) -> dict:
    from .config import COVERAGE_OUTPUT_FILE

    out_path = (
        Path(args.output) if getattr(args, "output", None)
        else Path(args.work_dir) / COVERAGE_OUTPUT_FILE
    )
    data: dict = {
        "status": "SUCCESS" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
    }
    if r.returncode == 0:
        cov = _read_json(out_path)
        if cov:
            data["coverage"] = cov
    return data


def _extract_get_test_coverage(args, r) -> dict:
    from .config import COVERAGE_OUTPUT_FILE

    out_path = (
        Path(args.output) if getattr(args, "output", None)
        else Path(args.work_dir) / COVERAGE_OUTPUT_FILE
    )
    data: dict = {"exit_code": r.returncode}
    combined = (r.stdout or "") + (r.stderr or "")
    if "[get-test-coverage] Test exited with code" in combined:
        data["test_status"] = "FAIL"
    elif "Test: PASS" in combined:
        data["test_status"] = "PASS"
    else:
        data["test_status"] = "UNKNOWN"
    cov = _read_json(out_path)
    if cov:
        data["status"] = "SUCCESS"
        data["coverage"] = cov
    else:
        data["status"] = "FAILED" if r.returncode != 0 else "NO_COVERAGE_DATA"
    return data


_EXTRACTORS: dict[str, callable] = {
    "init":              _extract_init,
    "checkout":          _extract_checkout,
    "compile":           _extract_compile,
    "test":              _extract_test,
    "clear-coverage":    _extract_clear_coverage,
    "get-coverage":      _extract_get_coverage,
    "get-test-coverage": _extract_get_test_coverage,
}


def _generic_extract(_args, r) -> dict:
    """Fallback for unknown / newly-added commands."""
    return {
        "status": "SUCCESS" if r.returncode == 0 else "FAILED",
        "exit_code": r.returncode,
        "stdout": r.stdout,
        "stderr": r.stderr,
    }


# ── Error helpers ────────────────────────────────────────────────────────────

_ERROR_PATTERNS = [
    ("not running",              "CONTAINER_NOT_RUNNING"),
    ("metadata file not found",  "METADATA_NOT_FOUND"),
    ("instance_info",            "METADATA_NOT_FOUND"),
    ("instance_id",              "INSTANCE_NOT_FOUND"),
    ("coverage build directory", "COVERAGE_BUILD_MISSING"),
    ("base image",               "BASE_IMAGE_MISSING"),
]


def _classify_error(msg: str) -> str:
    low = msg.lower()
    for pattern, code in _ERROR_PATTERNS:
        if pattern in low:
            return code
    return "COMMAND_FAILED"


def _find_hint(text: str) -> str | None:
    if not text:
        return None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("Run ", "Re-run ", "Use ", "Did you run")):
            return s
    return None


# ── Main entry point ─────────────────────────────────────────────────────────

def run_json_mode(argv: list[str]) -> None:
    """Execute a comp-bench command and print a JSON envelope to stdout.

    Called from ``cli.main()`` when ``--format json`` is detected.
    *argv* has already had ``--format json`` stripped.

    Action-command subprocess output is forwarded to **stderr** so that
    stdout contains only the JSON envelope.
    """
    t0 = time.time()

    # Detect command name (first positional arg) for routing.
    command: str | None = None
    for a in argv:
        if not a.startswith("-"):
            command = a
            break

    # ── Direct-import path (data commands) ────────────────────────────────
    if command in _DIRECT_HANDLERS:
        from .cli import _build_parser

        try:
            args = _build_parser().parse_args(argv)
        except SystemExit as exc:
            if exc.code == 0:               # --help
                sys.exit(0)
            _emit(_envelope(
                command or "unknown",
                error=_error("INVALID_ARGS", "Invalid arguments. See stderr for details."),
                duration_s=time.time() - t0,
            ))
            sys.exit(2)

        try:
            data = _DIRECT_HANDLERS[command](args)
            _emit(_envelope(command, data=data, duration_s=time.time() - t0))
        except SystemExit as exc:
            msg = str(exc) if str(exc) else "Command failed"
            _emit(_envelope(
                command,
                error=_error(_classify_error(msg), msg, _find_hint(msg)),
                duration_s=time.time() - t0,
            ))
            sys.exit(1)
        except Exception as exc:
            _emit(_envelope(
                command,
                error=_error("INTERNAL_ERROR", str(exc)),
                duration_s=time.time() - t0,
            ))
            sys.exit(1)
        return

    # ── Subprocess path (action commands + unknown) ───────────────────────
    from .cli import _build_parser

    # Parse args locally (for extractor access to work_dir, project, etc.)
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            sys.exit(0)
        # Run as subprocess anyway so the user sees the real argparse error.
        result = _run_cli(argv)
        stderr_text = result.stderr.strip()
        _emit(_envelope(
            command or "unknown",
            error=_error("INVALID_ARGS", stderr_text or "Invalid arguments.",
                         _find_hint(stderr_text)),
            duration_s=time.time() - t0,
        ))
        sys.exit(2)

    command = args.command
    result = _run_cli(argv)

    # Forward subprocess output to stderr for human visibility.
    if result.stdout:
        print(result.stdout, file=sys.stderr, end="")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")

    extractor = _EXTRACTORS.get(command, _generic_extract)
    data = extractor(args, result)

    if result.returncode != 0:
        err = _error(
            f"{command.upper().replace('-', '_')}_FAILED",
            f"Command '{command}' failed with exit code {result.returncode}",
            _find_hint((result.stderr or "") + (result.stdout or "")),
        )
        _emit(_envelope(command, data=data, error=err, duration_s=time.time() - t0))
        sys.exit(result.returncode)
    else:
        _emit(_envelope(command, data=data, duration_s=time.time() - t0))


def _emit(obj: dict) -> None:
    """Print a JSON object to stdout."""
    print(json.dumps(obj, indent=2, ensure_ascii=False))
