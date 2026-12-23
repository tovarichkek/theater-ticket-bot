# Бот для заявок на театральные билеты

Студент заполняет заявку в личном чате с ботом. После подтверждения она получает номер и сохраняется в SQLite. Активист видит сохранённые заявки через команду `/queue`.

В этой версии используется демонстрационная афиша. Подтверждённые заявки переживают перезапуск, а незавершённое заполнение нужно начать заново. Решения активиста, ежедневные рассылки и обращения в поддержку добавляются следующим этапом.

## Первый запуск на Windows

1. Установите Python 3.11–3.15 с [официального сайта](https://www.python.org/downloads/windows/). Откройте PowerShell в папке `theater-ticket-bot`. Команда `python --version` должна показать версию Python.
2. Откройте [@BotFather](https://t.me/BotFather) в Telegram и отправьте `/newbot`. Укажите имя и свободный username с окончанием `bot`. Сохраните выданный токен.
3. Выполните команды ниже. Первая создаёт отдельное окружение Python для проекта, вторая устанавливает библиотеку для Telegram, третья копирует шаблон настроек.

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   if (-not (Test-Path config.local.json)) {
       Copy-Item config.example.json config.local.json
   }
   ```

4. Откройте настройки командой `notepad config.local.json`. Вставьте токен между кавычками в поле `bot_token` и сохраните файл. В Git хранится шаблон настроек. Файл с токеном, база заявок и копии базы исключены из репозитория.
5. Запустите бота.

   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

6. Откройте своего бота в Telegram, отправьте `/start` и подайте пробную заявку. Бот вернёт её номер. Программа работает, пока открыт PowerShell. Для остановки нажмите `Ctrl+C`.
7. Чтобы открыть очередь, отправьте боту `/myid`, остановите программу и впишите полученное число без кавычек в список `admin_ids` в `config.local.json`. Запустите бот снова и отправьте `/queue`. Команда доступна только указанным аккаунтам.

Для собственной афиши скопируйте `catalog.example.json` в `catalog.local.json`, заполните театры, спектакли, сеансы и категории мест и перезапустите бота. Держите отдельную копию своей афиши вместе с настройками.

## Резервная копия на Windows

После первой заявки в папке `data` появится `requests.sqlite3`. Откройте второе окно PowerShell в папке проекта и выполните команду.

```powershell
.\.venv\Scripts\python.exe backup.py
```

Скрипт создаёт новый файл в `backups` и проверяет его через SQLite. Бот может продолжать работать во время копирования. Чтобы сохранить снимок в конкретную папку, передайте её путь после `backup.py`. Скопируйте готовый снимок на другой диск или в закрытое хранилище, доступное после потери машины. В снимке есть данные заявок.

## Git и перенос кода на VPS

Проверить текущее состояние репозитория можно командой `git status`. Команда `git log --oneline` показывает сохранённые версии. Когда у вас появится пустой закрытый репозиторий у Git-провайдера, подставьте его адрес вместо `URL_РЕПОЗИТОРИЯ` и выполните команды ниже.

```powershell
git remote add origin URL_РЕПОЗИТОРИЯ
git push -u origin main
```

Для загрузки из закрытого репозитория с VPS настройте ключ с правом чтения.

Для первого переноса можно получить ZIP только с файлами из сохранённой версии Git. Токен, база и личная афиша передаются отдельно по SSH или SFTP.

```powershell
git archive --format=zip --output=theater-ticket-bot.zip HEAD
```

## Установка на Linux VPS

Пример рассчитан на Debian 12 или Ubuntu 24.04 с systemd. Подключитесь к VPS по SSH под своим пользователем с доступом к `sudo`. Скопируйте ZIP проекта в домашнюю папку этого пользователя.

```bash
sudo apt update
sudo apt install python3 python3-venv unzip
python3 --version
sudo useradd --system --no-create-home --shell /usr/sbin/nologin theaterbot
sudo install -d -m 0750 -o theaterbot -g theaterbot /opt/theater-ticket-bot
sudo unzip "$HOME/theater-ticket-bot.zip" -d /opt/theater-ticket-bot
cd /opt/theater-ticket-bot
sudo -u theaterbot python3 -m venv .venv
sudo -u theaterbot .venv/bin/python -m pip install -r requirements.txt
```

Скопируйте `config.local.json` с Windows в домашнюю папку пользователя на VPS и установите его с ограниченными правами. Его временную копию в домашней папке после установки следует удалить. Если у вас есть `catalog.local.json`, перенесите его аналогично.

```bash
sudo install -m 0600 -o theaterbot -g theaterbot "$HOME/config.local.json" ./config.local.json
```

Если переносите существующие заявки, восстановите снимок по инструкции ниже перед первым запуском. Остановите бота на Windows через `Ctrl+C`, чтобы один токен опрашивался только одним экземпляром.

```bash
sudo install -m 0644 deploy/theater-bot.service deploy/theater-bot-backup.service deploy/theater-bot-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now theater-bot.service theater-bot-backup.timer
sudo journalctl -u theater-bot.service -n 40
```

Проверьте `/start` и `/queue` в Telegram. Служба запускается при загрузке VPS и перезапускается после сбоя. Таймер каждый час сохраняет снимок в `/opt/theater-ticket-bot/backups`. Для проверки запустите `sudo systemctl start theater-bot-backup.service` и убедитесь, что появился файл. Организуйте копирование этих файлов за пределы VPS и следите за свободным местом. Локальные копии сохраняются, пока вы их не удалите.

## Восстановление на другой машине

При плановом переезде сначала остановите прежний экземпляр и сделайте свежую копию базы. При аварии используйте последний снимок из внешнего хранилища. Скопируйте его по SSH или SFTP на новый сервер.

Восстанавливайте в пустую папку `data` при остановленной службе. Если в `data` уже есть рабочая база, сначала сохраните её резервную копию и перенесите всю старую папку `data` в отдельное место, чтобы файлы старой базы остались вместе. На Linux замените `snapshot.sqlite3` ниже именем загруженного снимка.

```bash
sudo install -d -m 0700 -o theaterbot -g theaterbot /opt/theater-ticket-bot/data
sudo install -m 0600 -o theaterbot -g theaterbot "$HOME/snapshot.sqlite3" /opt/theater-ticket-bot/data/requests.sqlite3
```

На Windows копию также помещают в папку `data` под именем `requests.sqlite3` при остановленном боте. После запуска проверьте, что через `/queue` видны ожидаемые номера заявок.
