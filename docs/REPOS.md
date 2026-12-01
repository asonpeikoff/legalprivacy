# apt and DNF repositories for legalPrivacy

## 1. Your own signed repository (works today)

`tools/repo/setup-vps.sh` runs once on your server. It generates the signing key there, serves a signed apt repository
(`/apt`) and a signed DNF repository (`/rpm`) over nginx, and a daily timer copies every new GitHub release's `.deb` and
`.rpm` into them. Steps:

1. On a Debian/Ubuntu or Fedora server: `sudo ./tools/repo/setup-vps.sh repo.example.com`
2. Point DNS for that name at the server, then `certbot --nginx -d repo.example.com` (TLS).
3. Back up `/var/lib/legalprivacy-repo/gnupg` (the key has no passphrase so signing can run unattended).

Users (replace the host):

```
# Debian / Ubuntu / Mint
sudo install -d -m 755 /etc/apt/keyrings
curl -fsSL https://repo.example.com/legalprivacy.gpg | sudo tee /etc/apt/keyrings/legalprivacy.gpg >/dev/null
echo "deb [signed-by=/etc/apt/keyrings/legalprivacy.gpg] https://repo.example.com/apt stable main" | sudo tee /etc/apt/sources.list.d/legalprivacy.list
sudo apt update && sudo apt install legalprivacy

# Fedora / RHEL / openSUSE (dnf)
sudo curl -fsSL -o /etc/yum.repos.d/legalprivacy.repo https://repo.example.com/legalprivacy.repo
sudo dnf install legalprivacy
```

## 2. Public distribution repositories (weeks to months; most steps need your own accounts)

Our packages bundle their own Python (PyInstaller). Distribution main archives do not accept that, so these routes need
source packages, which is real packaging work on top of the accounts. Times are typical, not promised.

| Route | What it is | Needs from you | Typical time |
|---|---|---|---|
| Fedora COPR | Public DNF repo built by Fedora's build service from a source RPM; users `dnf copr enable` | A Fedora Account (FAS) | Hours to set up |
| Ubuntu PPA | Public apt repo on Launchpad from a signed Debian source package | Launchpad account, your GPG key uploaded to it | Days |
| Fedora official repos | Package review on Fedora's Bugzilla; needs a source RPM built from system libraries, no bundled Python | FAS account, a sponsor for a first package | Weeks to months |
| Debian official archive | "Intent To Package" bug, source package, a sponsor, every dependency already in Debian (Playwright is not) | Debian mentors account, a sponsor | Months, and may not be possible with Playwright |

Recommended order: your own repo now, then COPR and a PPA (fast, public, anyone can use them), then the official-archive
submissions only after the app can be built from distribution dependencies.
