# Install Heavy Flow

Use Linux Docker Engine 28+ with Compose 2.40+ on amd64 (AVX2) or arm64. The arm64 images have been tested under QEMU, not on native hardware. Allow 4 GiB for the containers plus room for Docker and the OS. Disk use depends on traffic. Start on a trusted LAN. Restrict UDP 2055, 4739 and 6343 to your exporters upstream. Docker can bypass UFW.

## No Docker yet?

On fresh Ubuntu 24.04, use [Docker's packages](https://docs.docker.com/engine/install/ubuntu/):

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker compose version
```

## Start

Download `heavy-flow-install.tar.gz` and `heavy-flow-install.tar.gz.sha256` from the same [release](https://github.com/gcs8/heavy-flow/releases/latest). In the download folder:

```sh
sha256sum -c heavy-flow-install.tar.gz.sha256
tar xzf heavy-flow-install.tar.gz
cd heavy-flow
sudo docker compose up -d --wait
sudo docker compose logs web
```

Open `http://SERVER:8080/setup` with the server's private address or LAN name. HTTP is not encrypted. Keep the port on a trusted network, restrict it upstream and choose a unique password. To publish on just one address set `HF_WEB_BIND` in `.env` to that address followed by a colon. See [Turn on HTTPS](sign-in.md#turn-on-https) for encryption with two lines in `.env`, now or later, and the [sign-in rules](admin-api.md) for allowed names.

The stack starts with no devices. Create the administrator using the one-time code, then send NetFlow to UDP 2055, IPFIX to 4739 or sFlow to 6343 on the host's LAN address. Add the sender in Admin. Check its UDP source address and sampling rate first. Rejected records cannot be recovered. The first enabled switch or gateway counts by default. Other devices are watched, not counted, until you assign them traffic. Charts omit the current hour.

## The setup page, step by step

### 1. Make the first account

Find `Heavy Flow setup code (15 minutes)` in the output of `sudo docker compose logs web`.

1. Paste the code into **One-time code**.
2. Choose a user name (letters, digits, dot, underscore, and hyphen only).
3. Choose a password of at least 12 characters that you use nowhere else.
4. Click **Make the account**.

Heavy Flow sets the site's time zone to match your browser. You can change it later under **Admin > Limits**.

If 15 minutes pass before you finish, generate a new code in the terminal:

```sh
sudo docker compose exec web python -m app.accounts
```

### 2. Add your first device

Turn on flow export on your switch, router, or hypervisor and point it at this machine's LAN address (`2055` for NetFlow, `4739` for IPFIX, `6343` for sFlow). See [devices.md](devices.md) for device steps.

The **Devices** page refreshes every few seconds. As soon as packets arrive, the sender appears in the list with its IP address and protocol:

1. Give the device a clear name.
2. Pick its role: **Switch**, **Router or firewall**, or **Hypervisor host**.
3. Leave **Sampling rate** on **The device says it** unless your device does not include its rate or reports the wrong one.
4. Click **Add this device**.

The first switch or router you add starts counting right away. If you are not ready to configure a device yet, click **Skip for now**. Any device that sends later waits for you under **Admin > Devices**.

![Setup detects a switch and router and asks for the switch name and sampling rate](pictures/setup.png)

### 3. Name your networks

Heavy Flow lists the private address ranges it has seen so far and counts how many machines appeared in each range.

1. Type a name for each range you recognize (such as `Home`, `Servers`, or `Cameras`).
2. Edit a range if your real subnet is wider or narrower than `/24` (for example `192.168.1.0/24`).
3. Leave a range blank if you do not want to name it yet. Its traffic still counts and shows under **Unmapped**.
4. Click **Keep these**, or **Skip for now** to name networks later in **Admin > Networks**. If you name your first ranges during the first hour of recording, setup queues a backup and rebuild for that hour. The rebuild waits until 15 minutes past the hour.

In **Admin > Networks**, renaming a network changes its label on past charts too. Editing its ranges is different: **Only from now on** leaves stored hours alone. **Save, back up and rebuild** reassigns addresses in the displayed period using the ranges and sampling overrides in effect when each hour is rebuilt. The most specific matching range wins. If you remove a range, addresses without another match return to their built-in class, such as **Unmapped**. The original flows never change.

### 4. Done

The **Done** screen confirms that recording is running and tells you when the first hourly total will appear. Click **Open Mix** to view traffic or **Go to Admin** to adjust settings.

## First numbers after a full hour

Heavy Flow draws complete hours only. The hour that is still running is never part of a chart.

- Right after you add a device, **Devices** shows `Waiting for its first flows, up to a minute`.
- Once flows arrive, **Mix** shows `Recording` and `The first total is there soon after ...` with the top of the next hour.
- Wait until that full hour ends, plus a few minutes for late flows to settle. Mix, Explore, Host, and Year then show your first numbers.
- "Usual" baseline comparisons need about a week of recording before they appear.

![Admin overview with two devices recording, disk use and the latest backup](pictures/admin.png)

## Upgrade

[Back up first](backup.md) and wait for verification. Put the new install archive and checksum beside the existing `compose.yaml` and run the commands in that folder. This works for a locally built install too. Keep your `.env`, project name and volumes. Remove any old `HF_IMAGE` override and stop using build overrides. The archive replaces the supplied files under `install/`; keep custom collector settings separately with `HF_CONFIG`.

```sh
sha256sum -c heavy-flow-install.tar.gz.sha256 &&
tar xzf heavy-flow-install.tar.gz --strip-components=1 &&
sudo docker compose pull &&
sudo docker compose up -d --force-recreate --wait
```

Recreating the containers picks up changes to mounted files. Never use `down -v` for an upgrade: it removes the data and backups. Do not point a managed install at an existing external database.

Recording pauses for about a minute while the containers restart. That pause shows as a short gap in your charts.

## Remove

To stop Heavy Flow and keep all data, settings, and backups on disk:

```sh
sudo docker compose down
```

To remove the containers and permanently delete all flow history, settings, accounts, and backups:

```sh
sudo docker compose down -v
```

Turn off flow export on your switches, routers, and hypervisors so they stop sending UDP traffic to this machine.

[Source addresses, backup, restore and testing](compose.md) · [Managed API](admin-api.md)
