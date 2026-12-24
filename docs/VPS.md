# Перенос бота на VPS

Понадобится Debian 12 или Ubuntu 24.04 с systemd, доступ по SSH с `sudo` и исходящий доступ к GitHub и Telegram. Из публичного GitHub берём код. Настройки и базы переносим отдельно.

## 1. Клонировать проект на VPS

Подключитесь к серверу командой `ssh user@IP_СЕРВЕРА` и выполните:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone https://github.com/tovarichkek/theater-ticket-bot.git
cd theater-ticket-bot
```

## 2. Подготовить настройки

**Для чистого запуска** создайте конфигурацию на VPS. Впишите токен в `bot_token`, Telegram ID активистов в `admin_ids`, а получателей отчёта от администрации — в `administration_ids`.

```bash
install -m 600 config.example.json "$HOME/config.local.json"
nano "$HOME/config.local.json"
```

**Для переезда с существующими заявками** остановите бота на Windows. Из PowerShell в папке проекта скопируйте настройки и свежий снимок обеих баз. Подставьте логин и IP своего VPS.

```powershell
$theaterVps = "user@203.0.113.10"
$theaterBackup = .\.venv\Scripts\python.exe backup.py
scp config.local.json "${theaterVps}:~/"
scp $theaterBackup "${theaterVps}:~/theater-backup.zip"
```

Если используете `catalog.local.json`, скопируйте его так же. Для переноса загруженных билетов используйте конфигурацию того же аккаунта Telegram-бота. Сохраните оригиналы файлов отдельно.

Для действующего бота добавьте `administration_ids` в `/opt/theater-ticket-bot/config.local.json` и перезапустите службу. Проверьте, что ни один Telegram ID не указан одновременно в `admin_ids` и `administration_ids`. Каждый новый получатель отчёта должен открыть чат с ботом и отправить `/start`.

## 3. Запустить на VPS

```bash
sudo bash deploy/install.sh "$HOME/config.local.json"
```

Свою афишу можно передать вторым аргументом в `install.sh`. Если переносите существующие заявки, выполните `sudo bash deploy/restore.sh "$HOME/theater-backup.zip"`. Затем запустите `sudo bash deploy/start.sh`. На один токен должен работать один экземпляр бота.

В Telegram проверьте `/start` и `/queue`. Журнал запуска доступен через `sudo journalctl -u theater-bot.service -n 40 --no-pager`. Часовой таймер сохраняет обе базы в `/opt/theater-ticket-bot/backups`. Копируйте снимки в закрытое хранилище за пределами VPS.

## Обновление и восстановление

Скопируйте `deploy/update.sh` в `/root/update-theater-bot.sh` и запускайте от root при каждом обновлении.

```bash
bash /root/update-theater-bot.sh
```

По умолчанию скрипт работает с клоном `/root/theater-ticket-bot`. Если клон лежит в другой папке, передайте её первым аргументом. Если файл уже есть в клоне на VPS, можно запустить `bash deploy/update.sh "$PWD"` из его корня.

Скрипт скачивает изменения через `git pull --ff-only`, создаёт и проверяет ZIP обеих баз, затем останавливает службы, устанавливает код и запускает бота. Используются текущие настройки и базы в `/opt/theater-ticket-bot`. Путь к ZIP выводится в терминале. После запуска проверьте `/start` в Telegram.

Для восстановления остановите `theater-bot-backup.timer`, `theater-bot-backup.service` и `theater-bot.service`. Из папки клона выполните `sudo bash deploy/restore.sh /путь/к/снимку.zip` и `sudo bash deploy/start.sh`. Скрипт проверит обе базы и сохранит прежнюю папку данных отдельно.
