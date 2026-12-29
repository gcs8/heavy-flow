// Pieces that several views share: links into other views, warnings, waiting, refusals and failures.

import { $, h, svg, words, button, phone, wide } from './dom.js';
import { bytes, capital, error, list, partOf, plural, some, stretch, whole } from './format.js';
import { HOUR, ms, clockName, firstTotal, monthDay, longDate, ago, thisHour } from './time.js';
import { learn, colour, thingName, networkName } from './names.js';
import { link } from './question.js';
import { address } from './state.js';

export const icon = () => svg('svg', { class: 'xi', viewBox: '0 0 16 16', 'aria-hidden': 'true' }, svg('path', { d: 'M5.5 3.5h7v7M12.5 3.5L3.5 12.5', fill: 'none', stroke: 'currentColor', 'stroke-width': 2 }));
/** The small arrow that opens Explore with everything filled in. */
export const toExplore = (question, label) => h('a', { class: 'xl', href: link(question), 'aria-label': `Explore ${label}`, title: 'Open in Explore' }, icon());

export const hostPage = thing => address('solo', { host: thing.name || thing.address });
/** A host links to its own page. An internet provider has none, so it opens in Explore. */
export function thingLink(thing) {
  learn(thing);
  const inside = thing.type === 'host';
  return h('a', { href: inside ? hostPage(thing) : link({ b: [thing.item] }), title: inside ? null : 'Open in Explore' }, thingName(thing));
}

// ---- attribution: asked for by the licence of the provider data

export const hasProvider = things => things.some(t => t?.type === 'provider' ? !!t.as : t?.type === 'internet_address');
export const credit = shown => { $('#credit').hidden = !shown; };

// ---- waiting, refusals and failures

/** Shows that a question is running, for how long, and how to stop it. Returns {el, stop}. */
export function waiting(text, cancel, more = '') {
  const clock = h('span', { class: 'secs' }), stop = button('Cancel', cancel, { hidden: true, 'data-cancel': true });
  const el = h('section', { class: 'state', 'data-state': 'loading' }, h('p', { class: 'big', role: 'status' }, text), h('div', { class: 'run', 'aria-hidden': 'true' }, h('i')), h('p', null, clock), stop);
  const from = Date.now(), timer = setInterval(() => {
    const s = Math.floor((Date.now() - from) / 1000);
    if (s < 1) return;
    stop.hidden = false;
    clock.textContent = `${plural(s, 'second')} so far.${s >= 4 && more ? ` ${more}` : ''}`;
  }, 250);
  return { el, stop: () => clearInterval(timer) };
}

const TITLES = { refused: 'Too much to ask at once', failed: 'The question failed', unreachable: 'No answer', cancelled: 'Cancelled' };
/** A problem in words. `actions` are buttons that get the reader out of it. */
export function trouble(problem, retry, actions = []) {
  const broad = /^(too_|not_over)/.test(problem.code), title = problem.kind === 'refused' && !broad ? 'That question does not work' : problem.code === 'not_over' ? 'Not over yet' : TITLES[problem.kind];
  const text = problem.kind === 'cancelled' ? 'You stopped this question. Nothing is shown, so nothing is out of date.' : problem.message;
  return h('section', { class: 'state', 'data-state': problem.kind, 'data-code': problem.code, role: problem.kind === 'cancelled' ? null : 'alert' },
    h('p', { class: 'big' }, title), h('p', null, text),
    problem.kind === 'failed' && h('p', { class: 'mute' }, 'This is not the same as no traffic. Nobody knows the answer right now.'),
    h('div', { class: 'acts' }, actions, problem.kind === 'refused' ? null : button(problem.kind === 'cancelled' ? 'Ask again' : 'Try again', retry, { 'data-retry': true }),
      problem.kind === 'unreachable' && button('Reload the page', () => location.reload())));
}

// ---- what an answer covers

/** What an answer really covers. Every sentence about a period starts from here. */
export function facts(answer) {
  const { asked, hours, recording_started: began } = answer.period, from = ms(asked.from), to = ms(asked.to), started = ms(began);
  // Only the API knows whether the oldest flow marks the beginning or just the limit of what is kept.
  const young = answer.notes.some(n => n.code === 'recording_started');
  const early = !young ? 0 : started == null ? hours.no_data : Math.max(0, Math.min(hours.no_data, Math.floor((Math.min(started, to) - from) / HOUR)));
  return { from, to, started, hours, early, blank: !young ? 0 : started ?? Infinity, gaps: hours.no_data - early, covered: hours.full + hours.partial };
}
/** How long a total was collected: "24 hours", "5 recorded hours", "about 209 recorded days", "a year". */
export const collected = f => f.covered < f.hours.asked ? some(f.covered, f.hours.asked, 'recorded ') : f.hours.asked >= 365 * 24 ? 'a year' : stretch(f.hours.asked);
/** A period by name, and how much of it has data when that is not all. */
export const covering = (f, name) => f.covered < f.hours.asked ? `${name}, with data for ${partOf(f.covered, f.hours.asked)}` : name;

/** Recording runs, but no hour is full yet: when the first one can be there. Else null. */
export const firstHour = f => f.blank >= f.to ? firstTotal(f.started) : null;

/** Why a period has no data. `what` is what it does not say anything about. */
export const absence = (f, status, what) => status === 'not_kept' ? 'This is older than what is kept, so nobody can tell any more whether there was traffic.'
  : firstHour(f) ? `The first total is there soon after ${firstHour(f)}.`
  : f.blank >= f.to ? `Recording had not started yet, so this says nothing about the ${what}.` : `Nothing was recorded in this period. This is a gap, not a quiet ${what}.`;

const moment = at => Date.now() - at < 20 * HOUR ? clockName(at) : `${monthDay(at)}, ${clockName(at)}`;

/** Exporters that matter for a period: expected ones that were sending in it. */
function senders(f, status) {
  const all = (status?.exporters || []).filter(x => x.state !== 'export_off' && x.expected !== false && x.counted !== false), now = status && f.to >= ms(status.now) - 2 * HOUR;
  const during = all.filter(x => x.first_flow && ms(x.first_flow) < f.to && ms(x.last_flow) >= f.from);
  // "Reads low since" needs a moment inside the period.
  return { all, now, quiet: during.filter(x => x.state === 'silent' && ms(x.last_flow) < f.to), live: now ? all.filter(x => x.state === 'recording') : during.filter(x => ms(x.last_flow) >= f.to - HOUR) };
}

/** Short warnings that belong next to the headline. `status` may be missing. */
export function warnings(answer, status) {
  if (answer.status === 'cannot_see') return [];
  const f = facts(answer), out = [], { all, now, quiet, live } = senders(f, status), gone = f.hours.not_kept;
  const apart = answer.notes?.find(n => n.code === 'not_counted');
  if (apart) out.push(apart.text);
  if (gone) out.push(`${capital(partOf(gone, f.hours.asked))} asked for ${gone === 1 ? 'is' : 'are'} gone: this data is kept for ${answer.source.kept_for}`);
  if (f.early && !firstHour(f)) out.push(f.started == null ? 'Nothing was ever recorded' : f.started >= f.to ? `Recording started ${moment(f.started)}, after this period` : f.covered && f.covered < 14 * 24 ? `Only ${some(f.covered, f.hours.asked, '')} on tape: recording started ${moment(f.started)}` : `Recording started ${longDate(f.started)}`);
  const alone = live.length === 1 && !quiet.length;
  if (alone) out.push(`Only one device ${now ? 'reports' : 'reported'}: ${live[0].label}. What it does not see is missing`);
  if (now && !live.length && all.length && f.started != null) {
    const newest = all.map(x => x.seconds_since_last_flow).filter(x => x != null);
    out.push(newest.length ? `Nothing reports now: the last flow came ${ago(Math.min(...newest))}` : 'No device that should report ever did');
  }
  for (const x of live.length ? quiet : []) out.push(`Reads low since ${moment(ms(x.last_flow))}: ${x.label} is silent`);
  const first = f.blank > f.from && f.blank < f.to ? 1 : 0;
  if (f.hours.partial > first && !quiet.length && !alone) out.push(`Reads low in ${plural(f.hours.partial - first, 'hour')}: not every device was sending`);
  if (f.gaps) out.push(`${plural(f.gaps, 'hour')} without data: nothing was recorded`);
  return out.map(text => h('p', { class: 'low' }, h('span', null, text)));
}

/** Who was sending, as rows below the tracks. "on" only where the API knows of flows, "unknown" where it says nothing. */
export const recorders = status => (status?.exporters || []).map(x => {
  const silent = x.silent_ranges.map(r => [ms(r.from), ms(r.to)]), first = ms(x.first_flow), last = ms(x.last_flow);
  const from = Math.max(ms(status.period.from), ms(status.kept.zone.goes_back_to) ?? 0), to = ms(status.period.to);
  return {
    label: x.label, note: x.state === 'recording' && first >= thisHour() ? `since ${clockName(first)}` : null, folded: x.state === 'export_off' && !x.expected,
    text: x.state === 'recording' ? x.counted === false ? 'recording, not counted' : 'recording' : x.state === 'export_off' ? 'export is off' : x.state === 'never_seen' ? 'never heard' : `silent since ${moment(last)}`,
    /** Hours are the finest the API knows, so the first and the last flow stand for their whole hour. */
    during: slot => {
      if (first == null || slot.a > last) return 'off';
      if (slot.b <= first) return 'early';
      // Silent hours are only listed inside the period of the status.
      const a = Math.max(slot.a, from), b = Math.min(slot.b, to);
      if (b <= a) return 'unknown';
      return silent.reduce((left, [c, d]) => left - Math.max(0, Math.min(b, d) - Math.max(a, c)), b - a) > 0 ? 'on' : 'off';
    },
  };
});

/** Events for the ruler: when recording began, and when a device went silent. */
export function marks(slots, f, status) {
  const out = [], place = (at, text) => { const i = slots.findIndex(s => at >= s.a && at < s.b); if (i > 0 && !out.some(([j]) => Math.abs(i - j) / slots.length < .2)) out.push([i, text]); };
  if (f.early && f.started != null) place(f.started, 'recording starts');
  for (const x of status?.exporters || []) if (x.state === 'silent') place(ms(x.last_flow), `${x.label} stops`);
  for (const r of status?.collector_gaps?.ranges.slice(-3) || []) place(ms(r.from), 'nothing recorded');
  return phone() ? out.slice(-1) : out;
}

export const slotText = slot => ({ no_data: 'Nobody was counting. A gap, not a quiet time.', early: 'Recording had not started yet.', not_kept: 'This far back is no longer kept.', cannot_see: 'This never crosses the switches.', partial: 'Reads low: part of it is missing.' })[slot.state] || 'Every exporter reported.';
export const slotBig = (slot, value, show) => ({ no_data: 'no data', early: 'not yet', not_kept: 'not kept', cannot_see: 'not visible' })[slot.state] || show(value);

// ---- lists at the playhead

const row = (network, name, small, amount, more) => h('li', { style: { '--c': colour(network) } }, h('i'), h('span', null, name, small && h('small', null, small)), h('span', { class: 'bx' }, h('b', null, amount), more));
export const nothing = slot => h('ul', { class: 'plist' }, h('li', null, h('i'), h('span', null, ({ full: 'Nothing seen here.', partial: 'Nothing seen here.', no_data: 'Dead air. The tape was not running.', early: 'Dead air. The tape was not running.' })[slot.state] || slotText(slot))));
export const amounts = items => h('ul', { class: 'plist' }, items.map(x => row(x.network, x.name, x.small, x.amount, x.more)));

/** Conversations from /api/edges, the larger direction first. */
export function edges(answer, t) {
  return answer.edges.map(e => {
    const down = e.bytes_to_client > e.bytes_to_server, [x, y] = down ? [e.server, e.client] : [e.client, e.server], service = e.service;
    learn(service);
    return {
      network: x.network, name: [thingLink(x), ' to ', thingLink(y)], small: [service?.label, error(e.sampling)].filter(Boolean).join(', '), amount: bytes(e.bytes),
      more: toExplore({ a: [x.item], b: [y.item], svc: service?.item ? [service.item] : [], t }, `${thingName(x)} to ${thingName(y)}`),
    };
  });
}
export const edgeThings = answer => answer.edges.flatMap(e => [e.client, e.server]);

// ---- boxes beside the deck

export function key() {
  const bars = (d, fill) => svg('path', { d, fill });
  const line = (sign, text) => h('div', null, sign, h('span', null, text));
  return h('section', { class: 'keyc box' }, h('h2', null, 'Reading the tracks'),
    line(h('i', null, svg('svg', { viewBox: '0 0 24 14', width: '100%', height: '100%', preserveAspectRatio: 'none', 'aria-hidden': 'true' }, bars('M2 7V2h4v5zM8 7V0h4v7zM14 7V4h4v3z', 'var(--ink)'), bars('M2 7v2h4V7zM8 7v6h4V7zM14 7v3h4V7z', 'var(--mute)'))), 'Up is sent, down is received'),
    line(h('i', null, h('span', { class: 'gap all' })), 'No data: nobody was counting, or nobody can'),
    line(h('i', null, h('span', { class: 'part all' })), 'Reads low: part of it is missing'),
    line(h('i', null, h('span', { class: 'tag nought' }, '0')), 'Counted, and none was seen'),
    line(h('i', { class: 'mid1' }, icon()), 'Opens in Explore, filled in'));
}

/** True for every install, whatever its devices are. */
export const UNSEEN = 'Only traffic that passes a counting device is here. Never seen: virtual machines that talk inside one host, unless that host counts, and devices that reach the internet through a router that does not count.';
export function caveat(answer, status) {
  const s = answer.sampling, unnamed = answer.notes.find(n => n.code === 'no_provider_names'), all = status?.exporters || [], off = all.filter(x => x.state === 'export_off' || x.state === 'never_seen').map(x => x.label), counts = all.filter(x => x.counted && !off.includes(x.label)).map(x => x.label);
  return h('section', { class: 'box' }, h('h2', null, 'How sure are we?'), h('p', null, words(
    UNSEEN, counts.length > 0 && `Counting here: ${list(counts)}.`, s.estimated && `The devices look at 1 packet in ${whole(s.one_in)}, so every figure is an estimate.`,
    off.length > 0 && `${list(off)} ${off.length === 1 ? 'does' : 'do'} not send flows.`,
    'What goes through a VPN can show up twice: as itself, and as the tunnel, which mostly counts as internet.', unnamed?.text)));
}

/** The usual level, or why there is none yet. */
export const hasUsual = usual => usual && usual.change_percent != null && usual.hours_compared >= Math.min(6, usual.hours);
export const compared = usual => usual.hours_compared < usual.hours ? `, judging by ${plural(usual.hours_compared, 'hour')} that can be compared` : '';

/** Networks named in a sentence. */
export const nameOf = network => networkName(network.name);
export const limits = () => ({ rows: phone() ? 6 : wide() ? 10 : 8, list: wide() ? 13 : 6 });
