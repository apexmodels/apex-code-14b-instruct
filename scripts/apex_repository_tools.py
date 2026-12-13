"""Bounded read-only source tools, based on ApexCode drafts reviewed locally."""

import ast
import hashlib
import os
from pathlib import Path

from scripts.apex_implementation_io import safe_path, snapshot
from scripts.apex_tool_protocol import validate_action

SKIP_DIRS = {"node_modules", "venv", "env", "__pycache__", "scratch", "build", "dist"}
PROTECTED = {".git", ".ssh", ".aws", ".codex"}
BINARY = {
    ".gguf",
    ".safetensors",
    ".bin",
    ".pt",
    ".png",
    ".jpg",
    ".zip",
    ".sqlite",
    ".db",
    ".pdf",
    ".vsix",
}
MAX_FILE_BYTES = 256 * 1024


def repository_file(root: Path, relative: str, allowed: set[str]) -> tuple[str, str]:
    if relative not in allowed:
        raise ValueError(f"File is outside the permitted manifest: {relative}")
    path = safe_path(root, relative)
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        raise ValueError(f"File is oversized or binary: {relative}")
    text = data.decode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if snapshot(safe_path(root, relative)) != digest:
        raise ValueError(f"Source changed during read: {relative}")
    return text, digest


class RepositoryTools:
    def __init__(self, root: Path, scopes: list[str], max_files=2000):
        self.root = Path(root).resolve(strict=True)
        if not isinstance(scopes, list) or len(set(scopes)) != len(scopes):
            raise ValueError("Provide unique, explicit repository scopes")
        if type(max_files) is not int or not 1 <= max_files <= 2000:
            raise ValueError("Invalid manifest file budget")
        manifest = set()
        entries = 0
        for scope in scopes:
            path = self._scope(scope)
            if not path.exists():
                raise ValueError(f"Missing scope: {scope}")
            if path.is_file():
                if path.suffix.lower() in BINARY:
                    raise ValueError(f"Binary scope: {scope}")
                manifest.add(str(path.relative_to(self.root)))
            else:
                for directory, dirs, files in os.walk(path, followlinks=False):
                    entries += len(dirs) + len(files)
                    if entries > 10000:
                        raise ValueError("Repository entry budget exceeded")
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if d not in SKIP_DIRS
                        and not d.startswith(".")
                        and not (Path(directory) / d).is_symlink()
                    )
                    for name in sorted(files):
                        source = Path(directory) / name
                        if (
                            name.startswith(".")
                            or source.is_symlink()
                            or source.suffix.lower() in BINARY
                        ):
                            continue
                        relative = str(source.relative_to(self.root))
                        safe_path(self.root, relative)
                        manifest.add(relative)
                        if len(manifest) > max_files:
                            raise ValueError("Repository file budget exceeded")
            if len(manifest) > max_files:
                raise ValueError("Repository file budget exceeded")
        self.paths = tuple(sorted(manifest))
        self._allowed = set(self.paths)

    def _scope(self, relative):
        if not isinstance(relative, str) or not relative or "\0" in relative:
            raise ValueError("Invalid scope")
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or str(path) != relative:
            raise ValueError("Scope must be canonical and relative")
        current = self.root
        for part in path.parts:
            if part in PROTECTED or part == ".env" or part.startswith(".env."):
                raise ValueError(f"Protected scope: {relative}")
            current /= part
            if current.is_symlink():
                raise ValueError(f"Symlink scope: {relative}")
        if current.exists() and not (current.is_file() or current.is_dir()):
            raise ValueError("Scope is not a regular file or directory")
        return current

    def dispatch(self, request: dict) -> dict:
        request = validate_action(request)
        tool, args = request["action"]["tool"], request["action"]["arguments"]
        selected = (
            [args["path"]]
            if tool == "read_file"
            else args.get("paths") or list(self.paths)
        )
        if tool not in {"read_file", "search_code", "inspect_symbols"}:
            raise ValueError("Only read-only tools can be dispatched")
        sources, data, total, truncated = [], [], 0, False
        for name in selected:
            text, digest = repository_file(self.root, name, self._allowed)
            total += len(text.encode("utf-8"))
            if total > 8 * 1024 * 1024:
                raise ValueError("Tool read byte budget exceeded")
            sources.append({"path": name, "sha256": digest})
            lines = text.splitlines()
            if tool == "read_file":
                start, count = args["start"], args["count"]
                chosen = lines[start - 1 : start - 1 + count]
                clipped = any(len(line) > 1000 for line in chosen)
                data = {
                    "path": name,
                    "total_lines": len(lines),
                    "lines": [
                        {"line": start + i, "text": line[:1000]}
                        for i, line in enumerate(chosen)
                    ],
                }
                truncated = clipped or start - 1 + count < len(lines)
            elif tool == "search_code":
                for number, line in enumerate(lines, 1):
                    if args["query"] in line:
                        if len(data) == args["limit"]:
                            return {"data": data, "sources": sources, "truncated": True}
                        data.append({"path": name, "line": number, "text": line[:1000]})
                        truncated |= len(line) > 1000
            else:
                if Path(name).suffix != ".py":
                    raise ValueError(f"Symbol inspection requires Python: {name}")
                tree = ast.parse(text, filename=name)
                symbols = []
                for node in tree.body:
                    if isinstance(
                        node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                    ):
                        signature = (
                            ast.unparse(node.args)
                            if hasattr(node, "args")
                            else ", ".join(ast.unparse(b) for b in node.bases)
                        )
                        truncated |= len(signature) > 500
                        symbol = {
                            "name": node.name,
                            "kind": type(node).__name__,
                            "line": node.lineno,
                            "signature": signature[:500],
                        }
                        if isinstance(node, ast.ClassDef):
                            symbol["methods"] = [
                                {"name": n.name, "line": n.lineno}
                                for n in node.body
                                if isinstance(
                                    n, (ast.FunctionDef, ast.AsyncFunctionDef)
                                )
                            ]
                        symbols.append(symbol)
                imports = [
                    ast.unparse(n)[:500]
                    for n in tree.body
                    if isinstance(n, (ast.Import, ast.ImportFrom))
                ]
                data.append({"path": name, "symbols": symbols, "imports": imports})
        return {"data": data, "sources": sources, "truncated": truncated}
