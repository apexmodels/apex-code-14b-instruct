"""Validated proposal IO, drafted by ApexCode and hardened during review.

Hashes detect stale source, not tampering with trusted local proposal artifacts.
Apply preflights all files and stages sibling backups. Caught replacement errors
roll back completed writes. This does not provide atomicity across process crashes
or protect against concurrent filesystem mutations.
"""

import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

MAX_BYTES = 2 * 1024 * 1024


def safe_path(root: Path, relative: str) -> Path:
    """Accept canonical relative regular-file paths without symlink components."""
    root = Path(root).resolve(strict=True)
    if not isinstance(relative, str) or not relative or "\0" in relative:
        raise ValueError("Expected a nonempty relative path")
    name = Path(relative)
    if name.is_absolute() or str(name) != relative or ".." in name.parts:
        raise ValueError(f"Unsafe or noncanonical path: {relative}")
    if any(
        p in {".git", ".ssh", ".aws", ".codex"} or p == ".env" or p.startswith(".env.")
        for p in name.parts
    ):
        raise ValueError(f"Protected path: {relative}")
    current = root
    for part in name.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symlink path: {relative}")
        if current.exists() and current != root / name and not current.is_dir():
            raise ValueError(f"Parent is not a directory: {relative}")
    if current.exists() and not current.is_file():
        raise ValueError(f"Expected a regular file: {relative}")
    return current


def snapshot(path: Path) -> str | None:
    if not path.exists():
        return None
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Expected a regular file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_files(
    root: Path, files: object, allowed: list[str], *, symbols=None, originals=None
) -> list[dict]:
    """Validate the entire generated batch before touching source files."""
    if not isinstance(files, list) or not files:
        raise ValueError("Expected a nonempty files array")
    seen = set()
    total = expanded_size = 0
    expanded = []
    for file in files:
        if not isinstance(file, dict) or set(file) != {"path", "content"}:
            raise ValueError("File entries require exactly path and content")
        relative, content = file["path"], file["content"]
        if not isinstance(relative, str) or not isinstance(content, str):
            raise ValueError("File path and content must be strings")
        if relative in seen or relative not in allowed:
            raise ValueError(f"Duplicate or unapproved output path: {relative}")
        seen.add(relative)
        path = safe_path(root, relative)
        for other in seen - {relative}:
            if (
                Path(other) in Path(relative).parents
                or Path(relative) in Path(other).parents
            ):
                raise ValueError(f"Output path conflict: {other} and {relative}")
        total += len(content.encode("utf-8"))
        if total > MAX_BYTES or "\0" in content:
            raise ValueError("Generated content is oversized or contains NULs")
        if symbols and relative in symbols:
            from scripts.apex_symbol_edit import replace_symbol

            content = replace_symbol(originals[relative], symbols[relative], content)
        expanded_size += len(content.encode("utf-8"))
        if expanded_size > MAX_BYTES:
            raise ValueError("Reconstructed files exceed the proposal size budget")
        if path.suffix == ".py":
            compile(content, relative, "exec")
        expanded.append({"path": relative, "content": content})
    return expanded


def apply_proposal(root: Path, proposal: dict) -> list[str]:
    root = Path(root).resolve(strict=True)
    keys = {"version", "root", "model", "task", "changes"}
    if not isinstance(proposal, dict) or set(proposal) != keys:
        raise ValueError("Invalid proposal fields")
    if type(proposal["version"]) is not int or proposal["version"] != 1:
        raise ValueError("Unsupported proposal version")
    if proposal["root"] != str(root):
        raise ValueError("Proposal root mismatch")
    if not all(isinstance(proposal[k], str) and proposal[k] for k in ("model", "task")):
        raise ValueError("Proposal model and task must be nonempty strings")
    changes = proposal["changes"]
    if not isinstance(changes, list) or not changes:
        raise ValueError("Expected nonempty changes")
    for change in changes:
        if not isinstance(change, dict) or set(change) != {
            "path",
            "content",
            "base_sha256",
        }:
            raise ValueError("Invalid change entry")
        base = change["base_sha256"]
        if base is not None and (
            not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{64}", base)
        ):
            raise ValueError("Invalid base hash")
    files = [{"path": c["path"], "content": c["content"]} for c in changes]
    validate_files(root, files, [c["path"] for c in changes])
    for change in changes:
        if snapshot(safe_path(root, change["path"])) != change["base_sha256"]:
            raise ValueError(f"Stale source: {change['path']}; regenerate the proposal")

    staged, backups, applied, created_dirs = [], {}, [], []
    preserve = set()
    try:
        for change in changes:
            path = safe_path(root, change["path"])
            missing = []
            parent = path.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for directory in reversed(missing):
                directory.mkdir()
                created_dirs.append(directory)
            mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
            original = path.read_bytes() if path.exists() else None
            digest = (
                hashlib.sha256(original).hexdigest() if original is not None else None
            )
            if digest != change["base_sha256"]:
                raise ValueError(f"Stale source: {change['path']}")
            backups[change["path"]] = None
            if original is not None:
                backups[change["path"]] = _stage(path, original, mode, ".apex-backup-")
            temporary = _stage(
                path, change["content"].encode("utf-8"), mode, ".apex-new-"
            )
            staged.append((temporary, path, change))
        for _, _, change in staged:
            if snapshot(safe_path(root, change["path"])) != change["base_sha256"]:
                raise ValueError(f"Stale source: {change['path']}")
        for temporary, _, change in staged:
            path = safe_path(root, change["path"])
            if snapshot(path) != change["base_sha256"]:
                raise ValueError(f"Stale source: {change['path']}")
            os.replace(temporary, path)
            applied.append(change)
    except Exception as original_error:
        recovery_errors = []
        for change in reversed(applied):
            backup = backups[change["path"]]
            try:
                path = safe_path(root, change["path"])
                if (
                    snapshot(path)
                    != hashlib.sha256(change["content"].encode("utf-8")).hexdigest()
                ):
                    raise OSError("Source modified concurrently; refusing to overwrite")
                if backup is None:
                    path.unlink()
                else:
                    os.replace(backup, path)
            except Exception as rollback_error:
                if backup is not None:
                    preserve.add(backup)
                recovery_errors.append(
                    f"{change['path']} (backup={backup}): {rollback_error}"
                )
        if recovery_errors:
            raise OSError(
                "Apply failed and rollback needs recovery: "
                + "; ".join(recovery_errors)
            ) from original_error
        raise
    finally:
        for temporary in [s[0] for s in staged] + [
            b for b in backups.values() if b is not None
        ]:
            if temporary not in preserve:
                temporary.unlink(missing_ok=True)
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass  # Successful writes or retained recovery backups keep it nonempty.
    return [c["path"] for c in changes]


def _stage(path: Path, data: bytes, mode: int, prefix: str) -> Path:
    fd, name = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return temporary
