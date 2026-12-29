# Running the Compose install

## Exporter identity

Use a routable LAN address, not localhost. The inlet uses the UDP sender, even for sFlow with a different agent address. On Linux, Docker's same-family destination NAT keeps the source. The bridge has IPv6 so Docker does not need an IPv6 to IPv4 proxy. On Engine 29 we saw the original IPv4 from another machine, and the original IPv4 and IPv6 when sending to the host's own non-loopback addresses. Sending to `127.0.0.1` or `::1` instead gave the bridge gateway. Never register that address as an exporter.

A relay, source NAT or a userland proxy can hide the sender. Avoid rootless forwarding, Docker Desktop and Swarm ingress. Check `/api/status` or `sudo docker compose logs outlet` before relying on the counts. Use a direct route if you see the gateway. UDP is not authenticated.

## What changes when you save

The web service writes a settings revision and an apply job in one SQLite transaction. Only the worker administers ClickHouse. The orchestrator owns its `default` database objects. The outlet can read source data for the materialized views and insert into its input tables. Web has only the restricted reader and cannot reach the collector network.

The worker renders a standalone file and checks it offline with the same pinned Akvorado binary. Docker fills the `validator` service's empty volume from `/usr/local/bin` in the official image. The service runs Docker's init instead of the unchecked program. The worker mounts it read-only at `/validator`, without Docker's automatic copy. It verifies the SHA-256 for its architecture before starting. [Repair a damaged copy](troubleshooting.md#invalid-akvorado-copy). Changing the collector pin changes the volume name too. An image mount would require the [containerd image store](https://docs.docker.com/engine/storage/image-mounts/), not the default on Engine 28.

The `signal` container only tracks the process and asks it to stop. Both containers run as uid 10001 without capabilities. The **outlet joins the signal helper's PID namespace**, not the reverse. In the other direction Docker sometimes tried to rejoin the namespace while the outlet was still restarting and left the helper stopped. The helper has no network, settings store, administrative password or backup volume.

The worker syncs and replaces the checked file, asks the helper for TERM and waits for an outlet started after the write to pass its health check. After three unsuccessful attempts it restores the previous file and reports any rollback error. A crash can cause a second restart, but the job remains on disk. The inlet stays up. UDP, lost templates and replays around a crash can still mean gaps or repeats.

The web and worker services must use the same managed environment. The default site zone is UTC. DB-IP Lite supplies AS numbers and the orchestrator maintains the name dictionary. The worker checks for a new ASN file daily while enabled. A failed download keeps the old file. Updates are off by default.

NetFlow v5 packs two mode bits into its sampling interval. If a device sends only v5 and reports a rate above 16,383, Admin suggests the interval without those bits. Check it against the device before saving an override. Nothing changes until you save. Rebuild the affected hours to correct past totals. Unknown or mixed protocols get a warning instead.

## While history changes

A rebuild skips empty hours and leaves at least two hours clear of raw expiry. It includes the running hour, but waits until 15 minutes after the hour ends. Other jobs can run in the meantime. Only questions that include the hour being replaced need to wait, and the page tries again automatically.

A restore checks all three hourly copies before changing the site. Traffic requests return 503 during import. The worker recalculates counted flows for complete raw hours inside the same safe window, and finishes any recent hours when due. Neither job stops collection.

Admin remains available. If a job needs attention, fix the reported problem and retry it before other jobs can run. Settings saved meanwhile apply afterwards. A save during restore keeps the newer settings document instead of the archived settings. Restore still replaces accounts and signs everyone out.

## Back up and restore

The worker saves SQLite and the three hourly tables through the last hour that ended at least 15 minutes ago. The default is 04:20 site time, keeping 14 copies. A drop in retained daily record counts stops publication and pruning. **No raw flows. Backups contain secrets**, including old values. Keep a private copy off this machine.

Run a backup in Admin. Use its exact name to copy it:

```sh
name=20261201T092000Z
umask 077
sudo docker compose exec -T worker tar -C /backup -cf - "$name" > "$name.tar"
```

Use only your own trusted archive from the same version. On a fresh installation, create a temporary administrator first. The worker first makes a verified safety backup of what remains, even if records are missing. It does not use that copy as the baseline for nightly loss checks. If the safety backup fails, restore stops. To import a copy from another machine, put the archive in the project folder and copy it into the volume:

```sh
name=20261201T092000Z
sudo docker compose exec -T worker tar -C /backup -xf - < "$name.tar"
```

Select the copy after the list refreshes. Restore verifies the manifest, reads the data into staging tables, checks the daily counts, replaces only the hours in the copy using the saved retention settings, then imports the accounts, settings, audit and counting history. It does not execute saved SQL. Sign in with an administrator from the backup. Existing sessions, API tokens and setup codes no longer work. Wait for the restored settings to apply before sending traffic. Raw flows are not restored. The restored retention limits apply immediately, including to traffic since the backup. Expired days may disappear during import. To undo the restore, restore the safety copy named on the job. It contains settings and hourly history, not raw data.

## Smoke test

To build locally from the source tree, run `docker compose -f compose.yaml -f compose.build.yaml up -d --build --wait`. Use both files for subsequent commands too. This keeps local builds separate from release tags.

Run `python3 dev/compose_smoke.py HOST_LAN_IPV4` on a disposable Linux Docker host as a user with Docker access. It needs Python 3, Docker Compose, TCP 80 and 443 on that IP, 48080 on loopback, UDP 42055/44739/46343 on that IP and access to the registries, PyPI and DB-IP. It creates a separate project, sets up an admin over container loopback, sends IPFIX, adds the detected address and checks that records arrive. Then it switches to HTTPS and checks that Caddy is the only way in. It removes its project and volumes on exit. Do not use a release runner for unreviewed code.
