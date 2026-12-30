# Running legalPrivacy in Docker (home server, NAS, Raspberry Pi)

The image includes Chromium (real-browser noise) and Tor (optional .onion noise).
It also includes Tor's IPv4 and IPv6 country databases for country exclusions.
Pull a new image or rebuild locally to update these files. Settings live in the Docker volume.

**Before you start:** By default, the dashboard starts a [public Tor relay](#public-tor-relay).
The supplied Compose file does not publish its port. This does not prevent the relay from starting
or contacting the Tor network.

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
replace `latest` with its full tag, for example `v2.29.0`. To update, run `docker compose pull`,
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
