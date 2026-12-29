-- One flow per case, in its own hour. Prints the cases whose rollup row differs
-- from the expectation; no output means all pass. Run on an empty rollup.
-- The last two values are `counted` with switches only, and with the gateway
-- trusted as well (--param_gateway=0 or 1, matching trust_gateway). For a hypervisor host
-- they apply when hypervisors are trusted (--param_hypervisors=1); otherwise it is 0.
-- `role` may carry a flow direction after a slash.
CREATE TEMPORARY TABLE cases AS SELECT toStartOfHour(now()) - INTERVAL n HOUR AS h, * FROM VALUES(
    'n UInt8, note String, role String,
     sip String, sname String, srole String, sport UInt16, dip String, dname String, drole String, dport UInt16, etype UInt32, proto UInt32,
     e_src String, e_dst String, e_sas UInt32, e_szone String, e_dzone String, e_port UInt16, e_side String, e_sw UInt8, e_gw UInt8',
    (1,  'client to server',              'switch',  '10.200.0.5', 'a', 'switch', 51000, '10.200.1.5', 'b', 'switch', 443, 0x800, 6,   '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 443, 'destination', 1, 1),
    (2,  'reply keeps the port',          'switch',  '10.200.1.5', 'b', 'switch', 443, '10.200.0.5', 'a', 'switch', 51000, 0x800, 6,   '10.200.1.5', '10.200.0.5', 0, 'b', 'a', 443, 'source', 1, 1),
    (3,  'NFS from a low client port',    'switch',  '10.200.0.5', 'a', 'switch', 800, '10.200.1.5', 'b', 'switch', 2049, 0x800, 6,    '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 2049, 'destination', 1, 1),
    (4,  'unlisted service port',         'switch',  '10.200.0.5', 'a', 'switch', 51000, '10.200.1.5', 'b', 'switch', 30080, 0x800, 6, '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 30080, 'destination', 1, 1),
    (5,  'two unlisted ports: unknown',   'switch',  '10.200.0.5', 'a', 'switch', 12000, '10.200.1.5', 'b', 'switch', 30080, 0x800, 6, '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 0, 'none', 1, 1),
    (6,  'two ephemeral ports: unknown',  'switch',  '10.200.0.5', 'a', 'switch', 40000, '10.200.1.5', 'b', 'switch', 50000, 0x800, 17, '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 0, 'none', 1, 1),
    (7,  'same port on both sides',       'switch',  '10.200.0.5', 'a', 'switch', 123, '10.200.1.5', 'b', 'switch', 123, 0x800, 17,    '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 123, 'both', 1, 1),
    (8,  'ICMP has no ports',             'switch',  '10.200.0.5', 'a', 'switch', 0, '10.200.1.5', 'b', 'switch', 2048, 0x800, 1,      '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 0, 'none', 1, 1),
    (9,  'download seen by gateway',      'gateway', '198.51.100.9', '', '', 443, '10.200.0.5', 'a', 'switch', 51000, 0x800, 6,         '', '10.200.0.5', 64500, 'internet', 'a', 443, 'source', 0, 0),
    (10, 'same download, switch counts',  'switch',  '198.51.100.9', '', '', 443, '10.200.0.5', 'a', 'switch', 51000, 0x800, 6,         '', '10.200.0.5', 64500, 'internet', 'a', 443, 'source', 1, 1),
    (11, 'internet peer, unlisted port',  'gateway', '198.51.100.9', '', '', 23456, '10.200.0.5', 'a', 'switch', 51000, 0x800, 17,      '', '10.200.0.5', 64500, 'internet', 'a', 0, 'none', 0, 0),
    (12, 'gateway VLAN, gateway counts',  'gateway', '10.200.6.5', 'c', 'gateway', 51000, '10.200.1.5', 'b', 'switch', 443, 0x800, 6,   '10.200.6.5', '10.200.1.5', 0, 'c', 'b', 443, 'destination', 0, 1),
    (13, 'gateway VLAN seen by switch',   'switch',  '10.200.6.5', 'c', 'gateway', 51000, '10.200.1.5', 'b', 'switch', 443, 0x800, 6,   '10.200.6.5', '10.200.1.5', 0, 'c', 'b', 443, 'destination', 1, 0),
    (14, 'inside a gateway VLAN',         'switch',  '10.200.6.5', 'c', 'gateway', 51000, '10.200.6.6', 'c', 'gateway', 443, 0x800, 6,  '10.200.6.5', '10.200.6.6', 0, 'c', 'c', 443, 'destination', 1, 1),
    (15, 'multicast stays on the switch', 'switch',  '10.200.6.5', 'c', 'gateway', 5353, '224.0.0.251', '', '', 5353, 0x800, 17,         '10.200.6.5', '224.0.0.251', 0, 'c', 'multicast', 5353, 'both', 1, 1),
    (16, 'private but not configured',    'switch',  '172.20.0.5', '', '', 51000, '10.200.1.5', 'b', 'switch', 22, 0x800, 6,            '172.20.0.5', '10.200.1.5', 0, 'unmapped', 'b', 22, 'destination', 1, 1),
    (17, 'IPv6 internet',                 'gateway', '2001:db8::9', '', '', 443, 'fd00::5', '', '', 51000, 0x86dd, 6,                    '', 'fd00::5', 64500, 'internet', 'unmapped', 443, 'source', 0, 0),
    (18, 'exporter without a role',       '',        '10.200.0.5', 'a', 'switch', 51000, '10.200.1.5', 'b', 'switch', 443, 0x800, 6,   '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 443, 'destination', 0, 0),
    (19, 'not IP',                        'switch',  '::', '', '', 0, '::', '', '', 0, 0x806, 0,                                         '', '', 0, 'non-ip', 'non-ip', 0, 'none', 1, 1),
    -- The zone names and roles that Akvorado's config sets for these ranges.
    (20, 'named multicast, switch counts','switch',  '10.200.6.5', 'c', 'gateway', 5353, '224.0.0.251', 'multicast', 'switch', 5353, 0x800, 17, '10.200.6.5', '224.0.0.251', 0, 'c', 'multicast', 5353, 'both', 1, 1),
    (21, 'named multicast on gateway',    'gateway', '10.200.6.5', 'c', 'gateway', 5353, '224.0.0.251', 'multicast', 'switch', 5353, 0x800, 17, '10.200.6.5', '224.0.0.251', 0, 'c', 'multicast', 5353, 'both', 0, 0),
    (22, 'DHCP request, no address yet',  'switch',  '0.0.0.0', '', '', 68, '255.255.255.255', 'multicast', 'switch', 67, 0x800, 17,    '0.0.0.0', '255.255.255.255', 0, 'unmapped', 'multicast', 67, 'destination', 1, 1),
    (23, 'link-local is never routed',    'switch',  'fe80::1', 'link-local', 'switch', 0, 'fd00::5', 'other-private', 'gateway', 0, 0x86dd, 58, 'fe80::1', 'fd00::5', 0, 'link-local', 'other-private', 0, 'none', 1, 1),
    (24, 'link-local seen by gateway',    'gateway', 'fe80::1', '', '', 0, '10.200.6.5', 'c', 'gateway', 0, 0x800, 1,                    'fe80::1', '10.200.6.5', 0, 'link-local', 'c', 0, 'none', 0, 0),
    (25, 'other-private, gateway counts', 'gateway', '172.20.0.5', 'other-private', 'gateway', 51000, '10.200.1.5', 'b', 'switch', 22, 0x800, 6, '172.20.0.5', '10.200.1.5', 0, 'other-private', 'b', 22, 'destination', 0, 1),
    (26, 'inside other-private: switch',  'switch',  '172.20.0.5', 'other-private', 'gateway', 51000, '172.21.0.5', 'other-private', 'gateway', 22, 0x800, 6, '172.20.0.5', '172.21.0.5', 0, 'other-private', 'other-private', 22, 'destination', 1, 1),
    (27, 'tailnet via a switch route',    'switch',  '100.64.0.5', 'tailnet', 'switch', 51000, '10.200.1.5', 'b', 'switch', 22, 0x800, 6, '100.64.0.5', '10.200.1.5', 0, 'tailnet', 'b', 22, 'destination', 1, 1),
    (28, 'tailnet to a gateway VLAN',     'gateway', '100.64.0.5', 'tailnet', 'switch', 51000, '10.200.6.5', 'c', 'gateway', 22, 0x800, 6, '100.64.0.5', '10.200.6.5', 0, 'tailnet', 'c', 22, 'destination', 0, 1),
    (29, 'gateway VLAN to internet',      'gateway', '10.200.6.5', 'c', 'gateway', 51000, '198.51.100.9', '', '', 443, 0x800, 6,        '10.200.6.5', '', 0, 'c', 'internet', 443, 'destination', 0, 1),
    (30, 'same, seen by switch',          'switch',  '10.200.6.5', 'c', 'gateway', 51000, '198.51.100.9', '', '', 443, 0x800, 6,        '10.200.6.5', '', 0, 'c', 'internet', 443, 'destination', 1, 0),
    (31, 'internet to internet',          'switch',  '198.51.100.9', '', '', 51000, '203.0.113.9', '', '', 443, 0x800, 6,                 '', '', 64500, 'internet', 'internet', 443, 'destination', 1, 1),
    (32, 'VM to VM inside a host',        'hypervisor/egress', '10.200.0.5', 'Docker', 'switch', 51000, '10.200.0.6', 'Docker', 'switch', 443, 0x800, 6, '10.200.0.5', '10.200.0.6', 0, 'Docker', 'Docker', 443, 'destination', 1, 1),
    (33, 'inside a host, two networks',   'hypervisor/egress', '10.200.0.5', 'Docker', 'switch', 443, '10.200.1.5', 'b', 'switch', 51000, 0x800, 6, '10.200.0.5', '10.200.1.5', 0, 'Docker', 'b', 443, 'source', 0, 0),
    (34, 'multicast also leaves the host','hypervisor/egress', '10.200.0.5', 'Docker', 'switch', 5353, '224.0.0.251', 'multicast', 'switch', 5353, 0x800, 17, '10.200.0.5', '224.0.0.251', 0, 'Docker', 'multicast', 5353, 'both', 0, 0),
    (35, 'so does broadcast',             'hypervisor/egress', '10.200.0.5', 'Docker', 'switch', 138, '10.200.0.255', 'Docker', 'switch', 138, 0x800, 17, '10.200.0.5', '10.200.0.255', 0, 'Docker', 'Docker', 138, 'both', 0, 0),
    (36, 'broadcast seen by switch',      'switch',  '10.200.0.5', 'Docker', 'switch', 138, '10.200.0.255', 'Docker', 'switch', 138, 0x800, 17, '10.200.0.5', '10.200.0.255', 0, 'Docker', 'Docker', 138, 'both', 1, 1),
    (37, 'network not in the list',       'hypervisor/egress', '10.200.0.5', 'a', 'switch', 51000, '10.200.0.6', 'a', 'switch', 443, 0x800, 6, '10.200.0.5', '10.200.0.6', 0, 'a', 'a', 443, 'destination', 0, 0),
    (38, 'internet to internet',          'hypervisor/egress', '198.51.100.9', '', '', 51000, '203.0.113.9', '', '', 443, 0x800, 6, '', '', 64500, 'internet', 'internet', 443, 'destination', 0, 0),
    (39, 'non-IP in a listed network',    'hypervisor/egress', '::', '', '', 0, '::', '', '', 0, 0x806, 0, '::', '::', 0, 'non-ip', 'non-ip', 0, 'none', 0, 0),
    -- A hypervisor host reports 'ingress' for every packet a VM sends, wherever it goes.
    (40, 'a VM sends to its own network', 'hypervisor/ingress', '10.200.0.5', 'Docker', 'switch', 51000, '10.200.0.6', 'Docker', 'switch', 443, 0x800, 6, '10.200.0.5', '10.200.0.6', 0, 'Docker', 'Docker', 443, 'destination', 0, 0),
    (41, 'hypervisor record without dir', 'hypervisor', '10.200.0.5', 'Docker', 'switch', 51000, '10.200.0.6', 'Docker', 'switch', 443, 0x800, 6, '10.200.0.5', '10.200.0.6', 0, 'Docker', 'Docker', 443, 'destination', 0, 0),
    (42, 'direction from another role',   'switch/ingress', '10.200.0.5', 'Docker', 'switch', 51000, '10.200.0.6', 'Docker', 'switch', 443, 0x800, 6, '10.200.0.5', '10.200.0.6', 0, 'Docker', 'Docker', 443, 'destination', 1, 1),
    (43, 'IPv6 link-local inside a host', 'hypervisor/egress', 'fe80::1', 'link-local', 'switch', 51000, 'fe80::2', 'link-local', 'switch', 443, 0x86dd, 6, 'fe80::1', 'fe80::2', 0, 'link-local', 'link-local', 443, 'destination', 0, 0),
    (44, 'pods without their own name',   'hypervisor/egress', '10.200.2.5', 'other-private', 'gateway', 51000, '10.200.3.5', 'other-private', 'gateway', 443, 0x800, 6, '10.200.2.5', '10.200.3.5', 0, 'other-private', 'other-private', 443, 'destination', 0, 0),
    (45, 'pod to pod inside a host', 'hypervisor/egress', '10.200.2.5', 'pods', 'switch', 51000, '10.200.3.5', 'pods', 'switch', 443, 0x800, 6, '10.200.2.5', '10.200.3.5', 0, 'pods', 'pods', 443, 'destination', 1, 1),
    (46, 'pod to node inside a host', 'hypervisor/egress', '10.200.2.5', 'pods', 'switch', 51000, '10.200.0.6', 'Docker', 'switch', 443, 0x800, 6, '10.200.2.5', '10.200.0.6', 0, 'pods', 'Docker', 443, 'destination', 1, 1),
    (47, 'node to pod inside a host', 'hypervisor/egress', '10.200.0.6', 'Docker', 'switch', 51000, '10.200.2.5', 'pods', 'switch', 443, 0x800, 6, '10.200.0.6', '10.200.2.5', 0, 'Docker', 'pods', 443, 'destination', 1, 1),
    (48, 'a pod sends', 'hypervisor/ingress', '10.200.2.5', 'pods', 'switch', 51000, '10.200.3.5', 'pods', 'switch', 443, 0x800, 6, '10.200.2.5', '10.200.3.5', 0, 'pods', 'pods', 443, 'destination', 0, 0),
    (49, 'pod to an unlisted network', 'hypervisor/egress', '10.200.2.5', 'pods', 'switch', 51000, '10.200.0.7', 'a', 'switch', 443, 0x800, 6, '10.200.2.5', '10.200.0.7', 0, 'pods', 'a', 443, 'destination', 0, 0),
    (50, 'unlisted network to a pod', 'hypervisor/egress', '10.200.0.7', 'a', 'switch', 51000, '10.200.2.5', 'pods', 'switch', 443, 0x800, 6, '10.200.0.7', '10.200.2.5', 0, 'a', 'pods', 443, 'destination', 0, 0),
    (51, 'Tailscale to an internet peer', 'switch', '10.200.0.5', 'a', 'switch', 41641, '198.51.100.9', '', '', 41556, 0x800, 17, '10.200.0.5', '', 0, 'a', 'internet', 41641, 'source', 1, 1),
    (52, 'Tailscale from an internet peer', 'switch', '198.51.100.9', '', '', 41556, '10.200.0.5', 'a', 'switch', 41641, 0x800, 17, '', '10.200.0.5', 64500, 'internet', 'a', 41641, 'destination', 1, 1),
    (53, 'the same number as a TCP client port', 'switch', '10.200.0.5', 'a', 'switch', 41641, '10.200.1.5', 'b', 'switch', 30080, 0x800, 6, '10.200.0.5', '10.200.1.5', 0, 'a', 'b', 30080, 'destination', 1, 1)
);

INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, DstAddr, SrcAS, DstAS, SrcNetName, DstNetName, SrcNetRole, DstNetRole, EType, Proto, SrcPort, DstPort, Bytes, Packets, FlowDirection)
SELECT h, 4096, toIPv6('192.0.2.1'), splitByChar('/', role)[1], toIPv6(sip), toIPv6(dip), 64500, 64501, sname, dname, srole, drole, etype, proto, sport, dport, 1000, 2, if(position(role, '/') = 0, 'undefined', splitByChar('/', role)[2]) FROM cases;

WITH multiIf(n IN (9, 10, 11, 17, 52), 'inbound', n IN (29, 30, 51), 'outbound', n IN (31, 38), 'external', 'internal') AS e_scope,
    if({gateway:UInt8}, e_gw, e_sw) AND (NOT startsWith(role, 'hypervisor') OR {hypervisors:UInt8}) AS e_counted
SELECT c.n, c.note, e.src, e.dst, e.src_as, e.dst_as, e.src_zone, e.dst_zone, e.scope, e.service_port, e.service_side, e.counted, e.bytes, e.packets, e.records, e.max_rate,
    z.src_zone, z.dst_zone, z.scope, z.proto, z.counted, z.bytes, z.packets, z.records, z.max_rate
FROM cases AS c LEFT JOIN heavyflow.endpoint_hourly AS e ON e.hour = c.h LEFT JOIN heavyflow.exporter_hourly AS x ON x.hour = c.h
    LEFT JOIN heavyflow.zone_hourly AS z ON z.hour = c.h
WHERE NOT (e.src = toIPv6(if(e_src = '', '::', e_src)) AND e.dst = toIPv6(if(e_dst = '', '::', e_dst)) AND e.src_as = e_sas AND e.dst_as = if(n IN (29, 30, 31, 38, 51), 64501, 0)
    AND e.src_zone = e_szone AND e.dst_zone = e_dzone AND e.scope = e_scope AND e.service_port = e_port AND e.service_side = e_side AND e.counted = e_counted
    AND e.bytes = 4096000 AND e.packets = 8192 AND e.records = 1 AND e.max_rate = 4096
    AND z.src_zone = e_szone AND z.dst_zone = e_dzone AND z.scope = e_scope AND z.proto = c.proto AND z.counted = e_counted
    AND z.bytes = 4096000 AND z.packets = 8192 AND z.records = 1 AND z.max_rate = 4096
    AND x.records = 1 AND x.first_flow = c.h AND x.last_flow = c.h)
ORDER BY c.n;

-- Two synthetic copy scenarios on made-up addresses. A and B are hypervisor hosts;
-- .5 and .6 are the VMs. Each copy has its own hour.
CREATE TEMPORARY TABLE seen AS SELECT toStartOfHour(now()) - INTERVAL 53 + copy HOUR AS h, * FROM VALUES(
    'copy UInt8, exporter String, role String, dir String, rate UInt64, src String, dst String, bytes UInt64, packets UInt64',
    (1, '192.0.2.10', 'hypervisor', 'ingress', 1, '10.200.0.5', '10.200.0.6', 1002584512, 49702),     -- 1 GB inside A
    (1, '192.0.2.10', 'hypervisor', 'egress', 1, '10.200.0.5', '10.200.0.6', 1002584512, 49702),
    (1, '192.0.2.10', 'hypervisor', 'ingress', 1, '10.200.0.6', '10.200.0.5', 1888544, 36318),        -- its acknowledgements
    (1, '192.0.2.10', 'hypervisor', 'egress', 1, '10.200.0.6', '10.200.0.5', 1888544, 36318),
    (2, '192.0.2.10', 'hypervisor', 'ingress', 1, '10.200.0.5', '10.200.0.6', 1002273448, 43720),     -- 1 GB from A to B
    (2, '192.0.2.11', 'hypervisor', 'ingress', 1, '10.200.0.6', '10.200.0.5', 1501508, 28875),
    (2, '192.0.2.2', 'switch', 'undefined', 4096, '10.200.0.5', '10.200.0.6', 249000, 166),
    (2, '192.0.2.2', 'switch', 'undefined', 4096, '10.200.0.6', '10.200.0.5', 312, 6));

INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, DstAddr, SrcNetName, DstNetName, SrcNetRole, DstNetRole, EType, Proto, SrcPort, DstPort, Bytes, Packets, FlowDirection)
SELECT h, rate, toIPv6(exporter), role, toIPv6(src), toIPv6(dst), 'Docker', 'Docker', 'switch', 'switch', 2048, 6, 50000, 5001, bytes, packets, dir FROM seen;

SELECT e.* FROM VALUES('copy UInt8, src String, bytes UInt64, packets UInt64',
    (1, '10.200.0.5', 1002584512, 49702), (1, '10.200.0.6', 1888544, 36318),
    (2, '10.200.0.5', 1019904000, 679936), (2, '10.200.0.6', 1277952, 24576)) AS e
LEFT JOIN (SELECT hour, src, sum(bytes) AS b, sum(packets) AS p FROM heavyflow.endpoint_hourly WHERE counted GROUP BY hour, src) AS r
    ON r.hour = toStartOfHour(now()) - INTERVAL 53 + e.copy HOUR AND r.src = toIPv6(e.src)
WHERE NOT (r.b = if(copy = 1 AND NOT {hypervisors:UInt8}, 0, e.bytes) AND r.p = if(copy = 1 AND NOT {hypervisors:UInt8}, 0, e.packets));
