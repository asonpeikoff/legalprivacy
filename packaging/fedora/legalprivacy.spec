# legalprivacy.spec — RPM spec for legalPrivacy, for Fedora COPR.
#
# First version, written Dec 4, 2026. NOT yet built in COPR: it needs a
# Fedora Account (FAS), a COPR project, and a test build before anyone
# should rely on it. It builds the PyInstaller bundle the same way the
# GitHub release workflow does (pip install the app, then
# `pyinstaller legalprivacy.spec`), and installs the same files the
# nfpm .rpm does (see packaging/linux/nfpm.yaml) — except the program
# lives under the libexec directory instead of /opt, which is where
# Fedora puts programs users do not run directly.
#
# Build it in COPR from a source RPM:
#   rpmbuild -bs packaging/fedora/legalprivacy.spec   (needs the tarball)
#   copr-cli build <project> legalprivacy-2.26.1-1.src.rpm
#
# The bundled program carries its own Python, so it needs glibc >= 2.35
# at run time: Fedora 37+, Debian bookworm+, Ubuntu 22.04+. It installs
# but will not start on RHEL/AlmaLinux 9 (glibc 2.34).
#
# Version tracks the latest GitHub release, not the version in
# pyproject.toml: bump it when a new release is published.

Name:           legalprivacy
Version:        2.26.1
Release:        1%{?dist}
Summary:        Believable background browsing, searches and DNS lookups
License:        GPL-3.0
URL:            https://github.com/asonpeikoff/legalprivacy
Source0:        https://github.com/asonpeikoff/legalprivacy/archive/refs/tags/v%{version}.tar.gz

BuildRequires:  python3
BuildRequires:  python3-pip
BuildRequires:  python3-devel
BuildRequires:  systemd

%description
legalPrivacy makes believable background browsing, searches and DNS
lookups, so bulk analysis of your traffic tells much less about you.
Dashboard on 127.0.0.1.

%prep
%autosetup -n %{name}-%{version}

%build
python3 -m pip install --no-cache-dir pyinstaller
python3 -m pip install --no-cache-dir .
pyinstaller legalprivacy.spec --clean --noconfirm

%install
install -d %{buildroot}%{_libexecdir}/legalprivacy
install -d %{buildroot}%{_bindir}
install -d %{buildroot}%{_datadir}/applications
install -d %{buildroot}%{_datadir}/icons/hicolor/128x128/apps
install -d %{buildroot}%{_datadir}/doc/%{name}
install -d %{buildroot}%{_unitdir}
install -d %{buildroot}%{_datadir}/polkit-1/rules.d
install -m 0755 dist/legalprivacy-launch %{buildroot}%{_libexecdir}/legalprivacy/legalprivacy
ln -s %{_libexecdir}/legalprivacy/legalprivacy %{buildroot}%{_bindir}/legalprivacy
install -m 0644 packaging/linux/legalprivacy.desktop %{buildroot}%{_datadir}/applications/
install -m 0644 packaging/linux/legalprivacy.png %{buildroot}%{_datadir}/icons/hicolor/128x128/apps/
install -m 0644 packaging/linux/legalprivacy@.service %{buildroot}%{_unitdir}/
install -m 0644 packaging/linux/49-legalprivacy.rules %{buildroot}%{_datadir}/polkit-1/rules.d/
install -m 0644 LICENSE %{buildroot}%{_datadir}/doc/%{name}/

%post
%systemd_post legalprivacy@.service
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q %{_datadir}/applications || true
echo "legalPrivacy is installed. Start it from your applications menu, or run: legalprivacy"
echo "To run it in the background at boot, as your own account:  sudo systemctl enable --now legalprivacy@\$USER"

%preun
# Only on a real removal (0 packages left), not on an upgrade: stop the service.
if [ "$1" = 0 ]; then
  if command -v systemctl >/dev/null 2>&1; then
    for u in $(systemctl list-units --all --plain --no-legend 'legalprivacy@*.service' 2>/dev/null | awk '{print $1}'); do
      systemctl disable --now "$u" >/dev/null 2>&1 || true
    done
  fi
fi

%postun
%systemd_postun_with_restart legalprivacy@.service

%files
%{_libexecdir}/legalprivacy/legalprivacy
%{_bindir}/legalprivacy
%{_datadir}/applications/legalprivacy.desktop
%{_datadir}/icons/hicolor/128x128/apps/legalprivacy.png
%{_datadir}/doc/%{name}/LICENSE
%{_unitdir}/legalprivacy@.service
%{_datadir}/polkit-1/rules.d/49-legalprivacy.rules

%changelog
* Fri Dec 04 2026 Ason Peikoff <ason@peikoff.net> - 2.26.1-1
- First version, for COPR. Builds the PyInstaller bundle like the release workflow.
