#!/bin/zsh
# Who Stole the Moon? → http://localhost:8020 (bot console: /bots)
#
# Normally the server runs on its own in the background (login item
# ~/Library/LaunchAgents/com.moongame.server.plist), so this script only restarts it,
# e.g. after the code changed. Log: ~/Library/Logs/moongame-server.log
cd "$(dirname "$0")"
if launchctl print "gui/$(id -u)/com.moongame.server" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$(id -u)/com.moongame.server"
  echo "Restarted the background server → http://localhost:8020"
  exit 0
fi
# Background service not installed: run in this terminal instead
PORT=${PORT:-8020}
old=$(lsof -ti tcp:$PORT -sTCP:LISTEN)
[ -n "$old" ] && kill $old && sleep 1
exec python3 server.py
