# Turn on flow export on your devices

Your switch, router, firewall, or hypervisor must send traffic reports to Heavy Flow over UDP. Send them to the LAN address of your Heavy Flow machine (`192.168.1.10` in the examples below), not to `127.0.0.1`:

| Protocol | Default UDP port |
| --- | --- |
| NetFlow (v5, v9) | `2055` |
| IPFIX (v10) | `4739` |
| sFlow | `6343` |

Heavy Flow runs the same NetFlow/IPFIX decoder on ports `2055` and `4739`, so either port works for IPFIX.

## What a sampling rate is

A busy switch moves millions of packets a second. Sending a report for every packet would overload the switch CPU, so switches often look at 1 packet out of every 1,000 or 4,096 and send that sample. Heavy Flow multiplies each sample by that number.

- A sampling rate of `1` (or "off") means the device counts every packet.
- A sampling rate of `4096` means the device reports 1 packet in 4,096. Big transfers come out close to the true size, while short tiny conversations can be missed.
- Most devices put their sampling rate inside the packets they send, so leave **Sampling rate** in Heavy Flow on **The device says it**. Change it only if Heavy Flow tells you the rate is missing or wrong.

## Checked by us

We tested these three setups directly with Heavy Flow.

### UniFi gateways (IPFIX)

Checked by us on IPFIX.

1. In UniFi Network, open **Settings > CyberSecure > Traffic Logging**.
2. Turn on **NetFlow (IPFIX)** and pick **IPFIX** (version 10).
3. Enter your Heavy Flow server address (`192.168.1.10`) and port `2055` (or `4739`).
4. Leave **Engine ID** on Auto, **Sampling Mode** Off, **Timeout Rate** `5`, and **Refresh Rate** `20`.
5. Pick the networks you want to report and click **Apply**.

- **Sampling rate:** Off (1 in 1, every packet). Leave Heavy Flow on **The device says it**.
- **What it can see:** Traffic for the selected networks that passes through the gateway, such as internet traffic. It misses devices talking on a local switch, traffic routed by a Layer 3 switch, and networks you did not select. Watching high-throughput tunnels through the gateway adds CPU load on the gateway.

### Dell OS10 switches (sFlow)

Checked by us on sFlow.

Log in to the switch CLI and enable sFlow on the ports that connect to machines or uplinks. Use your Heavy Flow server address (`192.168.1.10`) and your switch's own address (`192.168.1.2`):

```text
configure terminal
sflow collector 192.168.1.10 agent-addr 192.168.1.2 6343
sflow sample-rate 4096
sflow polling-interval 300
sflow enable
interface ethernet 1/1/1
 sflow enable
exit
interface port-channel 10
 sflow enable
exit
end
write memory
```

Repeat `sflow enable` on each host port or port-channel. Enable it on a port-channel itself, not on its member ports. Never enable sFlow on a VLT interconnect or inter-switch link, and never run `sflow enable all-interfaces`, or packets crossing between switches will be counted twice.

- **Sampling rate:** `4096` (1 packet in 4,096). OS10 includes the rate in every sFlow packet, so leave Heavy Flow on **The device says it**. OS10 samples packets on ingress only, so each packet enters once.
- **What it can see:** Traffic entering enabled ports, including server-to-server, storage, same-VLAN traffic between hosts, and internet traffic crossing the uplink. It misses VM-to-VM traffic inside one hypervisor host, disabled ports, and short tiny conversations skipped by 1-in-4,096 sampling.

### VMware vSphere distributed switch (IPFIX)

Checked by us on IPFIX. Requires vCenter and a vSphere Distributed Switch (VDS).

1. In the vSphere Client, open the distributed switch and go to **Actions > Settings > Edit NetFlow**.
2. Set **Collector IP address** to `192.168.1.10` and **Collector port** to `4739`.
3. Set **Observation domain ID** to `1` (use `2` on a second distributed switch).
4. Set **Active flow export timeout** to `60`, **Idle flow export timeout** to `15`, and **Sampling rate** to `0` (off).
5. Turn **Process internal flows only** ON, and leave **Switch IP address** blank so each ESXi host sends from its own management address.
6. Edit each VM port group you want to watch, open **Monitoring**, and set **NetFlow** to **Enabled**. Leave management, storage, and vMotion port groups off unless you have a specific plan for them.
7. In Heavy Flow (**Admin > Devices**), add each ESXi host as a **Hypervisor host**. Then under **Admin > Counting**, pick its VM networks.

- **Sampling rate:** `0` (off, 1 in 1, every packet). ESXi IPFIX records do not carry a sampling rate field; if Heavy Flow says the sampling rate is missing, set **Use mine if it says nothing** to `1`.
- **What it can see:** Traffic between VMs on the same ESXi host on enabled port groups. Heavy Flow counts only `egress` records for those networks so traffic that leaves the host to a switch is not counted twice. It misses disabled port groups, containers talking inside a single VM, and VM-to-VM IPv6 or cross-VLAN traffic inside one host.

## From the maker's documentation

We did not test these devices directly. Steps come from each maker's official documentation.

### MikroTik (RouterOS)

From the maker's documentation: [Traffic Flow | RouterOS Manual](https://manual.mikrotik.com/docs/diagnostics-monitoring-and-troubleshooting/traffic-flow/).

Open a terminal on the router and run:

```text
/ip/traffic-flow/set enabled=yes interfaces=all active-flow-timeout=1m inactive-flow-timeout=15s
/ip/traffic-flow/target/add dst-address=192.168.1.10 port=2055 version=9
```

To use IPFIX instead, set `port=4739 version=ipfix`. Check that flows are being tracked with `/ip/traffic-flow/monitor duration=3`.

- **Sampling rate:** Off by default (`packet-sampling=no`, meaning 1 in 1). To sample on a busy router, run `/ip/traffic-flow/set packet-sampling=yes sampling-interval=1 sampling-space=9` (samples 1 packet and skips 9, which is 1 in 10). Check the rate in **Admin > Devices** after turning sampling on and set a manual rate if it does not match.
- **What it can see:** Traffic that passes through the router's CPU (`input`, `forward`, and `output` chains). It cannot see hardware-offloaded bridged or switched traffic, or traffic from a switch mirror port.

### OPNsense

From the maker's documentation: [Configure Netflow Exporter](https://docs.opnsense.org/manual/how-tos/netflow_exporter.html) and [Netflow Export & Analyses](https://docs.opnsense.org/manual/netflow.html).

1. Open **Reporting > NetFlow**.
2. Under **Interfaces**, select the interfaces you want to watch (usually all active interfaces).
3. To avoid double-counting traffic that goes through NAT or the firewall itself, add those interfaces to **Egress only** (see OPNsense's NetFlow guide for your setup).
4. Set **Version** to **v9** (version 5 does not support IPv6).
5. Under **Destinations**, type `192.168.1.10:2055`, press Enter, and click **Apply**.

- **Sampling rate:** None (1 in 1, every packet). OPNsense uses FreeBSD `ng_netflow` in the kernel without packet sampling.
- **What it can see:** Traffic routed through the firewall on the selected interfaces, including internet traffic and inter-VLAN traffic. It misses traffic between two devices on the same LAN switch.

### pfSense

From the maker's documentation: [Exporting NetFlow with softflowd](https://docs.netgate.com/pfsense/en/latest/recipes/netflow-with-softflowd.html) and [Firewall Packet Flow Data](https://docs.netgate.com/pfsense/en/latest/firewall/pflow.html).

On pfSense CE or Plus using the `softflowd` package:

1. Open **System > Package Manager > Available Packages** and install `softflowd`.
2. Open **Services > softflowd**.
3. Select the interfaces to watch, set **Host** to `192.168.1.10`, **Port** to `2055`, and **NetFlow Version** to `9`.
4. Save the page.

On pfSense Plus 24.03 or newer, you can use built-in **Packet Flow Data** (`pflow`) instead of `softflowd`:

1. Open **Firewall > Packet Flow Data**.
2. Turn on **Enables Packet Flow Data Tracking and Exporting** and **Enable Packet Flow tracking on all rules by default**.
3. Add an exporter with **IPFIX** pointing to `192.168.1.10` port `4739` and save. Only new connections export until old firewall states end or are reset.

- **Sampling rate:** None in the standard pfSense GUI (1 in 1, every packet).
- **What it can see:** Traffic passing through the selected firewall interfaces (for `softflowd`) or tracked by stateful firewall rules (for `pflow`). It misses local traffic that stays on a switch.

### Cisco IOS and Catalyst

From the maker's documentation: [Configuring Flexible NetFlow (Cisco Catalyst 9300, IOS XE)](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst9300/software/release/17-18/configuration_guide/nmgmt/b_1718_nmgmt_9300_cg/configuring_flexible_netflow.html).

On IOS and IOS-XE switches and routers that support Flexible NetFlow, create a record, an exporter, a monitor, and (optional) a sampler, then attach the monitor to your interfaces:

```text
configure terminal
flow exporter HF-EXPORTER
 destination 192.168.1.10
 transport udp 2055
 exit
flow record HF-RECORD
 match ipv4 source address
 match ipv4 destination address
 match ipv4 protocol
 match transport source-port
 match transport destination-port
 collect counter bytes long
 collect counter packets long
 collect timestamp absolute first
 collect timestamp absolute last
 exit
flow monitor HF-MONITOR
 record HF-RECORD
 exporter HF-EXPORTER
 exit
sampler HF-SAMPLER
 mode random 1 out-of 100
 exit
interface GigabitEthernet1/0/1
 ip flow monitor HF-MONITOR sampler HF-SAMPLER input
 end
```

Leave out the `sampler` lines if you want every packet counted on a low-traffic link. To send IPFIX instead of NetFlow v9, add `export-protocol ipfix` and `transport udp 4739` under `flow exporter`. Skip inter-switch trunks if both switches export.

- **Sampling rate:** 1 in 1 without a sampler, or 1 in N with a sampler (Catalyst 9300 allows `1 out-of 2` up to `1024`). Leave Heavy Flow on **The device says it**, then check the rate in **Admin > Devices**.
- **What it can see:** Traffic entering the interfaces where the monitor is applied. On a Catalyst switch, it sees LAN-to-LAN and uplink traffic on monitored ports. On an IOS router, it sees routed traffic only. It misses unmonitored ports and VM traffic inside one host.

### Juniper (Junos)

From the maker's documentation: [Example: Configuring sFlow Technology on EX Series Switches](https://networkingdocs.hpe.com/documentation/en_US/junos13.2/topics/example/sflow-configuring-ex-series.html) and [Configuring Inline Active Flow Monitoring to Use IPFIX Flow Templates](https://networkingdocs.hpe.com/documentation/us/en/software/junos/flow-monitoring/topics/concept/services-ipfix-flow-template-flow-aggregation-configuring.html).

On EX switches (sFlow):

```text
configure
set protocols sflow collector 192.168.1.10 udp-port 6343
set protocols sflow polling-interval 20
set protocols sflow sample-rate ingress 1000
set protocols sflow interfaces ge-0/0/0
commit
```

Repeat `set protocols sflow interfaces ...` for each host or uplink port. On a LAG (such as `ae0`), enable sFlow on the member ports instead of the LAG interface. Sample one direction (`ingress`) across edge ports so each packet is counted once, and leave out inter-switch links if both switches export.

On MX, SRX, or QFX routers (inline IPFIX):

```text
configure
set services flow-monitoring version-ipfix template ipv4-ipfix flow-active-timeout 60
set services flow-monitoring version-ipfix template ipv4-ipfix flow-inactive-timeout 15
set services flow-monitoring version-ipfix template ipv4-ipfix ipv4-template
set forwarding-options sampling instance hf-sample input rate 1000
set forwarding-options sampling instance hf-sample family inet output flow-server 192.168.1.10 port 4739
set forwarding-options sampling instance hf-sample family inet output flow-server 192.168.1.10 version-ipfix template ipv4-ipfix
set forwarding-options sampling instance hf-sample family inet output inline-jflow source-address 192.168.1.1
set chassis fpc 0 sampling-instance hf-sample
set interfaces ge-0/0/0 unit 0 family inet sampling input
commit
```

- **Sampling rate:** Set by `sample-rate ingress N` (sFlow) or `input rate N` (IPFIX), such as 1 in 1,000. Leave Heavy Flow on **The device says it**.
- **What it can see:** On an EX switch, traffic entering enabled ports. On a Junos router or SRX firewall, routed traffic on sampled interfaces. It misses local traffic that stays on another switch or inside a hypervisor host.

### Linux (`hsflowd` or `softflowd`)

From the maker's documentation: [Configuring Host sFlow for Linux (`hsflowd`)](https://sflow.net/host-sflow-linux-config.php) and [softflowd on GitHub](https://github.com/irino/softflowd).

With `hsflowd` (sFlow), put this in `/etc/hsflowd.conf` and restart `hsflowd`:

```text
sflow {
  sampling = 400
  polling = 30
  collector {
    ip = 192.168.1.10
    udpport = 6343
  }
  pcap {
    dev = eth0
  }
}
```

With `softflowd` (NetFlow v9), run on the interface you want to watch:

```sh
sudo softflowd -i eth0 -n 192.168.1.10:2055 -v 9
```

Add `-s 100` to `softflowd` if you want 1-in-100 packet sampling on a busy link.

- **Sampling rate:** `hsflowd` defaults to `link_speed / 1,000,000` (for example 1 in 1,000 on a 1 Gbps link) unless you set `sampling = N`, and reports its rate in sFlow packets. `softflowd` defaults to 1 in 1 (every packet); if you pass `-s N`, check the rate in **Admin > Devices** and set a manual override if needed.
- **What it can see:** Traffic passing the named Linux interface (such as a Linux router interface, a Docker bridge, or a KVM bridge). If the host is also plugged into a reporting switch, do not count both unless they watch separate traffic.

## Devices left out

- **Ubiquiti EdgeRouter:** Ubiquiti removed its EdgeRouter NetFlow guide from `help.ui.com`, and no official maker documentation page for `flow-accounting` was found. EdgeRouter is left out until an official page is available.
