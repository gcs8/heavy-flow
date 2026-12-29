// The steps of setup after the first account: devices, networks, done. Each step saves at once and can be skipped.

import { $, h } from './dom.js';
import { onEnd } from './ask.js';
import { box, ended, faults, line, main, signInAgain, steps, tog, unsafe } from './forms.js';
import { plural } from './format.js';
import { colour } from './names.js';
import { HOUR, ago, clockName, hourName, thisHour } from './time.js';
import { draft, drop, load, newId, onDraft, save, set, settle, value } from './admin/draft.js';
import { awaited, deviceRow, gearHelp, lastFlow, pace, portList, strangerForm, strangerRow, strangers, target } from './admin/devices.js';
import { suggestions, table } from './admin/networks.js';
import { gap, many, moment, ruler, when } from './admin/words.js';
import { at, look, rebuild } from './admin/worker.js';

const go = (text, to, look = 'btn') => h('a', { class: look, href: to }, text), began = Date.now();
const say = (title, ...text) => h('div', { class: 'say one' }, h('div', null, h('h1', { tabindex: -1 }, title), text.map(t => h('p', null, t))));
const lcd = (top, big, text) => h('div', { class: 'lcdwrap' }, h('div', { class: 'lcd' }, h('div', { class: 'tc' }, top), h('div', { class: 'big' }, big), h('p', null, text)));
/** Rows for groups of addresses that were seen. What is typed stays while new ones come in. */
const rows = new Map();
let opened = null, me = {}, pendingHour = null;

/** Saves what a step has put into the changes. A change that somebody else made in the meantime is kept. */
async function store() {
  let paths = await save();
  if (!paths && draft.clash && !draft.clash.both.length) { settle(true); paths = await save(); }
  return paths;
}

function devices() {
  const all = value('devices'), fresh = strangers(at), sending = all.filter(d => lastFlow(at, d) != null), first = Math.min(...fresh.map(x => moment(x.first_seen) ?? Infinity), ...sending.map(d => lastFlow(at, d)), Date.now() - 6 * 60e3), from = Math.max(first - 60e3, Date.now() - 24 * HOUR);
  const total = all.length + fresh.length, waiting = Math.max(1, Math.round((Date.now() - began) / 60e3)), blind = !at.state.unknown;
  if (!total) return [say(blind ? 'Waiting for the first device' : 'Dead air so far', 'Your switch or router has to send its traffic reports here. Turn that on once, and the device shows up by itself.'),
    h('div', { class: 'desk' }, h('div', { class: 'stack' }, h('div', { class: 'deck plain' }, h('div', { class: 'tr', style: { '--c': 'var(--Unmapped)' } }, h('div', { class: 'hd' }, h('span', { class: 'chip dash' }), h('div', null, h('div', { class: 'nm' }, 'Listening'), h('small', null, 'any device, any port')), h('div', { class: 'amt' }, blind ? '?' : '0', h('small', null, 'devices'))), h('div', { class: 'ln' }, gap(0, .62, blind ? 'unknown' : 'no data yet'), h('span', { class: 'scan' }, h('i'))))),
      gearHelp(at, draw), line(go('Skip for now', '#networks'), h('span', { class: 'note' }, 'New devices then wait for you in Admin.'))),
    h('div', { class: 'ins' }, lcd(`Listening for ${waiting} min`, blind ? 'unknown' : '0 devices', blind ? 'Heavy Flow cannot tell yet whether something arrives. This page changes by itself.' : 'This page changes by itself when the first flow arrives.'),
      box(`Send to ${target}`, portList(at)), box('Still nothing after 5 minutes?', h('p', null, `Check that the device sends to ${target}, and that the firewall here lets UDP in on that port.`))))];
  if (!fresh.some(x => x.address === opened)) opened = fresh[0]?.address;
  const coming = pace(at, fresh), one = fresh.length === 1, soon = all.some(d => awaited(at, d)), newest = Math.max(...fresh.map(x => moment(x.last_seen) ?? 0), ...sending.map(d => lastFlow(at, d)));
  const added = async () => {
    if (await store()) opened = null;
    // The new one is the last in the list. Its form stays, with what is wrong.
    const fields = Object.fromEntries(Object.entries(draft.fields).map(([path, text]) => [path.replace(/^devices\.\d+/, 'new'), text])), { problem } = draft;
    drop();
    await look();
    draw();
    const left = faults($('#view'), fields);
    $('#not-saved').textContent = left.join(' ') || (Object.keys(fields).length ? '' : problem);
  };
  return [say(fresh.length ? many(total, 'device is sending', 'devices are sending') : all.length > 1 ? `All ${many(all.length, 'device').toLowerCase()} are ${soon ? 'added' : 'on tape'}` : `The device is ${soon ? 'added' : 'on tape'}`, fresh.length ? `${all.length ? `${many(all.length, 'is', 'are')} added. Flows from the other${one ? '' : 's'} do` : `${one ? 'Its' : 'Their'} flows do`} not count until you say what ${one ? 'it is' : 'they are'}.` : 'Nothing else is waiting.'),
    h('div', { class: 'desk' }, h('div', { class: 'stack' }, h('div', { class: 'deck dev', 'data-path': 'devices' }, ruler('Since you turned it on', from, Date.now()), all.map(d => deviceRow(at, d, from, d.enabled ? 'added' : 'ignored')),
      fresh.map(x => [strangerRow(x, from, x.address === opened ? 'new' : tog('Add', () => { opened = x.address; draw(); }, { 'aria-label': `Add ${x.address}` })), x.address === opened && strangerForm(x, added, draw)])), h('p', { class: 'err', id: 'not-saved', role: 'alert' }),
    line(go('Go on', '#networks', 'btn main'), h('span', { class: 'note' }, 'More devices can follow later. They show up in Admin.'))),
    h('div', { class: 'ins' }, lcd(`${clockName(Date.now())}`, coming, newest > 0 ? `The newest came ${Date.now() - newest < 2000 ? 'just now' : ago((Date.now() - newest) / 1000)}.` : soon ? 'The first flows of a new device take up to a minute.' : 'Unknown when the newest came.'),
      box('What is a sampling rate?', h('p', null, 'A switch looks at 1 packet in, say, 4,096 and Heavy Flow multiplies, so big transfers come out right and small ones can be missed.')),
      box('Two devices, one packet', h('p', null, 'If two devices see the same traffic, only one of them counts. Heavy Flow starts with the switch, and only watches a second one until you say in Admin that it sees different traffic.'))))];
}

function networks() {
  // A redraw can happen in a different hour from the first device save.
  const start = Math.min(thisHour(), ...value('counting.main').map(owner => Date.parse(owner.from)));
  const fresh = !value('networks').length && value('devices').some(d => d.enabled) && start >= Math.floor(began / HOUR) * HOUR - HOUR;
  const firstHour = pendingHour ?? (fresh ? start : null);
  for (const n of value('networks')) if (![...rows.values()].some(row => row.id === n.id)) rows.set(n.id, { ...n });
  for (const s of at.state.seen_networks || []) if (![...rows.values()].some(n => n.key === s.cidr || n.cidrs.includes(s.cidr))) rows.set(s.cidr, { key: s.cidr, id: newId(), name: '', cidrs: [s.cidr], site: '', kind: 'normal', seen: s.addresses });
  const seen = [...rows.values()].filter(n => n.key), sum = seen.every(n => n.seen != null) ? seen.reduce((a, n) => a + n.seen, 0) : null;
  if (!rows.size) rows.set('first', { id: newId(), name: '', cidrs: [], site: '', kind: 'normal' });
  const all = [...rows.values()], blank = () => { const id = newId(); rows.set(id, { id, name: '', cidrs: [], site: '', kind: 'normal' }); draw(); };
  const keep = async () => {
    // A range without a name stays Unmapped. A name without a range would do nothing.
    const named = all.filter(n => n.name || (!n.key && n.cidrs.length)), empty = all.findIndex(n => n.name && !n.cidrs.length);
    if (empty >= 0) return faults($('#view'), { [`rows.${empty}.cidrs`]: 'Which addresses?' });
    set('networks', named.map(({ key, seen: _, ...n }) => n));
    const changed = Object.keys(draft.changes).length;
    if (!changed || await store()) {
      if (changed) pendingHour = firstHour;
      if (pendingHour != null) {
        try { await rebuild(value('keep.raw_days'), pendingHour); pendingHour = null; }
        catch (error) { $('#not-saved').textContent = `Networks saved, but the rebuild did not start. ${error.message}`; return; }
      }
      location.hash = 'done';
      return;
    }
    faults($('#view'), Object.fromEntries(Object.entries(draft.fields).map(([path, text]) => { const [, i, rest] = /^networks\.(\d+)\.(.*)$/.exec(path) || []; return [i ? `rows.${all.indexOf(named[i])}.${rest}` : 'networks', text]; })));
    $('#not-saved').textContent = draft.problem;
    $('.bad')?.focus();
    const { fields, problem } = draft;
    drop();
    Object.assign(draft, { fields, problem });
  };
  return [seen.length ? say('What do you call these networks?', `Heavy Flow saw ${at.state.sample_limited ? 'at least ' : ''}${sum == null ? 'addresses' : plural(sum, 'machine')} so far, in ${many(seen.length, 'group').toLowerCase()}. A name turns a group into a track.`) : say('Nothing to suggest yet', 'Heavy Flow does not know your addresses yet. Type them, or skip and name them once they show up.'), suggestions(),
    h('div', { class: 'desk' }, h('div', { class: 'stack' }, table('Name, range, and how many addresses were seen', all.map((n, i) => [n, { path: `rows.${i}`, seen: n.seen, change: part => Object.assign(n, part), remove: n.key ? null : () => { for (const [key, x] of rows) if (x === n) rows.delete(key); draw(); } }])),
      line(h('button', { class: 'btn', type: 'button', onclick: blank }, 'Add a network')), h('p', { class: 'err', id: 'not-saved', role: 'alert' }), line(main('Keep these', keep), go('Skip for now', '#done'), h('span', { class: 'note' }, firstHour != null ? 'The first hour will be counted again with the networks you name, after a backup and 15 minutes past the hour.' : 'You can change this later in Admin.'))),
    h('div', { class: 'ins' }, seen.length > 0 && [box('How to read this', h('p', null, 'Each line in a track is one address that sent or received something. The first ones show after a full hour.'), h('p', null, 'The ranges are guesses. If one of yours is wider, change it.')), box('No name?', h('p', null, 'Leave it empty. The traffic still counts and shows as Unmapped.'))],
      box('What is a range?', h('p', null, '192.0.2.0/24 means all addresses from 192.0.2.0 to 192.0.2.255. Your router lists them under Networks or LAN.')),
      at.state.backup?.list?.length > 0 && !value('devices').length && box('Moving from another machine?', h('p', null, 'A backup brings names, devices and history.'), go('Restore a backup', '/#/admin/backup'))))];
}

function done() {
  const on = value('devices').filter(d => d.enabled), main_ = value('counting.main'), start = main_.length ? Math.max(...main_.map(x => Date.parse(x.from))) : null, now = Date.now(), from = now - HOUR, nets = value('networks'), open = (at.state.seen_networks || []).filter(s => !nets.some(n => n.cidrs.includes(s.cidr))), begins = start != null && start > now;
  const track = (name, note_, c, kind) => h('div', { class: `tr ${kind || ''}`, style: { '--c': c } }, h('div', { class: 'hd' }, h('span', { class: 'chip' }), h('div', null, h('div', { class: 'nm' }, name), note_ && h('small', null, note_)), h('div', { class: 'amt' }, '?')), h('div', { class: 'ln' }, gap(0, 1, kind ? on.length ? 'no full hour yet' : 'no data yet' : '')));
  const box_ = (title, text) => h('li', null, h('i'), h('span', null, h('b', null, title), h('small', null, text)));
  return [on.length ? say('The tape is running', main_.length ? `${many(on.length, 'device is', 'devices are')} set up. Counting ${begins ? 'starts at' : 'started with the hour at'} ${hourName(start)}. ${start + HOUR > now ? `The first total is there soon after ${hourName(start + HOUR)}.` : 'The first totals are there.'}` : 'Flows are stored, but no device counts yet. Say in Admin, under Counting, whom to trust.') : say('Ready, but the tape is empty', 'No device sends yet. The first flow of a device that you add starts the recording by itself, day or night.'),
    h('div', { class: 'desk' }, h('div', { class: 'stack' }, h('div', { class: 'deck' }, ruler('The last hour', from, now), track('Everything', 'each packet once', 'var(--Master)', 'master'), nets.map(n => track(n.name, '', colour(n.name))), on.length > 0 && track('Internet', 'up is upload, down is download', colour('internet'))),
      line(go('Open Mix', '/#/mix', on.length ? 'btn main' : 'btn'), go('Go to Admin', '/#/admin', on.length ? 'btn' : 'btn main'), !on.length && go('Back to the device help', '#devices'))),
    h('div', { class: 'ins' }, lcd(on.length ? 'Coming in' : 'Listening', pace(at), on.length ? 'Flows from the devices you added.' : `Send to ${target}.`),
      h('section', { class: 'box' }, h('h2', null, 'Still unknown'), h('ul', { class: 'unk' }, open.length > 0 && box_(`${many(open.length, 'network has', 'networks have')} no name`, open.map(x => x.cidr).slice(0, 3).join(', ')), box_('Machines show as addresses', 'Names can come later, in Admin'), box_('What is usual here', 'Takes about a week of recording'), box_('Traffic no device sees', 'Two machines on a simple switch, for example'), box_('Your clock', `Times are in ${value('timezone')}. Admin can change that, under Limits`)))))];
}

const STEPS = { devices: [1, devices], networks: [2, networks], done: [3, done] };
let shown = '';
function draw() {
  const key = Object.hasOwn(STEPS, location.hash.slice(1)) ? location.hash.slice(1) : 'devices', [i, body] = STEPS[key], root = $('#view'), had = document.activeElement, from = had?.selectionStart;
  root.replaceChildren(...[steps(i), at.ended && ended(when(at.ended / 1000), async () => { await signInAgain(me.name).then(() => look()).catch(() => {}); draw(); }), body(), unsafe(me)].flat(9).filter(Boolean));
  document.title = `${$('h1', root).textContent} · Heavy Flow`;
  if (shown && shown !== key) { scrollTo(0, 0); $('h1', root).focus({ preventScroll: true }); }
  else if (had?.id && had !== document.activeElement) { const now = document.getElementById(had.id); now?.focus({ preventScroll: true }); try { if (from != null) now?.setSelectionRange(from, from); } catch { /* not a text field */ } }
  shown = key;
}

export async function setup(root, who) {
  me = who;
  onEnd(() => signInAgain(who.name));
  onDraft(() => {});
  await Promise.all([load(), look()]);
  draw();
  addEventListener('hashchange', draw);
  const again = async () => {
    if (!document.hidden && !draft.busy && !at.ended && !$('dialog[open]')) { await look(true).catch(() => {}); if (!/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName)) draw(); }
    setTimeout(again, 3000);
  };
  setTimeout(again, 3000);
}
