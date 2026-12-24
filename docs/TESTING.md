# Тестовый запуск и сброс

Для тестов создайте отдельного Telegram-бота через BotFather. Запускайте его в доступной для записи копии репозитория с Python-окружением и зависимостями проекта. ID админов берутся из `config.local.json`. В тестовом режиме бот читает демонстрационную афишу и пишет данные в `test-data/`.

## Запуск на Linux

```bash
export THEATER_TEST_MODE=1
read -rsp 'Токен тестового бота: ' THEATER_TEST_TOKEN
echo
export THEATER_TEST_TOKEN
./.venv/bin/python bot.py
```

## Сброс

Остановите тестового бота через `Ctrl+C`. Задайте свой код длиной от 12 символов и введите его ещё раз в скрытом приглашении скрипта.

```bash
export THEATER_TEST_MODE=1
read -rsp 'Новый код сброса: ' THEATER_TEST_RESET_CODE
echo
export THEATER_TEST_RESET_CODE
./.venv/bin/python reset_test_data.py
unset THEATER_TEST_RESET_CODE
```

Скрипт перемещает прежнюю тестовую папку целиком в `test-backups/`. Следующий запуск создаёт пустую рабочую и архивную базы тестового бота. Папка `data/` рабочего бота находится вне области сброса.
