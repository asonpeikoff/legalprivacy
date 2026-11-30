#!/bin/sh
# Only on a real removal (deb: "remove"; rpm: 0 packages left), not on an upgrade: stop and switch off the service.
case "$1" in remove|0)
  if command -v systemctl >/dev/null 2>&1; then
    for u in $(systemctl list-units --all --plain --no-legend 'legalprivacy@*.service' 2>/dev/null | awk '{print $1}'); do
      systemctl disable --now "$u" >/dev/null 2>&1 || true
    done
  fi ;;
esac
exit 0
