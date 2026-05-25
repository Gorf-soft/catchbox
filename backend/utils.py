"""
CatchBox - Utility Functions
Shared helpers: Windows filename sanitization + FFmpeg availability check.
"""

import os
import re
import logging
from pathlib import Path  # noqa: F401  (legacy import compatibility)

logger = logging.getLogger("catchbox.utils")

# ---------------------------------------------------------------------------
# Windows filename sanitization (strict)
# ---------------------------------------------------------------------------

# Characters forbidden in Windows filenames
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Windows reserved device names (cannot be used as filenames)
_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

MAX_FILENAME_LENGTH = 200


def sanitize_filename(name: str) -> str:
    """
    Strictly sanitize a string for use as a Windows filename.

    - Replaces < > : " / \\ | ? * and control characters with '_'
    - Strips trailing dots and spaces (invalid on Windows)
    - Handles reserved device names (CON, PRN, AUX, NUL, COM1–9, LPT1–9)
    - Truncates to 200 characters
    - Returns 'untitled' if the result is empty
    """
    if not name:
        return "untitled"

    # Replace invalid characters
    sanitized = _INVALID_CHARS.sub("_", name)

    # Strip trailing dots and spaces (Windows silently removes them)
    sanitized = sanitized.rstrip(". ")

    # Strip leading dots and spaces as well (hidden files / edge cases)
    sanitized = sanitized.lstrip(". ")

    # Handle reserved device names
    stem = sanitized.split(".")[0].upper()
    if stem in _RESERVED_NAMES:
        sanitized = f"_{sanitized}"

    # Truncate to max length
    if len(sanitized) > MAX_FILENAME_LENGTH:
        sanitized = sanitized[:MAX_FILENAME_LENGTH]

    # Final safety: if everything was stripped, fallback
    if not sanitized:
        return "untitled"

    return sanitized


def _creation_flags() -> int:
    if os.name == "nt":
        return 0x08000000  # CREATE_NO_WINDOW
    return 0


# ---------------------------------------------------------------------------
# FFmpeg availability check
# ---------------------------------------------------------------------------


def check_ffmpeg(ffmpeg_path: str = "ffmpeg") -> dict:
    """
    Check if FFmpeg is available and return version info.
    Returns dict with 'available' (bool), 'version' (str), 'path' (str).
    Synchronous — intended for startup diagnostics.
    """
    import subprocess
    try:
        result = subprocess.run(
            [ffmpeg_path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
            creationflags=_creation_flags(),
        )
        if result.returncode == 0:
            first_line = result.stdout.split("\n")[0] if result.stdout else ""
            return {"available": True, "version": first_line.strip(), "path": ffmpeg_path}
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"FFmpeg check error: {e}")

    return {"available": False, "version": "", "path": ffmpeg_path}
