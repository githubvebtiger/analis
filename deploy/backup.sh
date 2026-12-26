#!/bin/sh
# Ежедневная копия базы Analis. .backup безопасен при работающем сервисе
# (в отличие от cp, который может поймать базу посреди записи).
# Копия проверяется и сжимается (~в 4–5 раз). Храним 14 последних.
set -eu
SRC=/root/analis/data/analis.db
DST_DIR=/root/analis_backups
mkdir -p "$DST_DIR"
DST="$DST_DIR/analis-$(date +%F).db"
sqlite3 "$SRC" ".backup '$DST'"
sqlite3 "$DST" "PRAGMA integrity_check;" | grep -qx ok
gzip -f "$DST"
ls -1t "$DST_DIR"/analis-*.db.gz | tail -n +15 | xargs -r rm -f
