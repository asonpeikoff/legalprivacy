# Traffic Analysis Defence — Usage Guide (Commands)

> Every command for running, checking, and managing the traffic defence, with
> examples. The user guide
> ([TRAFFIC-ANALYSIS-USER-GUIDE.md](TRAFFIC-ANALYSIS-USER-GUIDE.md)) explains what
> the defence does; this page is the command reference. Terms are defined in
> [TRAFFIC-ANALYSIS-GLOSSARY.md](TRAFFIC-ANALYSIS-GLOSSARY.md).

## Installing and starting

```bash
pip install -e '.[dev]'        # install from the repo, with dev tools
legalprivacy ui                 # web dashboard (same as double-clicking legalprivacy-launch)
legalprivacy-gui                # the desktop app (Tk)
./start-legalprivacy.sh         # Linux: start detached; --foreground to stay in front, --stop to stop
```

The dashboard answers at `http://127.0.0.1:8765` by default. Settings live in
`config.yaml` under the app folder; set `LEGALPRIVACY_HOME` to move the app folder
somewhere else.

## `legalprivacy run` — run a noise schedule

```
legalprivacy run [--profile PATH] [--once] [--dry-run] [--verbose] [--reconnect-tor]
```

Runs the noise schedule: lanes, hourly mix, budgets, pacing, the whole defence.
It runs until you stop it (Ctrl+C), and prints a per-lane, per-engine hit count
when it finishes.

| Flag | What it does |
| --- | --- |
| `--profile PATH` | Use a profile YAML file at PATH instead of the saved one. A **profile** is the saved set of settings (lanes, engines, budgets, hours). |
| `--once` | Run a single round (one hit per lane, roughly), then stop. Useful for testing. One-shot runs use a fixed clock hour so tests are repeatable. |
| `--dry-run` | Show the lanes and their remaining budgets without sending any traffic. Nothing is fetched. Use this before a real run to check the plan. |
| `--verbose` | Print more as it runs, including Tor bootstrap messages. |
| `--reconnect-tor` | Ask Tor for new circuits (a NEWNYM signal) before running, so the Tor lane starts on fresh circuits. |

Examples:

```bash
legalprivacy run --dry-run
# lane clearnet transport=... engines: search (120 left), ...
# Shows the plan, sends nothing.

legalprivacy run --once --verbose
# One round, with detail. Good after changing a setting.

legalprivacy run --profile ~/my-quiet-profile.yaml
# Run with a different profile — for example, a low-data one.

legalprivacy run --reconnect-tor
# Fresh Tor circuits, then the normal schedule.
```

If no lanes are active, `run` prints `no active lanes: enable a transport in the
profile` and exits with code 2 — enable a transport in Settings first.

## `legalprivacy ui` — open the dashboard

```
legalprivacy ui [--profile PATH] [--port N] [--no-browser]
```

| Flag | What it does |
| --- | --- |
| `--profile PATH` | Use the profile YAML at PATH. |
| `--port N` | Serve the dashboard on port N instead of 8765. |
| `--no-browser` | Do not open a browser window; print the address and let you open it yourself. |

Example:

```bash
legalprivacy ui --port 8888 --no-browser
# Dashboard at http://127.0.0.1:8888 — open it yourself.
```

## `legalprivacy doctor` — validate and probe

```
legalprivacy doctor [--profile PATH]
```

Validates your profile (bad values are reported as errors you can act on) and
probes whether each transport is healthy — plain web fetching, Tor, DNS. Run this
first whenever something looks wrong, and before relying on the defence after
changing settings. It sends only probe traffic, not noise.

```bash
legalprivacy doctor
legalprivacy doctor --profile ~/my-quiet-profile.yaml
```

## `legalprivacy tor` — manage the app's private Tor

```
legalprivacy tor status | start | install | newnym [--profile PATH]
```

| Command | What it does |
| --- | --- |
| `tor status` | Show whether the app's Tor is running and bootstrapped. |
| `tor start` | Start the app's private Tor (installing it first if needed and allowed). |
| `tor install` | Install Tor for the app to use. |
| `tor newnym` | Ask Tor for new circuits (same as `--reconnect-tor` on `run`). |

Tor is the app's private copy, managed by the app; it is not your system Tor, and
the noise never leaves it running after a command ends — `run` stops its Tor when
the command ends.

## `legalprivacy relay` — community relay and bridges

These are for running a Tor relay or collecting bridges, not for the noise itself.

```
legalprivacy relay gen [--bridge] [--nickname NAME] [--contact EMAIL]
                       [--bandwidth 5Mbit] [--out torrc]
legalprivacy relay gen-client [--type snowflake|obfs4] [--out torrc.client]
legalprivacy relay bridges
legalprivacy relay doctor
```

| Command | What it does |
| --- | --- |
| `relay gen` | Generate a non-exit relay `torrc` (configuration file). `--bridge` makes a bridge instead of a middle relay. Nickname is 1–19 letters/numbers. |
| `relay gen-client` | Generate a client `torrc` with bridges, of type `snowflake` (default) or `obfs4`. |
| `relay bridges` | Display collected Tor bridges and how to use them. |
| `relay doctor` | Check the relay setup. |

## Other commands

`legalprivacy macspoof ...` — MAC address spoofing (see `docs/MAC.md`). The full
command list is in `legalprivacy --help`; `legalprivacy <command> --help` shows
one command's flags.

## Testing and checking your setup

```bash
python -m pytest -q             # the whole test suite; must pass
python -m pytest -q tests/test_scrape.py   # one area while you work
ruff check .                    # lint; CI runs this too
legalprivacy run --once --dry-run   # one headless round, nothing sent
legalprivacy doctor             # what is installed and working
```

Tests never touch the network on their own. If you change a default, saved
`config.yaml` files keep old values — a new default alone reaches only new
installs, so a one-time migration is needed (see `AGENTS.md` in the repo root).

## Quick recipes

**"I just installed it — is it working?"**

```bash
legalprivacy doctor
legalprivacy run --once --verbose
legalprivacy ui
```

Then press **Send a test visit** on the dashboard and check the Proof tab.

**"I am on a metered connection."** Set a data cap and low-data mode in Settings,
use a quiet profile, and check the plan first:

```bash
legalprivacy run --profile ~/quiet.yaml --dry-run
```

**"Tor looks down."**

```bash
legalprivacy tor status
legalprivacy tor newnym
```

Then press **Test Tor** on the dashboard (onion-only — a success clears the alarm).

**"I want to see what a run would do, without sending anything."**

```bash
legalprivacy run --dry-run
```
