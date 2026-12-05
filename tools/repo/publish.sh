#!/usr/bin/env bash
# Downloads the .deb and .rpm of the latest GitHub release and rebuilds both signed repositories. Safe to run any time.
#
# Only re-publishes when the latest release is newer than the version already served (tracked in
# $BASE/served_version). That keeps the daily timer from overwriting a locally fixed rebuild of the
# same version with the release's own files. Flags:
#   --force          re-download and re-publish even when the version is already served
#                    (use when the release's own files were replaced)
#   --metadata-only  rebuild the signed metadata from the pool as it stands, without downloading
#                    anything (use after placing fixed packages by hand); also updates served_version
set -euo pipefail
HOST=repo.example.com
GH_REPO=asonpeikoff/legalprivacy
BASE=/var/lib/legalprivacy-repo
WEB=/var/www/legalprivacy-repo
export GNUPGHOME="$BASE/gnupg"
FPR=$(cat "$BASE/fingerprint")
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

rel=$(curl -fsSL "https://api.github.com/repos/$GH_REPO/releases/latest")
tag=$(jq -r .tag_name <<<"$rel")
echo "latest release: $tag"
served=$(cat "$BASE/served_version" 2>/dev/null || true)
if [ "${1:-}" != "--force" ] && [ "${1:-}" != "--metadata-only" ] && [ -n "$served" ] && [ "$served" = "$tag" ]; then
  echo "already serving $tag; nothing to do (use --force to re-publish)"
  exit 0
fi

if [ "${1:-}" != "--metadata-only" ]; then
jq -r '.assets[] | select(.name | test("\\.(deb|rpm)$")) | .browser_download_url' <<<"$rel" | while read -r url; do
  f="$tmp/$(basename "$url")"; curl -fsSL -o "$f" "$url"
  case "$f" in *.deb) install -D -m 644 "$f" "$WEB/apt/pool/main/$(basename "$f")";;
               *.rpm) install -D -m 644 "$f" "$WEB/rpm/$(basename "$f")";; esac
done
fi

# ── apt (flat-free layout: dists/stable/main/binary-amd64) ──
cd "$WEB/apt"
mkdir -p dists/stable/main/binary-amd64
apt-ftparchive packages pool > dists/stable/main/binary-amd64/Packages
gzip -9kf dists/stable/main/binary-amd64/Packages
apt-ftparchive -o APT::FTPArchive::Release::Origin=legalPrivacy -o APT::FTPArchive::Release::Label=legalPrivacy \
  -o APT::FTPArchive::Release::Suite=stable -o APT::FTPArchive::Release::Codename=stable \
  -o APT::FTPArchive::Release::Architectures=amd64 -o APT::FTPArchive::Release::Components=main \
  release dists/stable > dists/stable/Release
gpg --batch --yes --pinentry-mode loopback --passphrase '' --default-key "$FPR" --clearsign -o dists/stable/InRelease dists/stable/Release
gpg --batch --yes --pinentry-mode loopback --passphrase '' --default-key "$FPR" -abs -o dists/stable/Release.gpg dists/stable/Release

# ── dnf: sign every rpm, rebuild metadata, sign it ──
cd "$WEB/rpm"
for r in *.rpm; do
  [ -e "$r" ] || continue
  rpm --define "_gpg_name $FPR" --define "_gpg_path $GNUPGHOME" --define "__gpg_sign_cmd %{__gpg} gpg --batch --no-verbose --no-armor --pinentry-mode loopback --passphrase '' --no-secmem-warning -u %{_gpg_name} -sbo %{__signature_filename} --digest-algo sha256 %{__plaintext_filename}" --addsign "$r"
done
createrepo_c --update .
gpg --batch --yes --pinentry-mode loopback --passphrase '' --default-key "$FPR" --detach-sign --armor -o repodata/repomd.xml.asc repodata/repomd.xml

cat > "$WEB/legalprivacy.repo" <<REPO
[legalprivacy]
name=legalPrivacy
baseurl=https://$HOST/rpm
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=https://$HOST/legalprivacy.asc
REPO
echo "legalprivacy.list: deb [signed-by=/etc/apt/keyrings/legalprivacy.gpg] https://$HOST/apt stable main" > "$WEB/legalprivacy.list.txt"
echo "$tag" > "$BASE/served_version"
echo "published $tag"
