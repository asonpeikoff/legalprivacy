#!/bin/sh
command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
echo "legalPrivacy is installed. Start it from your applications menu, or run: legalprivacy"
echo "To run it in the background at boot, as your own account:  sudo systemctl enable --now legalprivacy@\$USER"
exit 0
