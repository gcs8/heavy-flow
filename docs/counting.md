# How counting works

Heavy Flow keeps flows from every device you add, but it marks only chosen devices as **counted** for each kind of traffic. That way one packet is counted once, even when two or three devices see it.

You can still look at an uncounted device on its own in **Explore** by picking it in the exporter filter. Heavy Flow marks those answers as not counted.

In the [demo](demo.md), choose **Internet** for side B and group by the hosts on side A. The switch counts the traffic. The router sees it too, but its reports do not add to these totals.

![Explore compares each machine's uploads and downloads, including a camera uploading at night](pictures/explore.png)

Open [camera-1 in Host](pictures/host.png) to see its internet uploads separately from the video sent to the local recorder.

## Why one packet is counted once

Suppose your laptop downloads a 1 GB file from the internet. The packets pass through your router first, and then through your switch on the way to your laptop. If Heavy Flow added the router's numbers and the switch's numbers together, a 1 GB download would show up as 2 GB.

```text
Internet
   |
   v
[ Router ]  <-- sees the 1 GB download (watched, not counted)
   |
   v
[ Switch ]  <-- sees the 1 GB download AND PC <-> NAS (counts)
  /   \
[PC]  [NAS]
```

Heavy Flow avoids this by letting only one device own each kind of traffic unless you explicitly confirm that two devices see separate traffic.

## Which device should count

When you add your first enabled switch or router, Heavy Flow sets it to count main traffic right away (starting from the current hour). Any device you add after that starts as **watched, not counted**.

- **You have a managed switch and a router:** Let the **switch** count. A switch sees your machines talk to each other (PC to NAS, server to server) and also sees their internet traffic through the router uplink. A router does not see machines talking on the same local network.
- **You have only a router (or an unmanaged switch):** Let the **router** count. It sees internet traffic and traffic routed between VLANs, and you still get full totals for everything that crosses it.

Change who counts under **Admin > Counting**. After the first hour, a new owner starts at the next full UTC hour. Rebuilding an older hour keeps the device that counted then. It can change which traffic on that device counts, for example when a range becomes a VM network or its broadcast address changes.

## A second switch

If you add a second switch, Heavy Flow refuses to count both switches together by default. When you click the second switch under **Between your machines**, Heavy Flow warns: `This could count the same traffic twice`.

Choose **They see different traffic** only when no packet crosses both switches, or when both switches sample incoming packets (ingress) only and **the link between the two switches does not export flows**.

- Leave inter-switch trunks and VLT or MLAG peer links out of flow export.
- If a packet crosses a reporting link between Switch A and Switch B, both switches report it and your totals double for cross-switch traffic.

## A router beside a switch

By default, your switch counts both **Between your machines** and **To and from the internet**. Your router is watched only.

Sometimes devices plug straight into the router or join Wi-Fi without crossing the switch. If you want the router to count internet traffic for everyone:

1. Open **Admin > Counting**.
2. In the **To and from the internet** row, click your router.
3. Heavy Flow warns that the switch already counts internet traffic. Click **Trust [router] instead of [switch]**.

From the next full UTC hour:

- The **router** counts all internet traffic (excluding link-local and multicast).
- The **switch** counts internal traffic between your machines.

Watch out for two edge cases when a router sits beside a switch:

- **Wi-Fi or router-side devices talking to each other** are counted only if the router routes and exports that traffic.
- **Hairpinned VLAN traffic:** If two machines plugged into the switch sit in different VLANs and the router routes between them, each packet enters the switch from Machine A, goes up to the router, and enters the switch a second time on the uplink. The switch sees it twice, so totals for that pair can read up to double.

## Virtual machines

When two virtual machines live on the same hypervisor host and sit on the same network, their packets move inside the host's virtual switch and never touch your physical switch.

```text
             [ Physical Switch ]  <-- counts VM 1 <-> NAS (leaves the host)
                     ^
                     | (ingress only on host)
   +-----------------+-----------------+
   |          Hypervisor host          |
   |  [ VM 1 ] --------------> [ VM 2 ]|  <-- stays inside host
   |   ingress   egress (counted)      |
   +-----------------------------------+
```

A hypervisor (such as VMware ESXi on a distributed switch) reports a packet as `ingress` when a VM sends it, whether it leaves the host or not. It reports `egress` only when it delivers a packet to another VM on the same host.

To count same-host VM traffic without double-counting traffic that goes to the switch:

1. Add each hypervisor host under **Admin > Devices** with role **Hypervisor host**.
2. Open **Admin > Counting**.
3. Under **Which networks hold virtual machines or containers?**, check the VM or container networks that the hypervisor exports.
4. Click each host you want to count in the **Between virtual machines on one host** row and save.

Several hosts can share the same networks. Each counts only its own `egress` flows between the checked networks, excluding multicast and broadcast. A flow between two different checked networks on one host counts once. Off-host traffic still counts at the switch.

You can start or stop counting on one host without changing the others.

Containers talking to each other inside a single VM never reach the hypervisor's virtual switch, so Heavy Flow cannot see them.
