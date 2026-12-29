"""Centralized security utilities for path validation and upload limits."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path

import pandas as pd
from fastapi import UploadFile

from lizystudio.api.errors import FileInvalidError, PathNotFoundError

# Maximum upload size: 100 MB
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

# Default DataFrame memory limit: 2 GB
_DEFAULT_MAX_DF_MEMORY = 2 * 1024 * 1024 * 1024


def get_max_df_memory() -> int:
    """Return the maximum allowed DataFrame memory in bytes.

    Configurable via ``LIZYSTUDIO_MAX_DF_MEMORY`` environment variable.
    """
    raw = os.environ.get("LIZYSTUDIO_MAX_DF_MEMORY")
    if raw is not None:
        try:
            value = int(raw)
        except ValueError:
            msg = f"LIZYSTUDIO_MAX_DF_MEMORY must be an integer, got: {raw!r}"
            raise ValueError(msg) from None
        if value <= 0:
            msg = f"LIZYSTUDIO_MAX_DF_MEMORY must be positive, got: {value}"
            raise ValueError(msg)
        return value
    return _DEFAULT_MAX_DF_MEMORY


def check_dataframe_memory(df: pd.DataFrame, max_bytes: int | None = None) -> int:
    """Check if DataFrame memory usage exceeds the limit (H-0038).

    Returns the memory usage in bytes if within limits.
    Raises ``FileInvalidError`` if the limit is exceeded.
    """
    if max_bytes is None:
        max_bytes = get_max_df_memory()
    mem = int(df.memory_usage(deep=True).sum())
    if mem > max_bytes:
        mem_mb = mem / (1024 * 1024)
        limit_mb = max_bytes / (1024 * 1024)
        raise FileInvalidError(
            f"DataFrame memory usage ({mem_mb:.1f} MB) "
            f"exceeds limit ({limit_mb:.1f} MB). "
            f"Set LIZYSTUDIO_MAX_DF_MEMORY to increase."
        )
    return mem


# Allowed root for file browser and data paths (configurable via env)
ALLOWED_FILES_ROOT = Path(
    os.environ.get("LIZYSTUDIO_FILES_ROOT", str(Path.home()))
).resolve()


def validate_path_within(path: Path, allowed_root: Path) -> Path:
    """Resolve *path* and assert it is within *allowed_root*.

    Raises ``ValueError`` if the resolved path escapes the root.

    Issue #155: uses ``Path.is_relative_to`` (Python 3.9+) instead of
    case-sensitive string prefix comparison. On case-insensitive
    filesystems (HFS+/APFS on macOS, NTFS on Windows), ``Path.resolve``
    preserves the caller-supplied case, so ``startswith`` produced
    false negatives for legitimate mixed-case paths. Path semantics
    also correctly reject prefix-similar siblings (``/root2`` vs
    ``/root``) without relying on an ``os.sep`` suffix hack.
    """
    resolved = path.resolve()
    root = allowed_root.resolve()
    if not resolved.is_relative_to(root):
        msg = f"Path {resolved} is outside allowed root {root}"
        raise ValueError(msg)
    return resolved


def resolve_user_path(path: Path) -> Path:
    """Resolve a user path and enforce the configured root and hidden-name policy."""
    root = ALLOWED_FILES_ROOT.resolve()
    displayed_root = (
        str(root).encode("utf-8", errors="backslashreplace").decode("utf-8")
    )
    outside = (
        f"Choose a path within allowed root {displayed_root} (LIZYSTUDIO_FILES_ROOT)."
    )
    try:
        # Strict resolution reports loops and filesystem errors. Missing
        # destinations are valid for exports, so resolve those non-strictly.
        try:
            resolved = Path(os.path.realpath(path, strict=True))
        except FileNotFoundError:
            resolved = Path(os.path.realpath(path))
            # A missing component followed by ".." can expose another
            # symlink. Ensure the resulting path has no resolution error.
            with suppress(FileNotFoundError):
                resolved = Path(os.path.realpath(resolved, strict=True))
    except (OSError, RuntimeError, ValueError):
        raise PathNotFoundError(outside) from None
    if not resolved.is_relative_to(root):
        raise PathNotFoundError(outside)
    if any(part.startswith(".") for part in resolved.relative_to(root).parts):
        raise PathNotFoundError(
            "Hidden files and folders are not allowed. Choose a visible path "
            "or configure LIZYSTUDIO_FILES_ROOT."
        )
    return resolved


def validate_static_path(path: Path, static_dir: Path) -> Path | None:
    """Resolve *path* and return it if it is a file within *static_dir*.

    Returns ``None`` if the path escapes the directory or does not exist.
    Uses ``Path.is_relative_to`` for the same reason as
    :func:`validate_path_within` (Issue #155).
    """
    resolved = path.resolve()
    root = static_dir.resolve()
    if not resolved.is_relative_to(root):
        return None
    if not resolved.is_file():
        return None
    return resolved


async def read_upload_checked(
    file: UploadFile, max_bytes: int = MAX_UPLOAD_BYTES
) -> bytes:
    """Read an uploaded file with a size limit.

    Raises ``ValueError`` if the file exceeds *max_bytes*.
    """
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        mb = max_bytes // (1024 * 1024)
        msg = f"File exceeds {mb} MB limit"
        raise ValueError(msg)
    return content
