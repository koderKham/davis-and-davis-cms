#!/bin/sh
last=""
while true; do
  flask send-reminders || echo "Reminders failed; trying again in an hour."
  day=$(date +%F)
  if [ "$day" != "$last" ]; then
    flask backup /backups && last=$day || echo "Backup failed; trying again in an hour."
  fi
  sleep 3600
done
