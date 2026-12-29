# Heavy Flow

Heavy Flow is a self-hosted site that shows what talks on your network and how much. Your switch, router, or hypervisor sends NetFlow, IPFIX, or sFlow reports to it. Heavy Flow turns those reports into hourly totals per machine and per network, keeps them for a year or more, and displays them in a browser.

![Mix view showing network traffic tracks](docs/pictures/mix.png)

Try the [read-only demo](docs/demo.md) with `docker compose -f demo.yaml up`. Open [127.0.0.1:8088](http://127.0.0.1:8088) to explore [a year of made-up traffic](docs/pictures/year.png).

## What you need

- A Linux machine running Docker Engine 28+ and Docker Compose 2.40+ on `amd64` (with AVX2) or `arm64`
- At least 4 GiB of RAM for the containers, plus room for Docker and the OS
- A switch, router, firewall, or hypervisor that exports NetFlow, IPFIX, or sFlow over UDP

## Start

Download `heavy-flow-install.tar.gz` and `heavy-flow-install.tar.gz.sha256` from the same [release](https://github.com/gcs8/heavy-flow/releases/latest). In the download folder:

```sh
sha256sum -c heavy-flow-install.tar.gz.sha256
tar xzf heavy-flow-install.tar.gz
cd heavy-flow
sudo docker compose up -d --wait
sudo docker compose logs web
```

Find the one-time setup code in the log output, then open `http://SERVER:8080/setup` in your browser. See [Install Heavy Flow](docs/install.md) for the full walk-through.

## What it can and cannot see

Heavy Flow can see:

- Which machines talk to each other, how many bytes and packets move, and which service ports they use
- Totals per network and to and from the internet, including internet provider names (AS numbers)
- Individual connections and client ports for recent days (30 days by default)

Heavy Flow cannot see:

- Packet contents, web addresses, file names, or DNS queries
- Traffic that never passes a reporting device, such as two machines plugged into an unmanaged switch
- Traffic between virtual machines on the same host, unless that hypervisor exports flows too
- Many short or small conversations when a switch samples 1 packet in 4,096 (large transfers average out, small ones can be missed)
- The hour that is still running (charts show complete hours only)

Traffic inside a VPN tunnel can appear twice if both the inner traffic and the outer tunnel cross a reporting switch.

## Documentation

- [Install and first run](docs/install.md)
- [Turn on export on your devices](docs/devices.md)
- [How counting works](docs/counting.md)
- [How the hourly tables work](docs/how-it-works.md)
- [Sign-in, OIDC, and reverse proxies](docs/sign-in.md)
- [Backup, restore, and moving machines](docs/backup.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Settings reference](docs/settings.md)
- [Running the Compose stack](docs/compose.md)
- [External mode (without managed setup)](docs/external.md)
- [UI](docs/ui.md) · [API](docs/api.md) · [Admin API](docs/admin-api.md) · [Metrics](docs/metrics.md) · [Releasing](docs/releasing.md) · [Licensing](docs/licensing.md)
