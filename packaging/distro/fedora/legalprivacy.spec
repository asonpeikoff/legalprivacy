# For Fedora's official repositories: built from source, with Fedora's own Python libraries. (packaging/fedora/ holds the
# older spec for the bundled program.) Source0 is made by packaging/distro/make_source.py from the release tag; the script
# lists what it leaves out and why.
Name:           legalprivacy
Version:        2.31.0
Release:        1%{?dist}
Summary:        Believable background browsing, searches and DNS lookups
License:        GPL-3.0-only AND MIT AND CC-BY-3.0 AND CC-BY-4.0 AND CC-BY-SA-4.0 AND CC0-1.0 AND LicenseRef-Fedora-Public-Domain
URL:            https://github.com/asonpeikoff/legalprivacy
Source0:        legalprivacy_%{version}+ds.orig.tar.xz
Source1:        legalprivacy.sh
Source2:        legalprivacy.1
Source3:        legalprivacy@.service
BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
BuildRequires:  desktop-file-utils
Requires:       python3-psutil
Requires:       python3-pysocks
Requires:       python3-pyyaml
Requires:       python3-requests
Requires:       python3-selenium
Recommends:     chromium
Recommends:     chromedriver
Recommends:     tor
Suggests:       python3-paramiko
Suggests:       python3-tkinter

%description
legalPrivacy visits websites, searches and looks up names in the background the
way a person would, with a daily rhythm, pauses and return visits, so that bulk
analysis of your traffic tells much less about you. It is controlled from a
dashboard on 127.0.0.1. Visits can go through Tor to onion sites if tor is
installed.

%prep
%autosetup -n %{name}-%{version}+ds

%build

%install
install -Dpm 0755 %{SOURCE1} %{buildroot}%{_bindir}/legalprivacy
install -Dpm 0644 %{SOURCE2} %{buildroot}%{_mandir}/man1/legalprivacy.1
install -Dpm 0644 %{SOURCE3} %{buildroot}%{_unitdir}/legalprivacy@.service
install -d %{buildroot}%{_datadir}/legalprivacy
cp -pr legalprivacy %{buildroot}%{_datadir}/legalprivacy/
install -Dpm 0644 data/feeds/snapshot.json.gz -t %{buildroot}%{_datadir}/legalprivacy/data/feeds
install -Dpm 0644 data/wordlists/words.txt -t %{buildroot}%{_datadir}/legalprivacy/data/wordlists
install -Dpm 0644 profiles/example.yaml -t %{buildroot}%{_datadir}/legalprivacy/profiles
install -Dpm 0644 packaging/linux/legalprivacy.png -t %{buildroot}%{_datadir}/icons/hicolor/128x128/apps
install -Dpm 0644 packaging/linux/legalprivacy.desktop -t %{buildroot}%{_datadir}/applications
install -Dpm 0644 packaging/linux/49-legalprivacy.rules -t %{buildroot}%{_datadir}/polkit-1/rules.d

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/legalprivacy.desktop
PYTHONPATH=%{buildroot}%{_datadir}/legalprivacy %{python3} -B -m legalprivacy.launcher --help

%post
%systemd_post legalprivacy@.service

%preun
%systemd_preun legalprivacy@.service

%postun
%systemd_postun legalprivacy@.service

%files
%license LICENSE
%doc README.md docs/FEATURES.md
%{_bindir}/legalprivacy
%{_mandir}/man1/legalprivacy.1*
%{_unitdir}/legalprivacy@.service
%{_datadir}/legalprivacy/
%{_datadir}/applications/legalprivacy.desktop
%{_datadir}/icons/hicolor/128x128/apps/legalprivacy.png
%{_datadir}/polkit-1/rules.d/49-legalprivacy.rules

%changelog
* Fri Jan 01 2027 @MAINTAINER@ - 2.31.0-1
- Initial package
