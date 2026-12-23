#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help ]]; then
    echo 'sudo bash deploy/restore.sh /path/to/theater-backup.zip'
    exit 0
fi
if [[ $EUID != 0 || $# != 1 || ! -r "$1" ]]; then
    echo 'Использование: sudo bash deploy/restore.sh /path/to/theater-backup.zip' >&2
    exit 1
fi

for unit in theater-bot.service theater-bot-backup.timer theater-bot-backup.service; do
    if systemctl is-active --quiet "$unit"; then
        echo "Сначала остановите ${unit}." >&2
        exit 1
    fi
done

python3 - "$1" <<'PY'
import os
import pwd
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

app = Path("/opt/theater-ticket-bot")
account = pwd.getpwnam("theaterbot")
files = ("requests.sqlite3", "archive.sqlite3")
data = app / "data"
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
previous = app / f"data-before-restore-{stamp}-{uuid4().hex[:8]}"

with TemporaryDirectory(prefix=".restore-", dir=app) as directory:
    staged = Path(directory) / "data"
    staged.mkdir(mode=0o700)
    with ZipFile(sys.argv[1]) as bundle:
        if any(bundle.namelist().count(name) != 1 for name in files):
            raise SystemExit("ZIP должен содержать ровно по одному файлу requests.sqlite3 и archive.sqlite3.")
        for name in files:
            target = staged / name
            with bundle.open(name) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            with closing(sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)) as connection:
                if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise SystemExit(f"Проверка SQLite не прошла: {name}.")
                if name == "requests.sqlite3" and connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'requests'"
                ).fetchone() is None:
                    raise SystemExit("В рабочей базе нет таблицы заявок.")
            target.chmod(0o600)
            os.chown(target, account.pw_uid, account.pw_gid)
    os.chown(staged, account.pw_uid, account.pw_gid)
    saved = data.exists()
    if saved:
        data.rename(previous)
    try:
        staged.rename(data)
    except OSError:
        if saved:
            previous.rename(data)
        raise

if saved:
    print(f"Предыдущие данные сохранены в {previous}")
print("Обе базы восстановлены. Бота можно запустить через deploy/start.sh.")
PY
