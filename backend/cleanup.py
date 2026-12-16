from pathlib import Path
import time


def cleanup_old_files(directory: Path, hours: float, skip_names: set[str] | None = None) -> int:
    """Remove un-tracked temporary media files older than `hours`, preserving registry metadata."""
    cutoff = time.time() - hours * 3600
    removed = 0
    protected = {"cloud_downloads.json", *(skip_names or set())}
    if not directory.exists():
        return 0
    for p in directory.iterdir():
        if p.name in protected:
            continue
        if p.is_file() and p.stat().st_mtime < cutoff:
            p.unlink(missing_ok=True)
            removed += 1
    return removed
