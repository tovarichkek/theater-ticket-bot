#!/usr/bin/env bash
set -euo pipefail

usage='bash update.sh [/путь/к/клону]'
if [[ ${1:-} == --help ]]; then
    printf '%s\n' "$usage"
    exit 0
fi

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

[[ $EUID == 0 && $# -le 1 ]] || fail "Запустите от root. $usage"

app=/opt/theater-ticket-bot
clone=${1:-/root/theater-ticket-bot}
cd -- "$clone" || fail "Папка клона недоступна — $clone"
clone=$(pwd -P)
[[ "$(git rev-parse --show-toplevel)" == "$clone" ]] || fail "Укажите корневую папку клона Git."
[[ "$clone" != "$(realpath -- "$app")" ]] || fail "Папка клона должна отличаться от $app."
[[ -r "$app/config.local.json" && -x "$app/.venv/bin/python" && -r "$app/backup.py" ]] ||
    fail "В $app не найдена действующая установка бота."

exec 9>/run/theater-bot-update.lock
flock -n 9 || fail "Обновление бота уже выполняется."

[[ -z "$(git status --porcelain --untracked-files=no)" ]] ||
    fail "В клоне есть локальные изменения. Сохраните их в Git перед обновлением."
git pull --ff-only
[[ -f deploy/install.sh && -f deploy/start.sh ]] || fail "В клоне нет скриптов установки и запуска."

snapshot=$(runuser -u theaterbot -- env -u THEATER_TEST_MODE "$app/.venv/bin/python" "$app/backup.py")
[[ -s "$snapshot" ]] || fail "Снимок баз не создан."
unzip -tq "$snapshot"
printf 'Резервная копия — %s\n' "$snapshot"

systemctl stop theater-bot-backup.timer theater-bot-backup.service theater-bot.service
if ! bash deploy/install.sh || ! bash deploy/start.sh; then
    fail "Обновление прервано. Резервная копия — $snapshot"
fi

printf 'Установленная версия — %s\n' "$(git rev-parse --short HEAD)"
