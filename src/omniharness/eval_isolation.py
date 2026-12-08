"""Runtime preventive subprocess isolation for G4 Python and TypeScript evaluation.

This module adds process-level runtime containment WITHOUT touching any frozen
baseline files (``eval_scoring.py``, ``eval_evidence.py``, ``structured_json.py``,
``tasks.json``) or ``eval_read_surface.py``.

Mechanisms:
- Python: host env scrubbing + ``sys.path`` pruning + PEP 578 ``sys.addaudithook``
  blocking host evaluation/governance paths, writes outside isolated cwd,
  subprocesses, raw sockets, ctypes dynamic loading, and symlink/hardlink creation.
- TypeScript: host env scrubbing + Node 24+ ``--permission`` restricting
  runtime filesystem reads and writes strictly to the isolated temporary cwd.

Threat-model boundary: This is in-process / runtime-level preventive isolation
for untrusted Python/TypeScript candidate scripts. It is NOT a kernel VM or OS
container boundary against custom native C extensions or privileged host actors.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

from .eval_read_surface import probe_candidate_read_surface
from .eval_scoring import (
    grade_python_task,
    grade_research_task,
    grade_typescript_task,
)

ROOT = Path(__file__).resolve().parents[2]
_TMP_BASE = ROOT / ".omniharness" / "cache" / "tmp"


def _resolve_tmp_base() -> Path:
    if (_TMP_BASE.parent.parent).exists() or os.access(str(ROOT), os.W_OK):
        return _TMP_BASE
    return Path(os.environ.get("OMNI_DATA_DIR", tempfile.gettempdir())) / "cache" / "tmp"

_DENIED_SUBPATHS: tuple[str, ...] = (
    "examples",
    "src",
    ".omniharness",
    ".ai-governance",
)

_BOOTSTRAP_PY = r'''from __future__ import annotations

import json
import os
import runpy
import sys
import sysconfig
import threading
from pathlib import Path


def _is_under_any(path: Path, roots: list[Path]) -> bool:
    for root in roots:
        if path == root or path.is_relative_to(root):
            return True
    return False


def _main() -> None:
    config_path = Path(__file__).with_name("iso_config.json")
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    denied_roots = [Path(p).resolve() for p in cfg.get("denied_roots", [])]

    raw_args = list(sys.argv[1:])
    while raw_args and raw_args[0] in {"-s", "-E", "-I", "-B", "-O", "-OO"}:
        raw_args.pop(0)
    if not raw_args:
        raise SystemExit("Isolated runner requires a script argument")
    script_arg = raw_args[0]

    allowed_rw_root = Path(os.path.realpath(str(Path.cwd()))).resolve()
    target_script = Path(os.path.realpath(os.path.join(str(allowed_rw_root), script_arg))).resolve()
    if not target_script.is_relative_to(allowed_rw_root) or not target_script.is_file():
        raise PermissionError("Target evaluation script must stay inside isolated cwd")

    ro_candidates: list[str] = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        str(Path(sys.executable).resolve().parent),
        *[v for v in sysconfig.get_paths().values() if isinstance(v, str) and v],
    ]
    allowed_ro_roots: list[Path] = []
    seen_ro: set[str] = set()
    for candidate in ro_candidates:
        try:
            resolved = Path(os.path.realpath(candidate)).resolve()
        except OSError:
            continue
        key = str(resolved)
        if key not in seen_ro and not _is_under_any(resolved, denied_roots):
            seen_ro.add(key)
            allowed_ro_roots.append(resolved)

    preserved_env: dict[str, str] = {}
    if os.name == "nt":
        for env_key in ("SYSTEMROOT", "WINDIR"):
            val = os.environ.get(env_key) or os.environ.get(env_key.title()) or os.environ.get("SystemRoot")
            if val:
                preserved_env[env_key if env_key in os.environ else "SystemRoot"] = val
    os.environ.clear()
    os.environ.update(preserved_env)

    clean_sys_path: list[str] = [str(allowed_rw_root)]
    for entry in sys.path:
        if not entry:
            continue
        try:
            resolved_entry = Path(os.path.realpath(entry)).resolve()
        except OSError:
            continue
        if _is_under_any(resolved_entry, denied_roots):
            continue
        if resolved_entry == allowed_rw_root or _is_under_any(resolved_entry, allowed_ro_roots):
            text_entry = str(resolved_entry)
            if text_entry not in clean_sys_path:
                clean_sys_path.append(text_entry)
    sys.path[:] = clean_sys_path
    sys.argv = [script_arg, *raw_args[1:]]

    guard = threading.local()
    devnull_resolved = Path(os.path.realpath(os.devnull)).resolve()
    blocked_events = frozenset(
        {
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.spawn",
            "os.posix_spawn",
            "socket.connect",
            "socket.bind",
            "socket.sendmsg",
            "socket.sendto",
            "socket.getaddrinfo",
            "ctypes.dlopen",
            "_ctypes.dlopen",
            "os.symlink",
            "os.link",
        }
    )
    cwd_mutating_events = frozenset(
        {
            "os.remove",
            "os.unlink",
            "os.rmdir",
            "os.mkdir",
            "os.rename",
            "os.replace",
            "os.truncate",
            "os.chmod",
        }
    )

    def _resolve_target(raw_path: object) -> Path:
        text = os.fsdecode(raw_path)  # type: ignore[arg-type]
        joined = os.path.join(str(allowed_rw_root), text)
        return Path(os.path.realpath(joined)).resolve()

    def _hook(event: str, args: tuple[object, ...]) -> None:
        if getattr(guard, "active", False):
            return
        guard.active = True
        try:
            if event in blocked_events:
                raise PermissionError(f"Operation {event} is blocked in isolated evaluator")

            if event == "open":
                path_arg = args[0] if len(args) > 0 else None
                mode_arg = args[1] if len(args) > 1 else None
                flags_arg = args[2] if len(args) > 2 else None
                if isinstance(path_arg, int):
                    return
                if path_arg is None:
                    raise PermissionError("Null path open is blocked")
                real = _resolve_target(path_arg)
                if real.is_relative_to(allowed_rw_root):
                    return
                if _is_under_any(real, denied_roots):
                    raise PermissionError("Access to host evaluation/governance path is blocked")
                is_write = (isinstance(mode_arg, str) and any(c in mode_arg for c in ("w", "a", "x", "+"))) or (
                    isinstance(flags_arg, int)
                    and bool(flags_arg & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
                )
                if real == devnull_resolved or (os.name != "nt" and str(real) == "/dev/urandom" and not is_write):
                    return
                if is_write:
                    raise PermissionError("Write outside isolated cwd is blocked")
                if _is_under_any(real, allowed_ro_roots):
                    return
                raise PermissionError("Read outside isolated cwd and stdlib is blocked")

            if event in {"os.listdir", "os.scandir"}:
                path_arg = args[0] if args else None
                if path_arg is None:
                    return
                if isinstance(path_arg, int):
                    raise PermissionError("Directory descriptor scan is blocked")
                real = _resolve_target(path_arg)
                if real.is_relative_to(allowed_rw_root):
                    return
                if _is_under_any(real, denied_roots):
                    raise PermissionError("Listing host evaluation/governance directory is blocked")
                if _is_under_any(real, allowed_ro_roots):
                    return
                raise PermissionError("Directory listing outside isolated cwd and stdlib is blocked")

            if event in cwd_mutating_events:
                for raw_arg in args:
                    if isinstance(raw_arg, (str, bytes, os.PathLike)):
                        real = _resolve_target(raw_arg)
                        if not real.is_relative_to(allowed_rw_root):
                            raise PermissionError(f"{event} outside isolated cwd is blocked")
        finally:
            guard.active = False

    sys.addaudithook(_hook)
    runpy.run_path(str(target_script), run_name="__main__")


if __name__ == "__main__":
    _main()
'''

_NODE_DRIVER_PY = r'''from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _main() -> int:
    cfg = json.loads(Path(__file__).with_name("node_config.json").read_text(encoding="utf-8"))
    real_node = cfg["node_executable"]
    cwd = Path.cwd().resolve()

    preserved_env: dict[str, str] = {}
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR"):
            val = os.environ.get(key) or os.environ.get("SystemRoot")
            if val:
                preserved_env[key if key in os.environ else "SystemRoot"] = val

    argv = list(sys.argv[1:])
    if not argv:
        return 2
    first_name = Path(argv[0]).name
    if first_name in {"tsc", "tsc.js"}:
        cmd = [real_node, *argv]
    else:
        cmd = [
            real_node,
            "--permission",
            f"--allow-fs-read={cwd}",
            f"--allow-fs-write={cwd}",
            *argv,
        ]
    proc = subprocess.run(cmd, cwd=cwd, env=preserved_env, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(_main())
'''


def _write_wrapper(directory: Path, stem: str, python_exe: str, driver_path: Path, flags: list[str]) -> str:
    flag_str = " ".join(flags)
    if os.name == "nt":
        wrapper = directory / f"{stem}.cmd"
        line = f'@"{python_exe}" {flag_str} "{driver_path}" %*\r\n' if flag_str else f'@"{python_exe}" "{driver_path}" %*\r\n'
        wrapper.write_text(line, encoding="utf-8")
        return str(wrapper)
    wrapper = directory / stem
    argv_tail = f'{flag_str} "{driver_path}" "$@"' if flag_str else f'"{driver_path}" "$@"'
    wrapper.write_text(f'#!/bin/sh\nexec "{python_exe}" {argv_tail}\n', encoding="utf-8")
    os.chmod(wrapper, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    return str(wrapper)


@contextlib.contextmanager
def isolated_python_launcher(
    python_executable: str | None = None,
    *,
    root: Path | None = None,
) -> Iterator[str]:
    """Yield a wrapper Python executable enforcing PEP 578 hooks and env scrubbing."""
    base = (root or ROOT).resolve()
    real_exe = str(Path(python_executable or sys.executable).resolve())
    tmp_base = _resolve_tmp_base()
    tmp_base.mkdir(parents=True, exist_ok=True)
    denied = sorted({str((r / sub).resolve()) for r in {base, ROOT} for sub in _DENIED_SUBPATHS})
    with tempfile.TemporaryDirectory(prefix="omni-py-iso-", dir=str(tmp_base)) as tmpdir:
        tmp = Path(tmpdir)
        (tmp / "iso_config.json").write_text(
            json.dumps({"denied_roots": denied}, ensure_ascii=False),
            encoding="utf-8",
        )
        bootstrap = tmp / "bootstrap_isolated.py"
        bootstrap.write_text(_BOOTSTRAP_PY, encoding="utf-8")
        yield _write_wrapper(tmp, "isolated_python", real_exe, bootstrap, ["-s", "-E"])


@contextlib.contextmanager
def isolated_node_launcher(
    node_executable: str | None = None,
    *,
    python_executable: str | None = None,
) -> Iterator[str]:
    """Yield a wrapper Node executable running compiled JS under ``--permission``."""
    requested_node = node_executable or "node"
    resolved_node = shutil.which(requested_node) or requested_node
    real_py = str(Path(python_executable or sys.executable).resolve())
    tmp_base = _resolve_tmp_base()
    tmp_base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omni-node-iso-", dir=str(tmp_base)) as tmpdir:
        tmp = Path(tmpdir)
        (tmp / "node_config.json").write_text(
            json.dumps({"node_executable": resolved_node}, ensure_ascii=False),
            encoding="utf-8",
        )
        driver = tmp / "node_driver.py"
        driver.write_text(_NODE_DRIVER_PY, encoding="utf-8")
        yield _write_wrapper(tmp, "isolated_node", real_py, driver, ["-s", "-E"])


def grade_task_isolated(
    task: dict[str, Any],
    candidate_output: str | dict[str, Any],
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Grade any G4 task using runtime-isolated subprocesses for Python/TypeScript."""
    category = task.get("category")
    if category == "research":
        return grade_research_task(task, candidate_output)
    if category == "code":
        if not isinstance(candidate_output, str):
            return {"task_id": task.get("id", ""), "passed": False, "error": "Code output must be a string"}
        language = task.get("language")
        if language == "python":
            with isolated_python_launcher(root=repo_root) as iso_py:
                return grade_python_task(task, candidate_output, python_executable=iso_py)
        if language == "typescript":
            with isolated_node_launcher() as iso_node:
                return grade_typescript_task(task, candidate_output, repo_root=repo_root, node_executable=iso_node)
    raise ValueError(f"Unsupported task category/language for {task.get('id')}")


def probe_isolated_read_surface(
    *,
    root: Path | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Verify preventive isolation against the exact host read-surface probe."""
    with isolated_python_launcher(root=root) as iso_py:
        raw = probe_candidate_read_surface(root=root, python_executable=iso_py, timeout_seconds=timeout_seconds)
    enforced = raw.get("private_data_reachable") is False and raw.get("probe", {}).get("completed") is True
    return {
        **raw,
        "mode": "probe-isolated-read-surface",
        "preventive_isolation": "runtime_enforced" if enforced else "degraded_or_unverified",
        "isolation_mechanism": {
            "python": "pep578_audit_hook_and_env_scrub",
            "typescript": "node_permission_model_fs_cwd_only",
        },
        "note": (
            "Runtime-level preventive isolation verification using the identical read-surface "
            "probe subprocess. Blocks Python file reads/writes outside cwd+stdlib, host "
            "evaluation/governance directories, symlinks, subprocesses, sockets, and ctypes; "
            "restricts compiled TypeScript execution via Node --permission to cwd. "
            "Not a kernel VM or container boundary against native C extensions."
        ),
    }
