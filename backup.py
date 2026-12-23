import argparse
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from database import DATABASE, PROJECT


def create_backup(source: Path, directory: Path) -> Path:
    source = source.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"requests-{timestamp}-{uuid4().hex[:8]}.sqlite3"
    with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        with (
            closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(temporary)) as snapshot,
        ):
            original.backup(snapshot)
            if snapshot.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("SQLite обнаружила повреждение в резервной копии")
        temporary.replace(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Создать резервную копию SQLite")
    parser.add_argument("directory", nargs="?", type=Path, default=PROJECT / "backups")
    parser.add_argument("--database", type=Path, default=DATABASE)
    arguments = parser.parse_args()
    print(create_backup(arguments.database, arguments.directory))


if __name__ == "__main__":
    main()
