# Troubleshooting

## Invalid Akvorado copy

If the worker refuses to start after an interrupted download or a full disk, check `sudo docker compose logs worker`. Docker does not refill a nonempty volume. Fix any disk problem, then run the command in the message from your install folder. It removes only the two containers that use the copy and the **validator volume**. A running collector keeps recording with its last settings.

For a project called `heavy-flow` the command looks like this. Use the exact volume name from your log:

```sh
sudo docker compose rm -sf validator worker && sudo docker volume rm heavy-flow_validator_2026.12.0_fb25b67ad494 && sudo docker compose up -d --wait
```

Never use `down -v` for this. It deletes your history and backups too.

## Nothing arrives

If no devices or flows appear in Heavy Flow:

1. Check that every container is up and healthy:

   ```sh
   sudo docker compose ps
   ```

2. Open **Admin > Devices** and check whether the sender is waiting as an unknown device. Heavy Flow drops flows from unknown addresses until you add them.
3. Check the export address and UDP port on your switch or router:
   - Use your Heavy Flow server's LAN IP address (for example `192.168.1.10`), not `127.0.0.1`.
   - Default UDP ports: `2055` (NetFlow), `4739` (IPFIX), `6343` (sFlow).
4. Check whether UDP packets reach the Linux host at all:

   ```sh
   sudo tcpdump -ni any 'udp and (port 2055 or port 4739 or port 6343)' -c 10
   ```

   If `tcpdump` sees nothing, check the switch or router config and any firewall between them and this host.
5. Check the collector logs for decode or metadata errors:

   ```sh
   sudo docker compose logs --tail=50 inlet outlet worker
   ```

6. Remember that charts leave out the current hour. If **Admin > Overview** shows **Recording** and a recent flow time, wait until the current hour ends plus a few minutes for the first totals.

## Wrong address (Docker, NAT)

Heavy Flow identifies every device by the **UDP source IP address** of each incoming packet, even for sFlow packets that contain a different agent address inside.

If **Admin > Devices** shows a Docker bridge gateway address instead of your switch or router's IP:

- Do not send flows to `127.0.0.1` or `::1` on the host. Send to the host's routable LAN address (such as `192.168.1.10`).
- Keep IPv4 end-to-end or IPv6 end-to-end so Docker does not proxy between address families.
- Avoid Docker Desktop, rootless Docker port forwarding, Docker Swarm ingress, or source NAT or a UDP relay in front of Heavy Flow. All of those can hide the sender's address.
- **Never add a Docker bridge gateway as an exporter.** Fix the route first, then check `/api/status` or `sudo docker compose logs --tail=50 outlet` to confirm the real device IP appears.

For browsers signing in: if a proxy or NAT hides every client behind one gateway address, bad password tries from one browser can slow down other browsers. Publish on the LAN address or configure `HEAVY_FLOW_WEB__TLS_HELPER` on a dedicated reverse proxy (see [docs/sign-in.md](sign-in.md)).

## Totals too high

### Traffic is counted twice

- Open **Admin > Counting** and check which devices count **Between your machines** and **To and from the internet**. Only enable two switches together if they see separate traffic and the link between them does not export flows. See [docs/counting.md](counting.md).
- Check that your switch or firewall is not exporting both directions (ingress and egress) on every port. Sample one direction only. On OPNsense with NAT, put NAT interfaces in **Egress only**.
- Traffic inside a VPN tunnel can count twice when both the inner traffic and the outer tunnel cross a counting switch.
- Traffic between two machines on a switch in different VLANs routed by an external router crosses the switch twice (out to the router and back in on the uplink), so that pair can read up to double.

### Wrong NetFlow v5 sampling rate

NetFlow v5 packs two mode bits into the top of its 16-bit sampling interval field. A device that means 1 in 10 can send `16,394`, which makes totals more than a thousand times too high.

For a confirmed NetFlow v5 sender reporting a rate above `16,383`, Heavy Flow warns you on **Admin > Overview** and **Admin > Devices** and offers a **Use 1 in N** button:

1. Check the true sampling rate on the device itself.
2. Click the suggested **Use 1 in N** button (or click **Edit**, set **Sampling rate** to **Always use mine**, and type the true rate).
3. Leave the **Rebuild** option selected and click **Save, back up and rebuild**. Heavy Flow backs up first and recounts past hours using the true rate.

If a device sends mixed or unknown protocols at a high rate, Heavy Flow warns you instead of guessing. Check the device and set **Always use mine** by hand.

## "Reads low"

**Reads low** means at least one expected device did not send flows near both the start and end of an hour, or went silent. Heavy Flow marks those hours instead of showing partial totals as complete.

- Open **Admin > Overview** or **Admin > Devices** to see which device stopped sending and when its last flow arrived.
- Flows alone cannot tell a broken device from a quiet device with no traffic during an hour.
- If you turned a device off on purpose, open **Admin > Devices**, click **Edit** on that device, click **Ignore it** (or **It is off on purpose**), and save.
- The first hour after you add a device is normally partial because recording started partway through the hour.

## Disk full

Heavy Flow warns when less than 10% of disk space remains (and **Admin > Storage** asks for at least 15% free). When the disk fills up completely, saving settings fails with `507` (`The disk is full`), backups fail, and worker jobs stop with **Needs a look**.

To recover:

1. Check disk usage on the host:

   ```sh
   df -h
   sudo docker system df
   ```

2. Open **Admin > Storage** and lower **Every flow** (`keep.raw_days`, default `30` days). Raw flows use the most disk space; hourly totals are much smaller.
3. If the disk is too full to save settings in the browser, free temporary space on the host first (for example move exported `.tar` backups to another machine, or run `sudo docker image prune`), then lower `keep.raw_days` in **Admin > Storage** (or set `HEAVY_FLOW_KEEP__RAW_DAYS` in the environment and restart).
4. Open **Admin > Overview** and click **Try again** on any job marked **Needs a look**.

## Locked out

If you forgot your admin password or hit the sign-in wait limit after too many wrong tries, reset an enabled local admin's password from the terminal on the Heavy Flow host:

```sh
sudo docker compose exec web python -m app.accounts USERNAME
```

Replace `USERNAME` with an enabled local admin's user name. This sets a new password (12 to 512 characters), ends that account's sessions and API tokens, and clears all sign-in wait holds.

- If OIDC or a reverse proxy stops working, sign in with a local admin account instead (local sign-in is always enabled).
- If the OIDC test does not work and your provider uses a certificate from a private authority, set `HF_CA_FILE` (see [OIDC sign-in](sign-in.md#oidc-sign-in-authentik-keycloak-and-others)).
- If a browser gets HTTP `401` right away over plain HTTP, make sure you are connecting from a private LAN address using a single-word host name, `.local`, `.lan`, `.home.arpa`, or a private IP address, or that `HF_WEB_ORIGIN` matches the exact address in the browser bar (see [docs/sign-in.md](sign-in.md)).

## "This hour is being counted again"

A rebuild replaces one UTC hour at a time. A restore replaces the hours in the backup and checks the counted flows a day at a time.

- While a rebuild replaces an hour, traffic questions for that time return a temporary `503`. The page says **This hour is being counted again** and retries up to five times. During restore import, all traffic questions return **Updating history. Try again shortly.** Try again after the restore finishes.
- Flow collection keeps running, and **Admin** stays open so you can watch job progress.
- If a rebuild or restore stops with **Needs a look**, open **Admin > Overview** (or **Admin > Backup and restore** for a restore), fix the reported error, and click **Try again**. A stuck restore also offers **Go back to how it was** to restore the safety backup made right before it started. Never drop the `heavyflow.replay` table by hand while a rebuild is stuck.
