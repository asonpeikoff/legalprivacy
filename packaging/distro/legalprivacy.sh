#!/bin/sh
# legalPrivacy as a distribution package: programs come from the distribution, so the app installs and updates nothing
# itself, and it runs no public Tor relay unless you start one on the Tor tab. Set these yourself to choose otherwise.
export LEGALPRIVACY_PACKAGED=1
export LEGALPRIVACY_RELAY_AUTOSTART="${LEGALPRIVACY_RELAY_AUTOSTART:-0}"
export PYTHONPATH="/usr/share/legalprivacy${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m legalprivacy.launcher "$@"
