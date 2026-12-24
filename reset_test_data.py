import os
from datetime import datetime, timezone
from getpass import getpass
from hmac import compare_digest
from uuid import uuid4

from test_storage import PROJECT, TEST_DATA, test_lock, test_mode


def main() -> None:
    if not test_mode():
        raise SystemExit("Для сброса установите THEATER_TEST_MODE=1.")
    secret = os.environ.get("THEATER_TEST_RESET_CODE", "")
    if len(secret) < 12:
        raise SystemExit("Задайте собственный THEATER_TEST_RESET_CODE длиной от 12 символов.")
    if not compare_digest(secret.encode(), getpass("Код сброса тестовых данных — ").encode()):
        raise SystemExit("Код не совпал.")
    try:
        with test_lock():
            if not TEST_DATA.exists():
                print("Тестовая база пуста.")
                return
            if TEST_DATA.is_symlink() or TEST_DATA.resolve() != TEST_DATA:
                raise SystemExit("Для сброса нужна обычная папка test-data.")
            target = PROJECT / "test-backups"
            target.mkdir(exist_ok=True)
            if target.resolve() != target:
                raise SystemExit("Для резервного снимка нужна обычная папка test-backups.")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = target / f"reset-{stamp}-{uuid4().hex[:8]}"
            TEST_DATA.rename(backup)
            print(f"Тестовые данные сброшены. Копия — {backup}")
    except OSError as error:
        raise SystemExit("Сброс не выполнен. Остановите тестового бота и проверьте права на папку.") from error


if __name__ == "__main__":
    main()
