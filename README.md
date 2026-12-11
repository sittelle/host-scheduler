# Host Scheduler

A web interface for Linux hosts: shut down immediately, optionally wake using the RTC, and set a weekly schedule. The application runs in two containers: the web interface and scheduler run unprivileged, while an isolated helper sets the RTC device and asks systemd-logind to shut down the host cleanly. No additional service is installed on the host.

## Requirements

- A Linux host with Docker Compose, systemd-logind with `io.systemd.Shutdown.PowerOff` available over `/run/systemd/io.systemd.Login` (systemd 261 or a compatible backport), a readable host time-zone file at `/etc/localtime`, and a suitable RTC device at `/dev/rtc0`. The helper checks the logind interface at startup and before changing the RTC alarm. If the RTC device uses another path, change only the left-hand side of the `devices` mapping in the chosen Compose file; the path inside the helper remains `/dev/rtc0`.
- On older systems such as systemd 259, the explicit AppArmor fallback below can use the host system D-Bus instead. It requires `/run/dbus/system_bus_socket` and relaxes AppArmor for the helper.
- RTC wake-up requires a compatible RTC, wake-up enabled in the BIOS/UEFI, and a host capable of waking from the powered-off state. Virtual machines and some hardware do not support this. Test with physical access before relying on it.
- Neither container requires the host PID namespace, the Docker socket, or `privileged` mode. The helper contains its own `rtcwake` and uses it to set the passed-through RTC device.

## Installation

Choose **one** complete Compose file from the repository:

- `compose.yaml`: standard configuration with AppArmor enabled; requires the Varlink shutdown interface.
- `compose.apparmor-fallback.yaml`: standalone alternative for hosts such as systemd 259; uses D-Bus and disables AppArmor confinement **only for the power-helper container**. The other Compose restrictions remain in place. D-Bus or polkit may still deny a request depending on the host. This does not install software or profiles on the host.

For Docker Compose, create a private `.env` in the same directory as the chosen file:

```sh
umask 077
printf 'SCHEDULER_PASSWORD=%s\n' "$(openssl rand -hex 32)" > .env
```

Start the standard configuration with `docker compose up -d`. For the fallback, use only its file:

```sh
docker compose -f compose.apparmor-fallback.yaml pull
docker compose -f compose.apparmor-fallback.yaml up -d
```

Use the same file selection for subsequent commands such as `logs`, `pull` and `down`. When switching an existing installation between files, keep the same Compose project name so it continues to use the existing named volumes. The automatic schedule does not immediately shut down a host started outside its active hours.

For Portainer, create a stack using the contents of the chosen complete Compose file and set `SCHEDULER_PASSWORD` as a stack environment variable. Choose a stable stack name to retain the same named volumes on updates. The interface binds to the host's loopback address by default; remote access requires the SSH tunnel or HTTPS reverse proxy described below.

Open `http://127.0.0.1:8080` and sign in using the password in `.env`. There is no minimum length or other password policy. Sessions last until sign-out, for at most 12 hours, or until the web container restarts. After five failed sign-in attempts within one minute, sign-ins are temporarily blocked for all clients; this shared limit also applies behind a reverse proxy and resets when the container restarts. The container binds only to localhost by default. For remote access, use an SSH tunnel or a securely configured HTTPS reverse proxy with additional access control. HTTP does not encrypt credentials; do not expose the interface unprotected to a network or the internet. Docker administrators can see the password. When using HTTPS, set `SCHEDULER_SECURE_COOKIE=true` in `.env` and recreate the container to add the Secure attribute to the session cookie.

**Security boundary:** The web container runs as user 10001 without Linux capabilities and has no direct access to the host D-Bus or RTC device. It reaches only the helper's Unix socket through a shared Docker volume. The helper accepts shutdown requests with an optional, bounded RTC wake-up time; access to its socket therefore grants control over the host's power state.

The helper runs as root without network access and receives `CAP_SYS_TIME`, `CAP_CHOWN`, the RTC device and, by default, the host logind Varlink socket. On the explicit AppArmor fallback it instead receives the system D-Bus socket and is unconfined by AppArmor. Either socket can expose additional privileged operations if the helper is compromised; the D-Bus fallback is especially broad and could potentially compromise the host completely. A `:ro` socket mount does not prevent messages. Use trusted images only and restrict access to the interface and Docker. The helper mounts the data volume to migrate ownership from earlier installations. Keep both images up to date.

## Behaviour

The weekly schedule is disabled by default. When enabled, the application observes active windows and shuts down the host within approximately one minute after an observed window ends. Starting the host outside an active window does not immediately trigger a shutdown; if it remains on into the next active window, it shuts down at the end of that window. Restarting the web container outside an active window also resets this observation, so an already missed end is not applied retroactively. Saving a changed schedule resets the observation as well. The next active window is set as the RTC wake-up time. Each day's window must begin and end on the same day; the end can be 24:00 (midnight), but overnight windows are not supported. Use the two handles on each day’s time bar to set its start and end in 15-minute steps. Equal start and end times make a day inactive. Days not manually edited inherit the preceding day, including after saving and reloading; existing saved days from older versions are preserved as independently set days. The arrow buttons copy a day to all following days, or copy the previous or next day into it. **Clear schedule** resets the form and disables the schedule; select **Save schedule** to apply it. Previously saved times outside 15-minute steps remain unchanged until their slider is adjusted. The interface displays the host's system time, time-zone abbreviation and UTC offset. The weekly schedule uses the host's `/etc/localtime` time-zone rules, including daylight-saving changes. The file is mounted read-only into the web container as `/run/host-localtime`; if the host time zone is changed, recreate the web container so the mount reflects the new file. If the file is missing or cannot be read, the automatic schedule will not shut down the host. When upgrading, update the chosen Compose file as well as both images so this mount is present. A time zone saved by an earlier release remains in the schedule file for compatibility but is no longer used for scheduling. Start times skipped by the spring clock change are skipped; repeated times use the first occurrence. After waking, the host must boot normally and Docker must restart both containers. Wake-up is not guaranteed: compatible RTC support and power are required.

The **Shut down until next scheduled start** action shuts down immediately and programmes the next start in the saved, enabled weekly schedule, even during an active window. It refuses to shut down if the schedule is disabled or no future start is available. If the host is started manually before that time, the automatic schedule follows the same rules above. The **Shut down until** action accepts a date and time in the host time zone, up to 15 days ahead. It defaults to the next start of the saved, enabled schedule when available. A local time skipped by a clock change is rejected; for a repeated local time, the first occurrence is used. A date and time must be entered when there is no scheduled start. If setting the alarm fails, the application does not shut down. The helper checks its connection before setting an alarm, but a later shutdown refusal may still leave the newly set alarm in place. The Varlink request does not ask to skip inhibitors or permit interactive authentication. Known temporary connection failures are retried up to three attempts in total, at least one minute apart. Access denials, command failures and unknown errors pause automatic shutdown immediately; after the retry limit it is also paused. The app shows the paused or retrying state and the helper logs contain details. After fixing the cause, restart the web container or change the saved schedule to clear the pause. Restarting outside a window will not apply a missed shutdown. Manual shutdown can still be requested separately. Errors are visible with `docker compose logs`. When upgrading from the first version, the helper migrates ownership of the existing data volume and preserves the schedule. The schedule is stored in the `scheduler-data` Docker volume. Ensure local access is available before changing host or BIOS settings.

## Development and CI

Python 3.9+, Node.js 20+, Docker and Docker Compose are required; there are no Python or Node.js package dependencies. Run locally:

```sh
python3 -m unittest discover -s tests -v
node --test tests/test_bulk.js
python3 -m compileall -q app helper
docker build --target web -t host-scheduler:local .
docker build --target helper -t host-scheduler-helper:local .
./scripts/scan-images.sh host-scheduler:local host-scheduler-helper:local
docker compose config -q
docker compose -f compose.apparmor-fallback.yaml config -q
```

This repository uses the SHA-256 Git object format; CI sets `GIT_DEFAULT_HASH=sha256` for checkout. On pull requests, pushes to `main`, manual runs and a weekly schedule, GitHub Actions runs the `verify` job with tests, a syntax check, container builds and vulnerability scans. The scan fails on detected high or critical vulnerabilities, including unfixed findings. The scheduled run also checks the currently published images; it does not deploy updates. Dependabot is configured to propose weekly Docker base-image and GitHub Actions updates, provided repository settings permit it. The Trivy scanner image is pinned by digest in `scripts/scan-images.sh` and must also be kept current. After a successful check on `main`, the `publish` job builds and scans the actual images again before publishing: `ghcr.io/sittelle/host-scheduler` and `ghcr.io/sittelle/host-scheduler-helper`. Both receive a `latest` tag and a tag with the same commit SHA, identifying matching versions. For reproducible installations, use the same commit SHA on both images instead of `latest`. The visibility of each GHCR package can be checked and set to public in its GitHub package settings.
