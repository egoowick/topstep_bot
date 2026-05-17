import json
import logging
import os
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


def save_state(path: Path, state: dict) -> None:
    """Write state as JSON atomically: write to .tmp then replace.

    Uses os.replace which is atomic on POSIX and best-effort on Windows.
    On serialization error, the existing file is not touched.
    """
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(state, indent=2, sort_keys=True, default=str)
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def load_state(path: Path) -> Optional[dict]:
    """Read state from JSON. Returns None if missing, empty, or malformed."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return None
        return json.loads(text)
    except (json.JSONDecodeError, OSError):
        log.exception(f"Failed to load state from {path}; treating as missing")
        return None
