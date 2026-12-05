# apt and DNF repositories for legalPrivacy

## Live now: https://repo.peikoff.net

The signed repository is live at **https://repo.peikoff.net** (since Dec 4, 2026), on the
autosocial server, with TLS from Let's Encrypt (auto-renewing) and a daily timer that pulls
every new GitHub release's `.deb` and `.rpm` into it. It serves the latest GitHub release,
v2.26.1. Installs were verified on clean systems: Debian bookworm (apt) and Fedora 40 (dnf)
both install and run the program. The maintainer's one remaining job is to back up
`/var/lib/legalprivacy-repo/gnupg` (the signing key has no passphrase, so signing can run
unattended — if the key is lost, every user has to re-trust a new one).

The packages run on old and new systems alike: the bundled program carries its own Python and is built
against glibc 2.28, so it runs on RHEL/AlmaLinux 8 and 9, Fedora 37+, Debian bookworm+, and Ubuntu
22.04+. (The first v2.26.1 packages were built on Ubuntu 22.04, needed glibc 2.35, and would not start
on AlmaLinux 9; they have been rebuilt the same way as the current packages.)

Users:

```
# Debian / Ubuntu / Mint
sudo install -d -m 755 /etc/apt/keyrings
curl -fsSL https://repo.peikoff.net/legalprivacy.gpg | sudo tee /etc/apt/keyrings/legalprivacy.gpg >/dev/null
echo "deb [signed-by=/etc/apt/keyrings/legalprivacy.gpg] https://repo.peikoff.net/apt stable main" | sudo tee /etc/apt/sources.list.d/legalprivacy.list
sudo apt update && sudo apt install legalprivacy

# Fedora / RHEL / openSUSE (dnf)
sudo curl -fsSL -o /etc/yum.repos.d/legalprivacy.repo https://repo.peikoff.net/legalprivacy.repo
sudo dnf install legalprivacy
```

## 1. Your own signed repository (works today)

`tools/repo/setup-vps.sh` runs once on your server. It generates the signing key there, serves a signed apt repository
(`/apt`) and a signed DNF repository (`/rpm`) over nginx, and a daily timer copies every new GitHub release's `.deb` and
`.rpm` into them. Steps:

1. On a Debian/Ubuntu or Fedora server: `sudo ./tools/repo/setup-vps.sh repo.example.com`
2. Point DNS for that name at the server, then `certbot --nginx -d repo.example.com` (TLS).
3. Back up `/var/lib/legalprivacy-repo/gnupg` (the key has no passphrase so signing can run unattended).

The Linux bundle is built against old glibc on purpose: the release workflow builds it inside an
AlmaLinux 8 container (glibc 2.28, Python 3.12), so the program runs on old and new systems alike —
RHEL/AlmaLinux 8 and 9, Debian bookworm and newer, Ubuntu 22.04 and newer, Fedora 37 and newer.
A bundle built on a newer system would not start on an older one (the glibc it was built against
becomes the lowest glibc it runs on); that is what happened to the first v2.26.1 packages, which
were built on Ubuntu 22.04, needed glibc 2.35, and would not start on AlmaLinux 9. The publish
script only re-publishes when a newer release appears, so a fixed rebuild of the same version
placed in the pool by hand is not overwritten by the daily timer (`--force` overrides that).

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

On a Fedora-family server, `setup-vps.sh` needs the `apt-utils` package (from EPEL) for
`apt-ftparchive`, which builds the apt metadata; without it the publish step fails after
the packages are downloaded.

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

A first COPR spec already exists: `packaging/fedora/legalprivacy.spec` builds the PyInstaller
bundle the same way the GitHub release workflow does. It has not been built in COPR yet — that
needs a Fedora Account and a COPR project, then a test build.
