# Backup, restore, and moving machines

Heavy Flow backs up your settings and hourly history automatically every night and checks every backup before marking it good.

## What a backup contains

Each backup is a folder named by its UTC start time (for example `20261229T042000Z`) inside the `backup` volume (`/backup`).

Included in every backup:

- **Settings and accounts (`settings.db`):** networks, devices, machine names, counting rules, user accounts with password hashes, OIDC client secret, alert URL, and audit log.
- **Hourly history (`endpoint_hourly.native.gz`, `zone_hourly.native.gz`, `exporter_hourly.native.gz`):** all three hourly tables through the last complete hour that ended at least 15 minutes before the backup ran.
- **Verification files (`schema.sql`, `days.tsv`, `manifest`):** table schema, daily record counts, and SHA-256 checksums checked before publishing.

Not included in a backup:

- **Raw flows (`default.flows` and `flows_counted`):** individual connections and client ports from recent days are too big to back up.
- **The current unfinished hour** (and the previous hour if it ended less than 15 minutes ago).
- **`.env` and the [HTTPS certificates](#https-certificates).**

**Backups contain secrets**, including password hashes, API tokens, OIDC secrets, and alert URLs. Store every copy privately (`umask 077` / mode `0600`).

## Nightly backup

Nightly backups are on by default once first-run setup is done.

- Default schedule: **04:20** in your site's time zone, keeping the last **14** good backups (plus the latest safety copy from a restore).
- Change the schedule under **Admin > Backup and restore** (turn on/off, set **At**, or change **Backups to keep** from 1 to 100).
- Click **Back up now** any time you want an extra backup (for example before an upgrade).

Heavy Flow verifies every backup by reading back all three compressed tables and comparing their per-day record counts with ClickHouse. If a retained day suddenly has fewer records than in the last good backup, the backup fails, deletes no old backups, and puts the incomplete copy in `/backup/suspect/` so you can check what happened.

## Copy a backup to another machine

A backup on the same disk disappears if that disk fails. Copy backups to a NAS or another computer regularly.

1. List the good backups in the volume:

   ```sh
   sudo docker compose exec -T worker ls -1 /backup
   ```

2. Export one backup to a private `.tar` archive (replace `20261229T042000Z` with the exact backup name):

   ```sh
   name=20261229T042000Z
   umask 077
   sudo docker compose exec -T worker tar -C /backup -cf - "$name" > "$name.tar"
   ```

3. Copy `"$name.tar"` to another machine (for example with `scp` or `rsync`) and keep its permissions restricted to your user.

## HTTPS certificates

Certificates and your own authority are in the `https` volume, not in a backup. For a public name you need nothing: a new machine gets a new certificate. For a local name a new machine makes a new authority, and every device has to trust that one again. To keep the old authority, copy it:

```sh
umask 077
sudo docker compose exec -T caddy tar -C /https -cf - caddy > https.tar
```

On the new machine, once HTTPS is on:

```sh
sudo docker compose exec -T caddy tar -C /https -xf - < https.tar
sudo docker compose restart caddy
```

`https.tar` contains the private key of the authority. Keep it as private as a password and delete copies you do not need.

## Restore a backup

Use only your own trusted backup from the same version of Heavy Flow.

1. Open **Admin > Backup and restore**.
2. Click a day in **The last 14 days**. If that day has more than one backup, pick the time from the dropdown.
3. Click **Restore this one** and confirm.

What happens while it restores:

1. Heavy Flow checks the backup's checksums, schema version, and admin account, then loads all three hourly tables into temporary staging tables and verifies every daily count before changing live data.
2. Heavy Flow creates a **safety backup** of your current state first. If that safety backup fails, the restore stops and nothing changes.
3. Heavy Flow replaces only the hours that exist in the backup (keeping newer traffic unless the backup's retention limits expire older days), updates `flows_counted` for restored hours where raw flows still match, and imports accounts, settings, audit history, and counting rules.
4. Collection keeps running. Traffic views return a temporary 503 error while tables are being replaced rather than showing half-loaded totals.
5. When the restore finishes, **everyone is signed out**. Old sessions, API tokens, and setup codes stop working. Sign back in with an admin account and password from the backup.

Wait for the restored settings to finish applying to the collector (check **Admin > Overview**) before relying on new flows. If someone saved new settings while a restore was running, Heavy Flow keeps those newer settings while still restoring accounts and hourly history.

## Going back (undoing a restore)

- **After a restore finishes:** Heavy Flow lists the safety backup it created just before the restore under **Admin > Backup and restore** (the newest backup). Select that safety backup and click **Restore this one** to put your previous settings, accounts, and hourly history back. Raw flows are not restored.
- **If a restore stops partway and needs attention:** Open **Admin > Backup and restore**. You have two buttons:
  - **Try again** (after fixing the reported problem, such as freeing disk space).
  - **Go back to how it was** to restore the safety backup made right before the failed restore started.

## Moving to a new machine

1. On the **old machine**, open **Admin > Backup and restore**, click **Back up now**, and wait until it finishes.
2. Export that backup to a `.tar` file using the command under [Copy a backup to another machine](#copy-a-backup-to-another-machine).
3. Copy the `.tar` file (and your `.env` file, if you have one) to the **new machine**.
4. On the **new machine**, install and start the same version of Heavy Flow (see [docs/install.md](install.md)).
5. Open `http://NEW-SERVER:8080/setup` (or your HTTPS name, once it leads to the new machine), paste the one-time setup code from `sudo docker compose logs web`, and create a **temporary administrator**. Skip adding devices and networks.
6. From your Heavy Flow folder on the new machine, copy the backup archive into the `backup` volume:

   ```sh
   name=20261229T042000Z
   sudo docker compose exec -T worker tar -C /backup -xf - < "$name.tar"
   ```

7. Open **Admin > Backup and restore** and wait for the list to refresh. Pick the imported backup by its time. Check the device and network counts and the history shown before clicking **Restore this one**. A newer, empty backup may belong to the new machine.
8. When the restore finishes, sign in with your real admin account from the old machine (the temporary account is replaced).
9. Update your switches, routers, and hypervisors to send flows to the new machine's LAN address, unless the new machine took over the old IP.
