import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from archive import archive_transaction
from database import ARCHIVE, DATABASE, PROJECT
from test_storage import test_mode


def snapshot_database(source: Path, target: Path) -> None:
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(target)) as snapshot,
    ):
        original.backup(snapshot)
        if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite обнаружила повреждение в резервной копии")


def create_backup(source: Path, directory: Path) -> Path:
    source = source.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"requests-{timestamp}-{uuid4().hex[:8]}.sqlite3"
    with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        snapshot_database(source, temporary)
        temporary.replace(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def create_bundle(source: Path, archive: Path, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"theater-{timestamp}-{uuid4().hex[:8]}.zip"
    with TemporaryDirectory(dir=directory) as temporary:
        work = Path(temporary)
        active_copy, archive_copy = work / "requests.sqlite3", work / "archive.sqlite3"
        # A reservation on both source files prevents a move between the two snapshots.
        with archive_transaction(source, archive):
            snapshot_database(source, active_copy)
            snapshot_database(archive, archive_copy)
        with ZipFile(work / "bundle.zip", "w", ZIP_DEFLATED) as bundle:
            bundle.write(active_copy, active_copy.name)
            bundle.write(archive_copy, archive_copy.name)
        (work / "bundle.zip").replace(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Создать резервную копию SQLite")
    parser.add_argument("directory", nargs="?", type=Path, default=PROJECT / ("test-backups" if test_mode() else "backups"))
    parser.add_argument("--database", type=Path, help="Скопировать только указанный файл SQLite")
    arguments = parser.parse_args()
    if arguments.database:
        print(create_backup(arguments.database, arguments.directory))
    else:
        print(create_bundle(DATABASE, ARCHIVE, arguments.directory))


if __name__ == "__main__":
    main()
