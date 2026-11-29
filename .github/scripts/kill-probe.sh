#!/usr/bin/env bash
# 9.4: haalt de actuele noodstop-status uit de opgeslagen stand (map ./state, remote origin).
# exit 0 = status vastgesteld; een KILL op de opslag wordt lokaal neergezet en .kill-checked bijgewerkt.
# Een lokale KILL wordt hier NOOIT weggehaald: een handmatige noodstop heft zichzelf nooit op.
# exit 1 = status niet vast te stellen (netwerk, rechten): dan geldt bij fail-closed een technische pauze.
set -u
exec 9>.kill-probe.lock            # wachter en risicocheck nooit tegelijk
flock -w 20 9 || exit 1
git -C state fetch -q --depth 1 origin paper-data 2>/dev/null || exit 1
if git -C state cat-file -e FETCH_HEAD:KILL 2>/dev/null; then
  git -C state show FETCH_HEAD:KILL > KILL.tmp && mv KILL.tmp KILL || exit 1
fi
date +%s > .kill-checked
