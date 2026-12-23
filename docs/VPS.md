# Перенос бота на VPS

Инструкция рассчитана на чистый Debian 12 или Ubuntu 24.04 с systemd. Нужны IP сервера, имя пользователя для SSH и доступ к `sudo`. Бот получает обновления сам через Telegram Bot API, поэтому ему нужны исходящий интернет и доступ к Telegram. Для работы бота Codex на сервере не требуется.

## 1. Подготовить перенос на Windows

Откройте PowerShell в папке проекта и проверьте, что нужные изменения сохранены в Git. Перед итоговой копией остановите локальный бот. Если запускали его в своём окне, используйте `Ctrl+C`. Если бот запущен в фоне через Codex, попросите остановить этот экземпляр. Один токен должен использовать один работающий экземпляр.

```powershell
git status --short
git archive --format=zip --output=theater-ticket-bot.zip HEAD
$theaterBackup = .\.venv\Scripts\python.exe backup.py
```

Код, настройки и данные едут отдельно. В ZIP с данными находятся рабочая и архивная базы SQLite. Они содержат заявки, брони, обращения и ссылки на загруженные в Telegram файлы. В `config.local.json` используйте токен **того же аккаунта бота**. Идентификаторы файлов Telegram привязаны к аккаунту бота. Оригиналы загруженных билетов стоит сохранить отдельно.

Подставьте свой логин и IP вместо примера.

```powershell
$theaterVps = "user@203.0.113.10"
ssh $theaterVps
```

После проверки SSH выйдите командой `exit` и загрузите файлы из PowerShell.

```powershell
scp theater-ticket-bot.zip config.local.json "${theaterVps}:~/"
scp $theaterBackup "${theaterVps}:~/theater-backup.zip"
```

Если у вас есть `catalog.local.json`, скопируйте его аналогично. Храните ZIP и настройки с ограниченным доступом.

## 2. Установить, восстановить и запустить на VPS

Подключитесь к серверу через `ssh` и выполните команды в Linux.

```bash
sudo apt-get update
sudo apt-get install -y unzip
mkdir -p "$HOME/theater-release"
unzip "$HOME/theater-ticket-bot.zip" -d "$HOME/theater-release"
cd "$HOME/theater-release"
sudo bash deploy/install.sh "$HOME/config.local.json"
sudo bash deploy/restore.sh "$HOME/theater-backup.zip"
sudo bash deploy/start.sh
```

Если у вас своя афиша, передайте в `install.sh` второй аргумент `"$HOME/catalog.local.json"`. Установка подготовит Python, отдельного пользователя `theaterbot`, зависимости, шрифты для PDF и службы. Восстановление проверит обе базы перед заменой и сохранит прежнюю папку данных отдельно, если она была. `start.sh` запустит бота и включит резервный таймер при загрузке VPS.

## 3. Проверить

```bash
sudo systemctl status --no-pager theater-bot.service
sudo journalctl -u theater-bot.service -n 40 --no-pager
sudo systemctl list-timers --all theater-bot-backup.timer
```

В Telegram отправьте `/start`, затем с аккаунта активиста проверьте `/queue`, `/approved` и `/support`. Если переносились загруженные билеты, проверьте выдачу на отдельной тестовой заявке.

Принудительная резервная копия на VPS создаётся командой `sudo systemctl start theater-bot-backup.service`. Снимки хранятся в `/opt/theater-ticket-bot/backups`. Копируйте их в закрытое хранилище за пределами VPS. Для удаления временных копий токена и данных сначала убедитесь, что службы работают и сохранена отдельная резервная копия.

## Обновление кода или восстановление

Перед обновлением сохраните копию базы и загрузите свежий архив кода в отдельную папку. Остановите службы, выполните `install.sh` из нового релиза и снова запустите `start.sh`. При обычном обновлении `restore.sh` пропускается, чтобы бот продолжил работу с текущими данными. Без аргумента `install.sh` использует уже установленные настройки.

```bash
sudo systemctl stop theater-bot-backup.timer theater-bot-backup.service theater-bot.service
sudo bash deploy/install.sh
sudo bash deploy/start.sh
```

Для восстановления после сбоя остановите те же службы, выполните `sudo bash deploy/restore.sh /путь/к/архиву.zip`, затем `sudo bash deploy/start.sh`. Восстанавливайте обе базы из одного снимка.
