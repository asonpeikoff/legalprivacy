# Running legalPrivacy in Docker (home server, NAS, Raspberry Pi)

The image includes Chromium (real-browser noise) and Tor (optional .onion noise).
It also includes Tor's IPv4 and IPv6 country databases for country exclusions.
Pull a new image or rebuild locally to update these files. Settings live in the Docker volume.

**Before you start:** By default, the dashboard starts a [public Tor relay](#public-tor-relay).
The ordinary Compose file does not publish its port. This does not prevent the relay from starting
or contacting the Tor network. The separate [VPN examples](#vpn-routing) block automatic relay starts.

## Choose an image

**Prebuilt image (Linux amd64 and arm64).** No source checkout is necessary. Save this as `compose.yaml`
in an empty directory. Set `TZ` to your time zone. To keep the public relay off at startup, uncomment
the indicated line before starting the container.

```yaml
services:
  legalprivacy:
    image: ghcr.io/asonpeikoff/legalprivacy:latest
    restart: unless-stopped
    ports:
      - "127.0.0.1:8765:8765"
    volumes:
      - legalprivacy-data:/data
    shm_size: "1gb"
    environment:
      TZ: "Etc/UTC"
      # LEGALPRIVACY_RELAY_AUTOSTART: "0"
volumes:
  legalprivacy-data: {}
```

`latest` follows the latest stable GitHub release with a published image. To stay on one release,
replace `latest` with its full tag, for example `v2.30.0`. To update, run `docker compose pull`,
then `docker compose up -d`.

**Local build.** The project's `docker-compose.yml` still builds the image from the source tree.
Run `docker compose up -d --build` to rebuild after a source update.

**Switch an existing installation.** In your existing service, remove `build: .` and change only
`image:` to the prebuilt image above. Keep the project name, settings, ports and volume at `/data`.
Do not remove the volume. It holds your settings and Tor keys. To keep settings across version
changes, select **Keep my settings when legalPrivacy updates** before updating.

## Start the dashboard

```sh
docker compose up -d
docker compose logs legalprivacy          # shows the dashboard link with its token
```

Open the printed link (`http://127.0.0.1:8765/?t=…`) on the same machine.

## Things to know

- **The dashboard stays private.** It is published to `127.0.0.1` on the host only. To reach it
  from another computer, use an SSH tunnel (`ssh -L 8765:127.0.0.1:8765 your-server`), not a
  public port. Keep both sides of the port mapping the same (8765:8765): the dashboard only
  answers to its own address.
- **Set your time zone** (`TZ` in your Compose file, e.g. `America/New_York`). Noise follows
  local hours, active hours and the day/night curve.
- **DNS.** Inside a container, "your normal DNS" goes through Docker's resolver, which forwards
  to the host's. On Linux, `network_mode: host` makes lookups and traffic look exactly like the
  host's own (and lets "Your own activity" see the host's traffic). Remove the `ports:` section
  if you use it.
- **Chromium's own sandbox is off** inside the container (`LEGALPRIVACY_NO_SANDBOX=1`): the container
  is the sandbox. It runs as an unprivileged user.
- **Public relay.** To prevent automatic starts, uncomment `LEGALPRIVACY_RELAY_AUTOSTART: "0"`
  under `environment` before you run `docker compose up -d`. This works with a new or existing
  settings volume. It does not block a manual start or turn off Tor browsing. Remove the variable
  and run the same command to use the saved preference again.
- **Memory.** Chromium needs `shm_size: 1gb` (set in the compose file) and about 500 MB of RAM.

## VPN routing

Choose one of these **instead of** the ordinary Compose file. Both build this checkout and use a separate
Compose project, `legalprivacy-vpn`, with its own settings and Tor keys. They do not change the host's
routes, start a public relay, or need a forwarded port for Tor browsing. Stop any other dashboard using
host port 8765 first. Use current Docker Compose with
[!reset](https://docs.docker.com/reference/compose-file/merge/#reset-value), and a Docker host with `/dev/net/tun`.

| Files | Tor client and optional relay | Local web requests, browsers and DNS |
| --- | --- | --- |
| `docker-compose.vpn.yml` | Gluetun | Ordinary Docker network |
| Add `docker-compose.vpn-all.yml` | Gluetun | Gluetun, **not** Tor |

For ordinary traffic only, use the second option and keep Tor browsing off. A remote machine or a
browser on another device is **not** routed by this setup. The all-traffic option won't send visits to
the paired Firefox plugin. Disable independent searches in any host extension if you don't want them.

### Start with Gluetun

1. Create a private **provider settings file outside this checkout** following the
   [Gluetun provider guide](https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers).
   Put only your provider and tunnel settings there, one `NAME=value` per line, and restrict access to
   your user. Use a dedicated tunnel, not a port already assigned to another program. Don't paste keys
   into the dashboard, source tree or command line. Avoid sharing `docker compose config` output: it can
   include credentials.
2. From this checkout, set the path and select **one** file list. Keep the same list for later commands.

   ```sh
   export GLUETUN_ENV_FILE="$HOME/.config/legalprivacy/gluetun.env"
   # Tor only:
   export COMPOSE_FILE=docker-compose.vpn.yml
   # OR Tor and the dashboard's ordinary traffic (Linux or macOS):
   # export COMPOSE_FILE=docker-compose.vpn.yml:docker-compose.vpn-all.yml

   docker compose config --quiet
   docker compose up -d --build
   docker compose ps
   docker compose logs legalprivacy
   ```

3. Use the private dashboard link in the log. Check the Tor tab for the two routes and VPN status.
   To stop this stack, use `docker compose down` with the same environment; don't add `-v` unless you
   intend to delete settings and keys. When switching modes, stop the old stack first. Keep the file list
   with your deployment: running just the ordinary file later creates a different, unprotected setup.

**What protects traffic:** the selected containers share Gluetun's network, including its
[firewall](https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/firewall.md). Leave it on.
Don't add bypass routes, host networking, a LAN DNS server or a host proxy. System DNS in those containers
uses only the VPN's [local resolver](https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/dns.md)
at `127.0.0.1`. Explicit DNS requests to other resolvers still use the container's network. The dashboard
port is published only on host loopback, by Gluetun in all-traffic mode. Never forward it from the VPN.

The health probe reads `http://127.0.0.1:9999/` inside the VPN network. A failed probe stops the Tor
client and relay, and pauses ordinary noise if the dashboard shares that network. On recovery the app
resumes what was requested. The dashboard and Tor service share a private socket folder, **not** a
Docker socket or a Tor control password. Losing that connection stops both Tor processes; no local Tor
is substituted. Gluetun can take a few minutes to report a dead tunnel. Until then the dashboard still says
ready and visits simply fail, because the firewall already blocks them. Use the dashboard rather than `legalprivacy tor start` or a Tor-enabled `legalprivacy run`.
Paste trusted bridge lines if needed. The dashboard won't test bridges directly, provide Tor DNS or
launch a separate Tor Browser in this mode.

A healthy probe alone does **not** verify the route or block leaks. The firewall must cover in-flight
requests, updates and other background work. Before relying on it, check egress and DNS for each selected
network and verify that both stop working if the tunnel goes down while the containers remain running.
If the Tor service is not answering, check `docker compose ps`, Gluetun health and the `tor-link` volume.
After replacing the VPN container, recreate its network-sharing services together.

### Optional VPN relay

Skip this for browsing. Only continue if the VPN provider permits a relay and supplies **one dedicated
inbound TCP port** on its public address. The ordinary router instructions below do not apply. A public
middle relay advertises an address, carries other people's traffic and needs stable connectivity. It is
never an exit. Do not reuse an existing forward, publish an ORPort on the host, or open your home router.

For [Gluetun port forwarding](https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/port-forwarding.md),
create a private [control-server role](https://github.com/qdm12/gluetun-wiki/blob/main/setup/advanced/control-server.md)
outside the checkout. Give it only this route, replacing the placeholder with a fresh Gluetun API key:

```toml
[[roles]]
name = "legalprivacy"
routes = ["GET /v1/portforward"]
auth = "apikey"
apikey = "REPLACE_WITH_PRIVATE_KEY"
```

Save the same key alone in a separate private file readable by the container's `legalprivacy` user.
Add an override like this with your actual **absolute paths**. Append its filename to `COMPOSE_FILE`
with a colon and run `docker compose up -d` again. The override intentionally replaces the base file's
`VPN_PORT_FORWARDING: "off"`; putting `on` in the provider file alone does not enable it.

```yaml
services:
  gluetun:
    environment:
      VPN_PORT_FORWARDING: "on"
    volumes:
      - /absolute/private/config.toml:/gluetun/auth/config.toml:ro
  tor:
    command: [python, -m, legalprivacy.cli, relay, serve, --socket-dir, /run/legalprivacy,
              --gluetun-key-file, /run/secrets/gluetun-key]
    volumes:
      - /absolute/private/gluetun-key:/run/secrets/gluetun-key:ro
```

Only the Tor service reads the key. It requests `GET /v1/portforward` on `127.0.0.1:8000` with
`X-API-Key`. No control port is published. A missing key, rejected request, multiple ports or service
port conflict leaves the relay off. Confirm the port in the Tor tab, review the checklist and choose
**Start relay**. Wait for Tor itself to confirm reachability. A changed port restarts only the relay;
a lost assignment stops it until a valid one returns. **Stop relay** cancels that request. The saved
home ORPort isn't changed. Both examples set `LEGALPRIVACY_RELAY_AUTOSTART=0`. Only change it to `1`
if you want the saved relay startup preference to apply, including on a new installation.

### Another VPN

Replace `gluetun` with a service providing the same isolated network, local DNS and fail-closed firewall.
Adapt the network references, dependency health check and dashboard port mapping. Set `--health` on
`relay serve` to a URL such as `http://127.0.0.1:9000/ready` that returns exactly HTTP 200 only when the
tunnel is up. In all-traffic mode set `LEGALPRIVACY_VPN_HEALTH` on the dashboard to that URL as well.
The probes don't follow redirects or use environment proxies. These settings do not create a VPN.

Keep `LEGALPRIVACY_TOR_SIDECAR=/run/legalprivacy` on the dashboard. Share that directory only between
these two services, owned by their matching user with mode `0700`, read-only on the dashboard side.
Use separate `/data` volumes. If the provider forwards a port, use **one** of `--port-file /path/to/port`
(a single decimal port, cleared when withdrawn; mount the parent directory read-only for atomic updates)
or `--port NUMBER` (a permanent assignment only). Without either, browsing works and the relay stays off.

## Run several people in one container

Use one dashboard and one `/data` volume for a [named household](FEATURES.md#named-household).
Each person can run a browser at the same time. Check available memory and the daily data cap first.

1. Back up each installation. Keep the container with the network and public relay settings you want.
2. In that dashboard, open **Settings**. Find **Named household**. Select **Edit** to give the first person
   a distinct name. If the random household is on, turn it off.
3. Make a copy of the other installation's `config.yaml` without secrets. Use a trusted connection.
   **Import person** sends the file to the dashboard for preview. It does not transfer accounts,
   cookies, browsing history, Tor keys or relay settings.
4. Check the name, hours, interests and search engines. Select **Save person**.
5. Check both people on the dashboard during their active hours. Check the relay separately in **Tor**.
   Only then retire the other container. Keep its volume for rollback.

Do not share a writable volume between containers. To undo the change, disable the additional
person before you restart the other container.

## Container health

Every five minutes, Docker checks the dashboard over HTTP inside the container. The check reads the
dashboard token from the settings volume. It does not print the token or make a test visit.

- **Healthy**: the dashboard reports `running` or `idle`. Setup, an update prompt, a pause, a quiet
  hour or the daily data limit can leave the app idle. No recent visit is required.
- **Unhealthy**: repeated checks failed. Check the dashboard and its log. A missing token, a dashboard
  that does not answer correctly or a `degraded` response fails the check. A watchdog alarm, a missing
  noise runner that should be running, or an error from the active Tor client or enabled relay can
  cause a degraded response.

If you change the dashboard port inside the container, also set the health check port. For example,
for port 8766, add this setting under `services.legalprivacy`:

```yaml
healthcheck:
  test: ["CMD", "python", "-m", "legalprivacy.healthcheck", "8766"]
```

## Public Tor relay

A middle relay carries other people's encrypted Tor traffic. It is never an exit. A public relay
lists your IP address in Tor's directory and uses bandwidth in both directions. The relay runs
separately from your own Tor browsing. Stopping the noise does not stop the relay.

To turn it off, open **Tor → Contribute to Tor: run a relay**. Clear **Start the relay when this
app opens**. If the relay is running, select **Stop relay** too. Check this setting after a reset.

To make a public middle relay reachable with the supplied Compose file:

1. In the Tor tab, check the relay checklist, speed limit and **Port (ORPort)**. Use a port you
   can forward. The example uses TCP 9001. If you change relay settings, apply them with the
   start or restart button.
2. In your Compose file, edit the existing `ports` list under `services.legalprivacy`.
   Keep the dashboard on loopback. Use the same ORPort inside and outside the container.

   ```yaml
   ports:
     - "127.0.0.1:8765:8765"
     - "9001:9001/tcp"
   ```

3. Run `docker compose up -d`. Keep the existing `/data` volume. It holds the relay identity.
4. Allow inbound TCP 9001 through the host firewall. If your router uses NAT, forward TCP 9001
   to the Docker host. Do not forward the dashboard, SOCKS or control ports.
5. Check the relay log in the Tor tab. Look for Tor's message that the ORPort is reachable
   from outside. A healthy container or 100% bootstrap does not confirm inbound reachability.

If the check fails, compare the ORPort with the Compose mapping and the firewall and router
rules. If your provider puts you behind carrier-grade NAT, ask whether you can receive inbound
connections. With host networking, omit the port mappings and protect the dashboard with the
host firewall: the image listens on all interfaces.

## Raspberry Pi

Use a 64-bit OS (Raspberry Pi OS 64-bit or Ubuntu) and Docker. The same `docker compose up -d`
starts the arm64 image or builds it locally (Python, Chromium and Tor are all available for arm64). A Pi 4 or 5
with 2 GB+ is comfortable; on a Pi with less, set the browser to "Off" in Settings → Realism
and rely on no-browser HTTPS fetches and DNS noise.

## Publishing images (maintainers)

When the Docker image workflow first enters `master`, it builds the latest published stable release.
After that, the release workflow calls it after creating each stable GitHub release. Both Linux
architectures must pass a dashboard check before either gets a release tag. The check disables the
relay and uses a container with no external network. The image includes build provenance and a
software bill of materials. Pull requests can test the image but cannot publish it.

After the first publication, a package administrator must [make the package public](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)
so users can pull without credentials. Verify with a signed-out pull. To rebuild the latest stable
release without creating a new tag in Git, run the **Docker image** workflow manually on `master`.
It builds from the release tag, not from unreleased changes. To retry an older failed image build,
rerun the failed jobs in its release workflow. Only the current GitHub release can update `latest`.

## Not included

- **Home Assistant add-on.** Home Assistant OS only runs add-ons built on its own base images,
  which this sandbox couldn't build or test. Running the compose file on any Docker host on the
  same network covers the same need.
