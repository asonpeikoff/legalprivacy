#!/usr/bin/env bash
# One-time setup of a signed apt + DNF repository for legalPrivacy on YOUR server (Debian/Ubuntu or Fedora/RHEL family).
# Run as root:   sudo ./setup-vps.sh repo.example.com
# It installs the tools, makes the signing key ON THIS SERVER (the private key never leaves it), writes the web server
# config, and installs a daily timer that publishes new GitHub releases. TLS: run certbot afterwards (printed at the end).
set -euo pipefail
HOST="${1:?usage: setup-vps.sh <repo hostname, e.g. repo.example.com>}"
GH_REPO="${GH_REPO:-asonpeikoff/legalprivacy}"
BASE=/var/lib/legalprivacy-repo
WEB=/var/www/legalprivacy-repo
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }

if command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y gnupg apt-utils createrepo-c rpm nginx curl jq
elif command -v dnf >/dev/null; then
  # apt-utils (from EPEL) provides apt-ftparchive, which publish.sh needs
  # to build the apt metadata. Without it the publish step dies at
  # "apt-ftparchive: command not found" after the packages are downloaded.
  dnf install -y gnupg2 createrepo_c rpm-sign nginx curl jq dpkg apt-utils
else
  echo "needs apt-get or dnf"; exit 1
fi

install -d -m 700 "$BASE/gnupg"; install -d "$WEB/apt" "$WEB/rpm"
export GNUPGHOME="$BASE/gnupg"
if ! gpg --list-secret-keys "legalPrivacy repository" >/dev/null 2>&1; then
  # No passphrase: the key is for unattended signing and stays only on this server (mode 700). Back it up yourself.
  gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key "legalPrivacy repository <repo@$HOST>" rsa4096 sign never
fi
FPR=$(gpg --list-secret-keys --with-colons "legalPrivacy repository" | awk -F: '/^fpr/{print $10; exit}')
gpg --armor --export "$FPR" > "$WEB/legalprivacy.asc"
gpg --export "$FPR" > "$WEB/legalprivacy.gpg"
echo "$FPR" > "$BASE/fingerprint"

install -m 755 "$(dirname "$0")/publish.sh" /usr/local/sbin/legalprivacy-repo-publish
sed -i "s|^HOST=.*|HOST=$HOST|; s|^GH_REPO=.*|GH_REPO=$GH_REPO|" /usr/local/sbin/legalprivacy-repo-publish

cat > /etc/nginx/conf.d/legalprivacy-repo.conf <<NG
server {
  listen 80;
  server_name $HOST;
  root $WEB;
  autoindex on;
}
NG
cat > /etc/systemd/system/legalprivacy-repo.service <<'UNIT'
[Unit]
Description=Publish new legalPrivacy releases to the apt and DNF repositories
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/legalprivacy-repo-publish
UNIT
cat > /etc/systemd/system/legalprivacy-repo.timer <<'UNIT'
[Unit]
Description=Daily legalPrivacy repository publish
[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now nginx legalprivacy-repo.timer
/usr/local/sbin/legalprivacy-repo-publish
cat <<MSG

Done. Key fingerprint: $FPR   (public key: http://$HOST/legalprivacy.asc)
Next:  1) point DNS for $HOST at this server   2) get TLS:  certbot --nginx -d $HOST   (apt install certbot python3-certbot-nginx)
       3) back up $BASE/gnupg somewhere safe (losing it means every user must re-trust a new key)
Clients:  see docs/REPOS.md in the repository.
MSG
