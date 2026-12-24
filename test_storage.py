import os
from contextlib import contextmanager
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
TEST_DATA = PROJECT / "test-data"


def test_mode() -> bool:
    return os.environ.get("THEATER_TEST_MODE") == "1"


@contextmanager
def test_lock():
    with (PROJECT / ".test-data.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if TEST_DATA.resolve() != TEST_DATA:
            raise OSError("Тестовая папка перенаправлена.")
        for name in ("requests.sqlite3", "archive.sqlite3"):
            path = TEST_DATA / name
            if path.is_symlink() or (path.exists() and path.stat().st_nlink > 1):
                raise OSError("Тестовая база должна быть отдельным файлом.")
        yield
