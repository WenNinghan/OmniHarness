"""Hardened isolated Python calculator for exact arithmetic & research verification.

Two defense-in-depth containment layers:
1. Static AST policy validation before launch (strict module/call allowlist,
   blocking dunder reflection, exec/eval, file/process/network primitives).
2. Subprocess runtime containment on G-drive temporary storage with environment
   scrubbing, ``sys.path`` pruning, PEP 578 ``sys.addaudithook`` blocking host
   filesystem/process/socket/ctypes escape, and strict execution timeout.

Threat-model boundary: Process-level preventive containment for deterministic
Decimal / Fraction / statistics / datetime / JSON calculations. Not a kernel VM.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
_TMP_BASE = ROOT / ".omniharness" / "cache" / "tmp"

ALLOWED_MODULES: frozenset[str] = frozenset(
    {
        "math",
        "decimal",
        "fractions",
        "statistics",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "json",
        "re",
    }
)
FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "input",
        "breakpoint",
        "memoryview",
        "type",
        "object",
    }
)
_DENIED_SUBPATHS: tuple[str, ...] = (
    "examples",
    "src",
    ".omniharness",
    ".ai-governance",
)


def _resolve_tmp_base() -> Path:
    if _TMP_BASE.parent.parent.exists() or os.access(str(ROOT), os.W_OK):
        return _TMP_BASE
    return Path(os.environ.get("OMNI_DATA_DIR", tempfile.gettempdir())) / "cache" / "tmp"


def validate_calc_code(code: str) -> str | None:
    """Validate calculation code statically; return error message or None if allowed."""
    if not isinstance(code, str) or not code.strip():
        return "Calculation code must be a non-empty string."
    if len(code) > 16_384:
        return "Calculation code exceeds 16 KiB limit."
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"SyntaxError at line {exc.lineno}: {exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".", 1)[0]
                if root_mod not in ALLOWED_MODULES:
                    return f"Import of '{alias.name}' is blocked in isolated sandbox_calc."
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                return "Relative imports are blocked in isolated sandbox_calc."
            root_mod = node.module.split(".", 1)[0]
            if root_mod not in ALLOWED_MODULES:
                return f"Import from '{node.module}' is blocked in isolated sandbox_calc."
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                return f"Dunder attribute access '{node.attr}' is blocked in isolated sandbox_calc."
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or (node.id.startswith("__") and node.id.endswith("__")):
                return f"Identifier '{node.id}' is blocked in isolated sandbox_calc."

    return None


_RUNNER_PY = r'''from __future__ import annotations

import ast
import collections
import datetime
import decimal
import fractions
import functools
import itertools
import json
import math
import os
import re
import statistics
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
    cfg = json.loads(Path(__file__).with_name("calc_payload.json").read_text(encoding="utf-8"))
    code = str(cfg["code"])
    variables = cfg.get("variables") or {}
    denied_roots = [Path(p).resolve() for p in cfg.get("denied_roots", [])]
    allowed_rw_root = Path(os.path.realpath(str(Path.cwd()))).resolve()

    ro_candidates = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        str(Path(sys.executable).resolve().parent),
        *[v for v in sysconfig.get_paths().values() if isinstance(v, str) and v],
    ]
    allowed_ro_roots: list[Path] = []
    seen: set[str] = set()
    for item in ro_candidates:
        try:
            resolved = Path(os.path.realpath(item)).resolve()
        except OSError:
            continue
        if str(resolved) not in seen and not _is_under_any(resolved, denied_roots):
            seen.add(str(resolved))
            allowed_ro_roots.append(resolved)

    preserved_env: dict[str, str] = {}
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR"):
            val = os.environ.get(key) or os.environ.get(key.title()) or os.environ.get("SystemRoot")
            if val:
                preserved_env[key if key in os.environ else "SystemRoot"] = val
    os.environ.clear()
    os.environ.update(preserved_env)

    sys.path[:] = [
        p for p in sys.path
        if p and not _is_under_any(Path(os.path.realpath(p)).resolve(), denied_roots)
        and _is_under_any(Path(os.path.realpath(p)).resolve(), allowed_ro_roots)
    ]

    guard = threading.local()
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

    def _hook(event: str, args: tuple[object, ...]) -> None:
        if getattr(guard, "active", False):
            return
        guard.active = True
        try:
            if event in blocked_events:
                raise PermissionError(f"Operation {event} is blocked in sandbox_calc")
            if event == "open":
                path_arg = args[0] if args else None
                mode_arg = args[1] if len(args) > 1 else None
                flags_arg = args[2] if len(args) > 2 else None
                if isinstance(path_arg, int):
                    return
                if path_arg is None:
                    raise PermissionError("Null path open blocked")
                real = Path(os.path.realpath(os.path.join(str(allowed_rw_root), os.fsdecode(path_arg)))).resolve()
                is_write = (isinstance(mode_arg, str) and any(c in mode_arg for c in ("w", "a", "x", "+"))) or (
                    isinstance(flags_arg, int)
                    and bool(flags_arg & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
                )
                if is_write or _is_under_any(real, denied_roots) or not _is_under_any(real, allowed_ro_roots):
                    raise PermissionError("Filesystem access is blocked in sandbox_calc")
        finally:
            guard.active = False

    sys.addaudithook(_hook)

    safe_builtins = {
        "abs": abs,
        "all": all,
        "any": any,
        "bool": bool,
        "dict": dict,
        "divmod": divmod,
        "enumerate": enumerate,
        "filter": filter,
        "float": float,
        "frozenset": frozenset,
        "int": int,
        "isinstance": isinstance,
        "len": len,
        "list": list,
        "map": map,
        "max": max,
        "min": min,
        "pow": pow,
        "range": range,
        "reversed": reversed,
        "round": round,
        "set": set,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "tuple": tuple,
        "zip": zip,
        "ValueError": ValueError,
        "ZeroDivisionError": ZeroDivisionError,
        "KeyError": KeyError,
        "IndexError": IndexError,
        "TypeError": TypeError,
    }
    allowed_mod_map = {
        "math": math,
        "decimal": decimal,
        "fractions": fractions,
        "statistics": statistics,
        "datetime": datetime,
        "collections": collections,
        "itertools": itertools,
        "functools": functools,
        "json": json,
        "re": re,
    }

    def _safe_import(name: str, globals=None, locals=None, fromlist=(), level: int = 0):
        if level != 0:
            raise ImportError("Relative imports are blocked")
        root = name.split(".", 1)[0]
        if root not in allowed_mod_map:
            raise ImportError(f"Module '{name}' is blocked in sandbox_calc")
        return allowed_mod_map[root]

    safe_builtins["__import__"] = _safe_import

    namespace = {
        "__builtins__": safe_builtins,
        "math": math,
        "decimal": decimal,
        "Decimal": decimal.Decimal,
        "ROUND_HALF_UP": decimal.ROUND_HALF_UP,
        "Fraction": fractions.Fraction,
        "statistics": statistics,
        "datetime": datetime,
        "date": datetime.date,
        "timedelta": datetime.timedelta,
        "collections": collections,
        "itertools": itertools,
        "functools": functools,
        "json": json,
        "re": re,
        "data": variables,
    }
    if isinstance(variables, dict):
        for k, v in variables.items():
            if isinstance(k, str) and k.isidentifier() and not k.startswith("_") and k not in namespace:
                namespace[k] = v

    def _json_safe(val: object) -> object:
        if val is None or isinstance(val, (bool, int, float, str)):
            return val
        if isinstance(val, decimal.Decimal):
            return str(val)
        if isinstance(val, fractions.Fraction):
            return {"numerator": val.numerator, "denominator": val.denominator, "float": float(val)}
        if isinstance(val, (datetime.datetime, datetime.date)):
            return val.isoformat()
        if isinstance(val, (list, tuple, set, frozenset)):
            return [_json_safe(x) for x in val]
        if isinstance(val, dict):
            return {str(k): _json_safe(v) for k, v in val.items()}
        return repr(val)

    try:
        tree = ast.parse(code, mode="exec")
        value = None
        if len(tree.body) == 1 and isinstance(tree.body[0], ast.Expr):
            value = eval(compile(ast.Expression(tree.body[0].value), "<sandbox_calc>", "eval"), namespace, namespace)
        else:
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last_expr = tree.body.pop()
                if tree.body:
                    exec(compile(tree, "<sandbox_calc>", "exec"), namespace, namespace)
                value = eval(compile(ast.Expression(last_expr.value), "<sandbox_calc>", "eval"), namespace, namespace)
            else:
                exec(compile(tree, "<sandbox_calc>", "exec"), namespace, namespace)
                value = namespace.get("result")
        payload = {"ok": True, "result": _json_safe(value), "result_type": type(value).__name__}
    except Exception as exc:
        payload = {"ok": False, "error_type": type(exc).__name__, "error": str(exc)[:500]}

    sys.stdout.write(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    _main()
'''


def run_isolated_calc(
    code: str,
    *,
    variables: dict[str, Any] | None = None,
    timeout_seconds: float = 5.0,
    bypass_ast_for_audit_test: bool = False,
) -> dict[str, Any]:
    """Execute deterministic math/data verification inside a PEP 578 isolated subprocess."""
    if not isinstance(timeout_seconds, (int, float)) or not 0.5 <= float(timeout_seconds) <= 15.0:
        return {"ok": False, "error_code": "INVALID_TIMEOUT", "error": "timeout_seconds must be between 0.5 and 15.0"}

    if not bypass_ast_for_audit_test:
        static_err = validate_calc_code(code)
        if static_err is not None:
            return {"ok": False, "error_code": "CALC_POLICY_BLOCKED", "error": static_err}

    if variables is not None:
        try:
            encoded_vars = json.dumps(variables, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            return {"ok": False, "error_code": "INVALID_VARIABLES", "error": "variables must be strict JSON values"}
        if len(encoded_vars) > 256 * 1024:
            return {"ok": False, "error_code": "INVALID_VARIABLES", "error": "variables exceed 256 KiB limit"}

    tmp_base = _resolve_tmp_base()
    tmp_base.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="omni-calc-", dir=str(tmp_base)))
    denied_roots = [str((ROOT / sub).resolve()) for sub in _DENIED_SUBPATHS]

    try:
        runner_path = work_dir / "runner.py"
        payload_path = work_dir / "calc_payload.json"
        runner_path.write_text(_RUNNER_PY, encoding="utf-8")
        payload_path.write_text(
            json.dumps(
                {
                    "code": code,
                    "variables": variables or {},
                    "denied_roots": denied_roots,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        env: dict[str, str] = {}
        if os.name == "nt":
            for key in ("SYSTEMROOT", "WINDIR"):
                val = os.environ.get(key) or os.environ.get(key.title()) or os.environ.get("SystemRoot")
                if val:
                    env[key if key in os.environ else "SystemRoot"] = val

        completed = subprocess.run(
            [sys.executable, "-s", "-E", str(runner_path)],
            cwd=str(work_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=float(timeout_seconds),
        )
        raw_out = (completed.stdout or "").strip()
        if len(raw_out) > 32_768:
            return {"ok": False, "error_code": "OUTPUT_TOO_LARGE", "error": "Calculation output exceeded 32 KiB limit."}
        if not raw_out:
            return {
                "ok": False,
                "error_code": "CALC_RUNTIME_ERROR",
                "error": (completed.stderr or "No output returned by isolated calculator.")[:400],
            }
        parsed = json.loads(raw_out)
        if not isinstance(parsed, dict):
            return {"ok": False, "error_code": "CALC_INVALID_RESPONSE", "error": "Malformed calculator output."}
        return {
            "isolation": "pep578_audit_hook_and_ast_allowlist",
            **parsed,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error_code": "CALC_TIMEOUT", "error": f"Calculation timed out after {timeout_seconds}s."}
    except Exception as exc:
        return {"ok": False, "error_code": "CALC_EXECUTION_ERROR", "error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
