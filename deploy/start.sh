#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help ]]; then
    echo 'sudo bash deploy/start.sh'
    exit 0
fi
if [[ $EUID != 0 || $# != 0 || ! -r /opt/theater-ticket-bot/config.local.json ]]; then
    echo 'Сначала выполните установку, затем sudo bash deploy/start.sh.' >&2
    exit 1
fi

systemctl enable --now theater-bot.service theater-bot-backup.timer
systemctl status --no-pager theater-bot.service theater-bot-backup.timer
