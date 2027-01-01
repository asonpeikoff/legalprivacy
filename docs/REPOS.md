# apt and DNF repositories for legalPrivacy

## Live now: https://repo.peikoff.net

The signed repository is live at **https://repo.peikoff.net** (since Dec 4, 2026), on the
autosocial server, with TLS from Let's Encrypt (auto-renewing) and a daily timer that pulls
every new GitHub release's `.deb` and `.rpm` into it. It serves the latest GitHub release
(v2.29.0 on Dec 30, 2026). Installs were verified on clean systems: Debian bookworm (apt) and Fedora 40 (dnf)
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
| Fedora official repos | Package review on Fedora's Bugzilla | Fedora and Bugzilla accounts (same address), then a sponsor for a first package | Weeks to months |
| Debian official archive (Ubuntu copies from it) | "Intent To Package" bug, the source package on mentors.debian.net, a sponsor | Debian mentors account and a GPG key, then a sponsor | Weeks to months |

### The official packages are ready to submit (section 3)

`packaging/distro/` builds them from source with only the distribution's own libraries. Tested on Dec 30, 2026 on real
Debian sid and Fedora 46 (Rawhide) systems: built, installed with the package manager, started, and made a web visit
through the distribution's own Chromium and Tor.

The older `packaging/fedora/legalprivacy.spec` is for COPR and builds the bundled program. It has not been built there yet.

## 3. Submitting to Debian and Fedora

Build: `MAINT="Name <address>" packaging/distro/build_deb.sh v2.31.1` (Debian); `make_source.py` and
`packaging/distro/fedora/legalprivacy.spec` (Fedora). The name and address are published for good.

| | Debian | Fedora |
|---|---|---|
| 1 | Release a version that has this packaging in it | The same |
| 2 | Mail the "Intent To Package" to submit@bugs.debian.org; put the bug number in `ITP=` when building | Make a Fedora account and a Bugzilla account with the same address |
| 3 | Make an account on mentors.debian.net with a GPG key, sign the package, upload it | File a "Package Review" bug with links to the spec and source RPM; block FE-NEEDSPONSOR |
| 4 | File a "Request For Sponsorship" bug, answer the reviewers | Answer the reviewer; a sponsor lets you in |
| Deadline | April 15, 2027 for Debian 14 (no new packages after that); later goes to unstable and Debian 15 | None |

What differs from our own packages, and why:

- **Chromium through ChromeDriver, not Playwright.** Fedora has no Playwright, and Debian's doesn't work (Debian bug
  1129581). `legalprivacy/systembrowser.py` drives the system's Chromium. Every identity then is that browser: no phones, no
  Firefox in the mix, and no guard against a page sending its tab to another site.
- **No `curl_cffi`,** which neither has. The plain lane is off and page visits use the browser.
- **The system's Tor and updates.** `LEGALPRIVACY_PACKAGED=1` stops the app from fetching its own Tor and browsers and from
  asking GitHub for a newer version. The public Tor relay doesn't start by itself.
- **Less data.** `make_source.py` lists what is left out and why. The safety list keeps every free source.

What reviewers may still ask about: what the app is for, that much of it was written with AI tools (the README says so), and
the terms of the host lists.
