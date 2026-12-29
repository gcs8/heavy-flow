// Devices: who sends, who went quiet, who is new. Setup shows the same rows and forms.

import { h, svg, button } from '../dom.js';
import { faults, field, line, lockIcon, code, main, note, paste, tog } from '../forms.js';
import { count, whole } from '../format.js';
import { DAY, HOUR, clockName, firstTotal } from '../time.js';
import { addDevice, before, edit, locked, newId, uncount, value } from './draft.js';
import { askPast, thenRebuild } from './networks.js';
import { isAddress, lane, many, moment, ruler, when } from './words.js';

const QUIET = 15 * 60e3;
const LINES = { fill: 'none', stroke: 'currentColor', 'stroke-width': 2.5 }, SOLID = { fill: 'currentColor' };
const picture = (...shapes) => svg('svg', { viewBox: '0 0 68 42', 'aria-hidden': 'true' }, shapes.map(([d, look]) => svg('path', { d, ...look })));
export const ROLES = {
  switch: ['Switch', 'Sees what passes between your machines.', () => picture(['M2 12h64v18H2z', LINES], ['M8 18h6v6H8zM18 18h6v6h-6zM28 18h6v6h-6zM38 18h6v6h-6zM54 18h7v6h-7z', SOLID])],
  gateway: ['Router or firewall', 'Sees traffic between networks and to the internet.', () => picture(['M34 3v11M34 28v11M4 16h56M52 10l8 6-8 6M64 26H8M16 20l-8 6 8 6', LINES])],
  hypervisor: ['Hypervisor host', 'Runs virtual machines and sees them talk to each other.', () => picture(['M3 3h62v36H3z', LINES], ['M10 13h13v16H10zM28 13h13v16H28zM46 13h13v16H46z', SOLID])],
};

// ---- what is known about a device

const fact = (at, device) => at.state.devices?.find(x => x.id === device.id) || {};
const history = (at, address) => at.flows?.exporters?.find(x => x.address === address);
export const lastFlow = (at, device) => moment(fact(at, device).last_flow ?? history(at, device.address)?.last_flow);
const saved = () => before('devices') || [];
/** Devices that should send and do not. One that never sent is not silent, it is awaited. */
export const quiet = at => saved().filter(d => d.enabled && lastFlow(at, d) != null && Date.now() - lastFlow(at, d) > QUIET);
/** The collector has just taken it over. Its flows are not in the database yet. */
export const awaited = (at, d) => d.enabled && lastFlow(at, d) == null && (at.jobs || []).some(x => x.kind === 'apply' && (x.state === 'waiting' || x.state === 'running' || Date.now() / 1000 - x.started < 120));
let lastPace = null;
/** How much comes in from the devices, and from `more`. The worker cannot tell at every look, so the last figure stays for a minute. */
export function pace(at, more = []) {
  const all = [...(at.state.devices || []).map(x => x.flows_per_s), ...more.map(x => x.records_per_s)].filter(x => x != null), now = Date.now();
  if (all.length) lastPace = { text: `${count(all.reduce((a, b) => a + b, 0))} a second`, at: now };
  if (lastPace && now - lastPace.at < 60e3) return lastPace.text;
  return saved().some(d => now - lastFlow(at, d) < 2 * 60e3) ? 'flows arrive' : saved().some(d => awaited(at, d)) ? 'waiting' : 'unknown';
}
/** What the worker says about an address, in words for the reader. What it says otherwise stays as it is. */
const REASONS = { 'metadata missing': 'New here. Add it to count its flows.', 'sampling rate missing': 'It does not say its sampling rate. Set it by hand.', 'interface error': 'Some of its flows could not be used.', 'No decoded flow yet': 'Something arrives, but no flow that can be read yet.' };
const why = (text, added) => (text || '').split(', ').filter(x => x && !(added && x === 'metadata missing')).map(x => REASONS[x] || x).join(' ');
/** Addresses that send and are not in the list. */
export const strangers = at => (at.state.unknown || []).filter(x => !saved().some(d => d.address === x.address));

const rate = d => d.rate_mode === 'override' ? d.rate === 1 ? 'Every packet' : `1 packet in ${whole(d.rate || 0)}` : d.rate_mode === 'fallback' ? `1 packet in ${whole(d.rate || 0)}, if it says nothing` : 'Says its sampling rate itself';
function came(at, device, from) {
  const seen = history(at, device.address), last = lastFlow(at, device);
  if (last == null) return at.flows || at.state.devices ? [] : null;
  // Only the hourly record knows of holes. Without it, one moment is all there is.
  if (!seen?.first_flow) return [[last - 60e3, Date.now() - last < QUIET ? Date.now() : last]];
  const out = [], holes = seen.silent_ranges.map(r => [moment(r.from), moment(r.to)]).sort((a, b) => a[0] - b[0]);
  let start = Math.max(from, moment(seen.first_flow));
  for (const [a, b] of holes) { if (a > start) out.push([start, a]); start = Math.max(start, b); }
  const end = Date.now() - last < QUIET ? Date.now() : last;
  if (end > start) out.push([start, end]);
  return out;
}
/** A rate that the device most likely does not mean, until somebody has set one by hand. */
export const hintOf = (at, d) => value('devices')?.find(x => x.id === d.id)?.rate_mode !== 'override' && fact(at, d).rate_hint;
export const doubt = ({ from, to }) => `It says 1 in ${whole(from)}. That is a known mix-up in NetFlow v5, so its totals are far too high. It most likely means 1 in ${whole(to)}.`;
/** Puts the likely rate into the changes. Saving is up to the reader. */
export const takeHint = (at, d, { to } = hintOf(at, d)) => !locked('devices') && button(`Use 1 in ${whole(to)}`, () => { edit('devices', value('devices').findIndex(x => x.id === d.id), { rate_mode: 'override', rate: to }); at.redraw(); }, { class: 'tog', id: `hint-${d.id}`, 'aria-label': `Use 1 in ${whole(to)} for ${d.name}` });
/** Devices whose own rate was changed. Only a rate set by hand can be counted again for hours that are over. */
const rated = () => value('devices').filter(d => { const was = saved().find(x => x.id === d.id), set = x => x.rate_mode === 'override' ? x.rate : null; return was && d.enabled && set(was) !== set(d); });
const rateStart = at => Math.min(...rated().map(d => moment(history(at, d.address)?.first_flow) || 0));
export const pastRates = at => rated().length > 0 && askPast(at, { title: 'The sampling rate changes. What about the past?', text: 'Totals that are stored keep the old rate unless they are counted again.', stays: 'stays as it is', becomes: 'counted again', paint: 'var(--Master)', since: rateStart(at) });
export const rebuildRates = at => thenRebuild(rated().length, rateStart(at));
const row = (name, sub, amount, tape) => h('div', { class: 'tr rec' }, h('div', { class: 'hd' }, h('span', { class: 'chip' }), h('div', null, h('div', { class: 'nm' }, name), [sub].flat().map(x => x && h('small', null, x))), h('div', { class: 'amt' }, amount)), tape);
/** The lane alone, for the overview. */
export const shortRow = (at, x, from, amount) => row(x.name || x.address, '', amount, x.role ? tapeOf(at, x, from) : strangeTape(x, from));
const tapeOf = (at, d, from) => {
  const seen = history(at, d.address), first = moment(seen?.first_flow), soon = seen?.state === 'recording' && firstTotal(first);
  return lane(from, Date.now(), came(at, d, from), awaited(at, d) ? 'waiting for its first flows' : !seen ? 'not listed' : !soon ? 'not recording yet' : Date.now() - from < 12 * HOUR ? '' : seen.counted === false ? `recording since ${clockName(first)}` : `recording, first total soon after ${soon}`);
};
export const deviceRow = (at, d, from, amount) => {
  const last = lastFlow(at, d), silent = d.enabled && last != null && Date.now() - last > QUIET, wrong = why(fact(at, d).error, true), hint = hintOf(at, d);
  return row(d.name || d.address, [`${ROLES[d.role][0]}, ${d.address}. ${!d.enabled ? 'Ignored, its flows are not taken' : silent ? `Silent since ${when(last / 1000)}` : awaited(at, d) ? 'Waiting for its first flows, up to a minute' : last == null ? at.flows || at.state.devices ? 'Nothing came yet' : 'Unknown whether it sends' : rate(d)}${wrong && `. ${wrong}`}`, hint && doubt(hint)], amount, tapeOf(at, d, from));
};
const strangeTape = (x, from) => lane(from, Date.now(), x.first_seen ? [[moment(x.first_seen), Math.max(moment(x.last_seen) ?? 0, moment(x.first_seen) + 1)]] : null, '');
export const strangerRow = (x, from, amount) => row(x.address, `Unknown. Sends ${x.protocols?.join(', ') || 'something'}${x.first_seen ? ` since ${when(x.first_seen)}` : ''}`, amount, strangeTape(x, from));

// ---- the form of a device

const typed = new Map();        // what was typed about devices that are not added yet
export const formOf = x => { if (!typed.has(x.address)) typed.set(x.address, { id: newId(), address: x.address, name: '', role: x.protocols?.some(p => /sflow/i.test(p)) || !x.protocols?.length ? 'switch' : x.protocols.some(p => /ipfix/i.test(p)) ? 'hypervisor' : 'gateway', enabled: true, rate_mode: 'reported', rate: null }); return typed.get(x.address); };

/** Name, role and sampling rate. change(part) stores what was typed; redraw shows buttons that depend on it. */
export function deviceForm(d, path, change, redraw) {
  const pick = role => { change({ role }); redraw(); }, id = `d-${d.id}`;
  const mode = h('select', { id: `${id}-mode`, onchange: event => { const m = event.target.value; change({ rate_mode: m, rate: m === 'reported' ? null : d.rate || 1 }); redraw(); } }, [['reported', 'The device says it'], ['fallback', 'Use mine if it says nothing'], ['override', 'Always use mine']].map(([v, t]) => h('option', { value: v, selected: v === d.rate_mode }, t)));
  return [h('div', { class: 'two' }, field('What do you call it?', h('input', { id: `${id}-name`, value: d.name, maxlength: 100, oninput: event => change({ name: event.target.value }) }), null, `${path}.name`),
    h('div', { class: 'fi' }, field('Sampling rate', mode), d.rate_mode !== 'reported' && field('It looks at 1 packet in', h('input', { id: `${id}-rate`, inputmode: 'numeric', value: d.rate ?? '', oninput: event => { const n = event.target.value.trim(); change({ rate: /^\d+$/.test(n) ? Number(n) : n }); } }), '1 means every packet. Use the number set on the device, or all its totals are off.', `${path}.rate`))),
  h('div', { class: 'roles', role: 'group', 'aria-label': 'What is it?', 'data-path': `${path}.role` }, Object.entries(ROLES).map(([key, [name, text, draw]]) => h('button', { type: 'button', class: 'role', id: `${id}-${key}`, 'aria-pressed': String(key === d.role), onclick: () => pick(key) }, draw(), h('b', null, name), h('small', null, text))))];
}
/** For an address that is not in the list yet. done(id) runs after it went into the changes. */
export function strangerForm(x, done, redraw) {
  const d = formOf(x);
  const into = enabled => { if (enabled && !d.name.trim()) { faults(form, { 'new.name': 'It needs a name.' }); return form.querySelector('.bad').focus(); } addDevice({ ...d, name: d.name.trim() || d.address, enabled }); done(d.id); };
  const form = h('div', { class: 'edit' }, h('h2', null, `What is ${x.address}?`), x.reason && note(why(x.reason)), deviceForm(d, 'new', part => Object.assign(d, part), redraw), line(main('Add this device', () => into(true)), button('Ignore it', () => into(false))));
  return form;
}

// ---- how to turn on the export

const bold = text => h('b', null, text);
const port = (at, kind, usual) => { const all = at.state.listening; return (all?.ports || all)?.[kind] ?? usual; };
const HOST = location.hostname.replace(/^\[|\]$/g, ''), PRIVATE = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|f[cd][0-9a-f]{2}:|fe[89ab][0-9a-f]:)/i, NAME = /^(?!localhost$)[a-z0-9-]+$|\.(local|lan|home\.arpa)$/i;
/** Where to send flows: what this browser used to get here, when that means something at home. The server does not guess. */
export const target = (isAddress(HOST) ? PRIVATE : NAME).test(HOST) ? HOST : 'the address of this server';
/** Per brand: name, steps, and something to paste. */
const GEAR = (at, to = isAddress(target) ? target : 'ADDRESS', flow = port(at, 'netflow', 2055), sflow = port(at, 'sflow', 6343), ipfix = port(at, 'ipfix', 4739)) => ({
  unifi: ['UniFi gateway', [['In UniFi Network open ', bold('Settings, CyberSecure, Traffic Logging'), '.'], ['Turn on ', bold('NetFlow (IPFIX)'), '.'], ['Collector: ', code(target), ', port ', code(flow), '.'], ['Pick the networks to report and apply.']]],
  mikrotik: ['MikroTik', [['Open a terminal on the router and paste:']], `/ip/traffic-flow/set enabled=yes active-flow-timeout=1m\n/ip/traffic-flow/target/add dst-address=${to} port=${flow} version=9`],
  opnsense: ['OPNsense', [['Open ', bold('Reporting, NetFlow'), '.'], ['Pick your interfaces. Version: ', bold('v9'), '.'], ['Add the destination ', code(target), ', port ', code(flow), ' and apply.']]],
  dell: ['Dell OS10 switch', [['Paste this. Use your switch\'s own address, and repeat the last two lines for each port with a machine on it. Leave out the links between two switches.']], `sflow collector ${to} agent-addr 192.0.2.2 ${sflow}\nsflow sample-rate 4096\nsflow enable\ninterface ethernet 1/1/1\n sflow enable`],
  vmware: ['VMware host', [['Checked by us on IPFIX. This needs vCenter and a distributed switch.'], ['On the switch open ', bold('Actions, Settings, Edit NetFlow'), '.'], ['Collector: ', code(target), ', port ', code(ipfix), '. Turn on ', bold('Process internal flows only'), '. Leave ', bold('Switch IP address'), ' blank so each host reports separately.'], ['On each port group with your machines, turn on NetFlow under ', bold('Monitoring'), '.']]],
  other: ['Something else', [['Look in its settings for ', bold('sFlow'), ', ', bold('NetFlow'), ' or ', bold('IPFIX'), '.'], ['Send it to ', code(target), ' with the port from the list: ', code(sflow), ' for sFlow, ', code(flow), ' for NetFlow, ', code(ipfix), ' for IPFIX.'], ['Many simple switches cannot do this. Then use the router.']]],
});
let gear = 'unifi';
export function gearHelp(at, redraw) {
  const all = GEAR(at), [, how, text] = all[gear];
  return h('section', { class: 'box pad fm' }, h('h2', null, 'What do you have?'), h('div', { class: 'gear', role: 'group', 'aria-label': 'Your device' }, Object.entries(all).map(([key, [name]]) => button(name, () => { gear = key; redraw(); }, { id: `gear-${key}`, 'aria-pressed': String(key === gear) }))),
    text && !isAddress(target) && note('In the text to paste, put the IP address of this server in place of ADDRESS.'), h('ol', { class: 'how' }, how.map(x => h('li', null, x))), text && paste(null, text));
}
export const portList = at => h('div', { class: 'ports' }, [['sflow', 6343, 'sFlow'], ['netflow', 2055, 'NetFlow'], ['ipfix', 4739, 'IPFIX']].map(([key, usual, name]) => h('div', null, h('b', null, port(at, key, usual)), name)));

// ---- the section in Admin

let opened = null, help = false, hold = null;
const show = (key, at) => { opened = opened === key ? null : key; at.redraw(); };

function open(at, d, i) {
  const readOnly = locked('devices'), change = part => { edit('devices', i, part); if ('role' in part) uncount(d.id); hold.replaceChildren(...[pastRates(at)].filter(Boolean)); };
  if (readOnly) return null;
  return h('div', { class: 'edit' }, deviceForm(d, `devices.${i}`, change, at.redraw),
    line(button(d.enabled ? 'Ignore it' : 'Take its flows again', () => { if (d.enabled) uncount(d.id); edit('devices', i, { enabled: !d.enabled }); at.redraw(); }, { id: `d-${d.id}-on` }), button('Take it out', () => { uncount(d.id); edit('devices', i, null); opened = null; at.redraw(); }), tog('Close', () => show(d.id, at))));
}
export const devices = { draw(at) {
  const all = value('devices'), now = Date.now(), from = now - DAY, silent = quiet(at), fresh = (at.state.unknown || []).filter(x => !all.some(d => d.address === x.address)), readOnly = locked('devices');
  const head = silent.length && fresh.length ? `${many(silent.length, 'device')} went quiet, ${many(fresh.length, 'is', 'are').toLowerCase()} new` : silent.length ? `${many(silent.length, 'device')} went quiet` : fresh.length ? `${many(fresh.length, 'device is', 'devices are')} new` : all.length ? `${many(all.length, 'device')}` : 'No device yet';
  hold = h('div', null, pastRates(at));
  const rows = all.map((d, i) => {
    const mute = silent.some(x => x.id === d.id) && d.enabled;
    return [deviceRow(at, d, from, readOnly ? lockIcon() : tog('Edit', () => show(d.id, at), { id: `edit-${d.id}`, 'aria-label': `Edit ${d.name}`, 'aria-expanded': String(opened === d.id) })), hintOf(at, d) && !readOnly && h('div', { class: 'edit' }, line(takeHint(at, d))), opened === d.id ? open(at, d, i) : mute && !readOnly && h('div', { class: 'edit' }, h('div', null, h('h2', null, `What happened to ${d.name}?`), h('p', null, `Heavy Flow only knows that nothing arrives. Is it on, and does it still send to ${target}?`)), line(button('Show how to turn it on', () => { help = true; at.redraw(); document.querySelector('.gear')?.scrollIntoView({ block: 'center' }); }), button('It is off on purpose', () => { uncount(d.id); edit('devices', i, { enabled: false }); at.redraw(); })))];
  });
  const mark = silent[0] && lastFlow(at, silent[0]) > from ? [lastFlow(at, silent[0]), `${silent[0].name} stops`] : null;
  return [head, [h('p', null, 'Flows from a device that is not added are not counted.'), readOnly && note('Devices are set by ', code(readOnly), '. Change them there, then restart.')],
    (all.length > 0 || fresh.length > 0) && h('div', { class: 'deck dev', 'data-path': 'devices' }, ruler('The last 24 hours', from, now, mark), rows, readOnly ? null : fresh.map(x => [strangerRow(x, from, 'new'), strangerForm(x, id => { opened = id; at.redraw(); }, at.redraw)])),
    !at.state.unknown && note('Heavy Flow cannot tell right now whether an unknown device sends.'),
    !readOnly && line(button(help ? 'Hide the help' : 'Show how to turn a device on', () => { help = !help; at.redraw(); }, { id: 'help', 'aria-expanded': String(help) })),
    (help || !(all.length || fresh.length)) && gearHelp(at, at.redraw),
    h('section', { class: 'box' }, h('h2', null, 'Sampling rate in one sentence'), h('p', null, 'A switch looks at 1 packet in, say, 4,096 and Heavy Flow multiplies, so big transfers come out right and small ones can be missed.')), hold];
}, extra: rebuildRates };
