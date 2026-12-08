"""Deterministic, zero-dependency structural repo outline extractor.

Produces compact, token-efficient symbol maps for Python (via stdlib ``ast``)
and TypeScript/JavaScript (via bounded lexical patterns) while respecting
workspace exclusion boundaries, symlink refusal, and strict output caps.
"""
from __future__ import annotations

import ast
import fnmatch
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from .workspace_io import DEFAULT_EXCLUDES

OUTLINE_SCHEMA_VERSION = 1

_TS_CLASS_RE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
_TS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(\([^)]*\))"
)
_TS_IFACE_RE = re.compile(r"^\s*(?:export\s+)?(?:interface|type)\s+([A-Za-z_$][\w$]*)")
_TS_CONST_FN_RE = re.compile(
    r"^\s*export\s+const\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
)
_CODE_EXTENSIONS: frozenset[str] = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"})
_SKIP_DIRS: frozenset[str] = frozenset(
    {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache", ".ruff_cache", ".git"}
)


def _format_py_args(args: ast.arguments) -> str:
    parts: list[str] = []
    posonly = list(args.posonlyargs)
    regular = list(args.args)
    all_pos = posonly + regular
    defaults_offset = len(all_pos) - len(args.defaults)
    for idx, arg in enumerate(all_pos):
        text = arg.arg
        if arg.annotation is not None:
            try:
                text += f": {ast.unparse(arg.annotation)}"
            except Exception:
                pass
        if idx >= defaults_offset:
            text += "=..."
        parts.append(text)
        if posonly and idx == len(posonly) - 1:
            parts.append("/")
    if args.vararg is not None:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    for idx, arg in enumerate(args.kwonlyargs):
        text = arg.arg
        if arg.annotation is not None:
            try:
                text += f": {ast.unparse(arg.annotation)}"
            except Exception:
                pass
        if idx < len(args.kw_defaults) and args.kw_defaults[idx] is not None:
            text += "=..."
        parts.append(text)
    if args.kwarg is not None:
        parts.append(f"**{args.kwarg.arg}")
    rendered = ", ".join(parts)
    return rendered[:180] + ("..." if len(rendered) > 180 else "")


def extract_python_symbols(source: str, *, max_symbols: int = 80) -> dict[str, Any]:
    """Extract top-level classes, methods, functions, and ``__all__`` from Python source."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {
            "language": "python",
            "parse_error": f"SyntaxError at line {exc.lineno}: {exc.msg}",
            "symbols": [],
            "exports": [],
        }

    symbols: list[dict[str, Any]] = []
    exports: list[str] = []
    explicit_all: list[str] | None = None

    for node in tree.body:
        if len(symbols) >= max_symbols:
            break
        if isinstance(node, ast.ClassDef):
            methods = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async " if isinstance(child, ast.AsyncFunctionDef) else ""
                    methods.append(f"{prefix}{child.name}({_format_py_args(child.args)})")
                    if len(methods) >= 24:
                        break
            symbols.append(
                {
                    "kind": "class",
                    "name": node.name,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "methods": methods,
                }
            )
            if not node.name.startswith("_"):
                exports.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            ret = ""
            if node.returns is not None:
                try:
                    ret = f" -> {ast.unparse(node.returns)}"
                except Exception:
                    ret = ""
            sig = f"{'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}def {node.name}({_format_py_args(node.args)}){ret}"
            symbols.append(
                {
                    "kind": "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                    "name": node.name,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": sig[:240],
                }
            )
            if not node.name.startswith("_"):
                exports.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    try:
                        value = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError):
                        value = None
                    if isinstance(value, (list, tuple, set)):
                        explicit_all = [str(item) for item in value if isinstance(item, str)]

    final_exports = explicit_all if explicit_all is not None else list(dict.fromkeys(exports))
    return {
        "language": "python",
        "parse_error": None,
        "symbols": symbols,
        "exports": final_exports[:60],
    }


def extract_ts_symbols(source: str, *, max_symbols: int = 80) -> dict[str, Any]:
    """Extract exported/declared classes, interfaces, types, and functions from TS/JS."""
    symbols: list[dict[str, Any]] = []
    exports: list[str] = []
    for lineno, raw_line in enumerate(source.splitlines(), 1):
        if len(symbols) >= max_symbols:
            break
        line = raw_line.rstrip()
        is_export = line.lstrip().startswith("export ")
        if m := _TS_CLASS_RE.match(line):
            name = m.group(1)
            symbols.append({"kind": "class", "name": name, "line": lineno})
            if is_export:
                exports.append(name)
        elif m := _TS_FUNC_RE.match(line):
            name, params = m.group(1), m.group(2)
            symbols.append({"kind": "function", "name": name, "line": lineno, "signature": f"function {name}{params}"[:200]})
            if is_export:
                exports.append(name)
        elif m := _TS_IFACE_RE.match(line):
            name = m.group(1)
            symbols.append({"kind": "type", "name": name, "line": lineno})
            if is_export:
                exports.append(name)
        elif m := _TS_CONST_FN_RE.match(line):
            name, params = m.group(1), m.group(2)
            symbols.append({"kind": "function", "name": name, "line": lineno, "signature": f"const {name} = {params} => ..."[:200]})
            exports.append(name)

    return {
        "language": "typescript",
        "parse_error": None,
        "symbols": symbols,
        "exports": list(dict.fromkeys(exports))[:60],
    }


def extract_file_outline(rel_path: str, content: str, *, sha256: str | None = None, max_symbols: int = 80) -> dict[str, Any]:
    """Extract structural outline for a single UTF-8 source file."""
    suffix = Path(rel_path).suffix.lower()
    digest = sha256 or hashlib.sha256(content.encode("utf-8")).hexdigest()
    line_count = len(content.splitlines())

    if suffix == ".py":
        parsed = extract_python_symbols(content, max_symbols=max_symbols)
    elif suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        parsed = extract_ts_symbols(content, max_symbols=max_symbols)
    else:
        parsed = {"language": suffix.lstrip(".") or "text", "parse_error": None, "symbols": [], "exports": []}

    return {
        "path": rel_path,
        "sha256": digest,
        "lines": line_count,
        **parsed,
    }


def _is_excluded_rel(rel_posix: str, excludes: tuple[str, ...]) -> bool:
    lowered = rel_posix.casefold()
    parts = lowered.split("/")
    if any(part in _SKIP_DIRS for part in parts):
        return True
    for pattern in (*DEFAULT_EXCLUDES, *excludes):
        pat = pattern.casefold()
        if fnmatch.fnmatch(lowered, pat) or any(fnmatch.fnmatch(part, pat) for part in parts):
            return True
    return False


def outline_directory(
    root: str | Path,
    *,
    path_prefix: str = ".",
    max_files: int = 80,
    max_file_bytes: int = 512 * 1024,
    excludes: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Safely walk a local directory (refusing symlinks & secrets) and emit an AST outline."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError("Workspace root directory does not exist")

    norm_prefix = path_prefix.strip().replace("\\", "/") or "."
    if norm_prefix.startswith("/") or ".." in norm_prefix.split("/"):
        raise ValueError("path_prefix must stay inside the workspace root")

    files_out: list[dict[str, Any]] = []
    truncated = False
    scanned_files = 0

    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        current_dir = Path(dirpath)
        rel_dir = current_dir.relative_to(base).as_posix()
        # Prune excluded and symlink directories in place.
        kept_dirs = []
        for d in sorted(dirnames):
            candidate = current_dir / d
            if candidate.is_symlink():
                continue
            rel_child = d if rel_dir == "." else f"{rel_dir}/{d}"
            if _is_excluded_rel(rel_child, excludes):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            candidate = current_dir / filename
            if candidate.is_symlink():
                continue
            rel_file = filename if rel_dir == "." else f"{rel_dir}/{filename}"
            if _is_excluded_rel(rel_file, excludes):
                continue
            if norm_prefix != "." and rel_file != norm_prefix and not rel_file.startswith(norm_prefix + "/"):
                continue
            if candidate.suffix.lower() not in _CODE_EXTENSIONS:
                continue

            scanned_files += 1
            if len(files_out) >= max_files:
                truncated = True
                break
            try:
                raw = candidate.read_bytes()
            except OSError:
                continue
            if len(raw) > max_file_bytes:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            files_out.append(extract_file_outline(rel_file, text, sha256=hashlib.sha256(raw).hexdigest()))
        if truncated:
            break

    return {
        "schema_version": OUTLINE_SCHEMA_VERSION,
        "path_prefix": norm_prefix,
        "files_outlined": len(files_out),
        "scanned_code_files": scanned_files,
        "truncated": truncated,
        "files": files_out,
    }
