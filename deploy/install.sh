#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help ]]; then
    echo 'sudo bash deploy/install.sh [config.local.json] [catalog.local.json]'
    exit 0
fi
if [[ $EUID != 0 || $# -gt 2 ]]; then
    echo 'Использование: sudo bash deploy/install.sh [config.local.json] [catalog.local.json]' >&2
    exit 1
fi

app=/opt/theater-ticket-bot
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config=${1:-$app/config.local.json}
catalog=${2:-}

if [[ ! -f "$source_dir/bot.py" || ! -r "$config" || ( -n "$catalog" && ! -r "$catalog" ) ]]; then
    echo 'Проверьте распакованный проект и пути к конфигурации и афише.' >&2
    exit 1
fi
for unit in theater-bot.service theater-bot-backup.timer theater-bot-backup.service; do
    if systemctl is-active --quiet "$unit"; then
        echo "Сначала остановите ${unit}." >&2
        exit 1
    fi
done

apt-get update
apt-get install -y python3 python3-venv unzip fonts-dejavu-core
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Требуется Python 3.11 или новее"'

if ! id theaterbot >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin theaterbot
fi
install -d -m 0755 -o root -g root "$app"
install -d -m 0700 -o theaterbot -g theaterbot "$app/data" "$app/backups"
install -m 0644 "$source_dir/"*.py "$source_dir/requirements.txt" "$source_dir/catalog.example.json" "$app/"
rm -f -- "$app/reset_test_data.py" "$app/tickets.py"
if [[ $(realpath -- "$config") != "$app/config.local.json" ]]; then
    install -m 0600 -o theaterbot -g theaterbot "$config" "$app/config.local.json"
fi
if [[ -n "$catalog" && $(realpath -- "$catalog") != "$app/catalog.local.json" ]]; then
    install -m 0600 -o theaterbot -g theaterbot "$catalog" "$app/catalog.local.json"
fi

python3 -m venv "$app/.venv"
"$app/.venv/bin/python" -m pip install -r "$app/requirements.txt"
install -m 0644 "$source_dir/deploy/"theater-bot{.service,-backup.service,-backup.timer} /etc/systemd/system/
systemctl daemon-reload
echo 'Установка готова. При переносе сначала восстановите базы через deploy/restore.sh.'
