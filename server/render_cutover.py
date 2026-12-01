"""Prepare the disk-backed SQLite archive before starting PostgreSQL on Render."""

import os
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time


def verified_backup(source: Path, target: Path) -> None:
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=".abarpay-backup-")
    os.close(descriptor)
    temporary = Path(name)
    try:
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(temporary)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise RuntimeError("SQLite backup integrity check failed")
                if copy.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("SQLite backup has foreign key violations")
        if temporary.stat().st_size == 0:
            raise RuntimeError("SQLite backup is empty")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    source = Path(os.environ["ABARPAY_DB"]).resolve()
    staff = Path(os.environ["ABARPAY_PLATFORM_DB"]).resolve()
    if source == staff or not source.is_file():
        raise RuntimeError("Expected the legacy SQLite database and a separate staff path")
    archive = source.parent / "abarpay-pre-postgres.db"
    if archive in {source, staff}:
        raise RuntimeError("Archive path must be separate from both active paths")
    if not archive.exists():
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as db:
            pending = db.execute(
                """SELECT count(*) FROM sales
                   WHERE payment_method = 'pey' AND status = 'pending'
                     AND (expires_at IS NULL OR expires_at > ?)""", (time.time(),),
            ).fetchone()[0]
        if pending:
            raise RuntimeError("Reconcile active SQLite CoDi QR codes before cutover")
        verified_backup(source, archive)
    if not staff.exists():
        staff.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        verified_backup(archive, staff)
    print("Legacy SQLite archive verified and staff database available", flush=True)


if __name__ == "__main__":
    main()
