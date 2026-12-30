"""Retention policy for generated market-report artifacts."""
import time
from pathlib import Path

REPORTS_DIR = Path("reports")
RETENTION_SECONDS = 24 * 60 * 60


def cleanup_expired_reports(now=None, reports_dir=REPORTS_DIR):
    """Delete report artifacts older than 24h, preserving durable bot state."""
    now = time.time() if now is None else float(now)
    removed = []
    if not reports_dir.exists():
        return removed

    for path in reports_dir.rglob("*"):
        if not path.is_file():
            continue
        name = path.name.lower()
        # These files are operational state/journals, not disposable reports.
        if name.endswith("_state.json") or name.endswith("_journal.json"):
            continue
        if name in {"scan_state.json", "bot_commands_state.json"}:
            continue
        try:
            if now - path.stat().st_mtime > RETENTION_SECONDS:
                path.unlink()
                removed.append(str(path))
        except FileNotFoundError:
            continue
    return removed
