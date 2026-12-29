// Networks: a range of addresses with a name, and what a change means for the past.

import { $, h, button } from '../dom.js';
import { ask } from '../ask.js';
import { code, line, note, tog } from '../forms.js';
import { colour } from '../names.js';
import { monthDay } from '../time.js';
import { add, before, dirty, edit, locked, newId, set, value } from './draft.js';
import { gap, many, moment, range, spelled, when, within } from './words.js';
import { again, rebuild as rebuildHistory } from './worker.js';

const NAMES = ['Home', 'Servers', 'Storage', 'Cameras', 'Guest', 'IoT', 'Lab'];
const split = text => text.split(/[\s,]+/).filter(Boolean);
export const suggestions = () => h('datalist', { id: 'names' }, NAMES.map(x => h('option', { value: x })));

// ---- which addresses of a range were seen: from the site's own hourly history

const marks = new Map();
let asking = false;
/** Asks for one range after the other, and puts each answer into the row it is for. */
export async function mark(root) {
  if (asking) return;
  asking = true;
  for (let el; (el = root.isConnected && [...root.querySelectorAll('[data-range]')].find(x => x.dataset.range && !marks.has(x.dataset.range)));) {
    const text = el.dataset.range;
    marks.set(text, await ask('GET', `/api/talkers?last=7d&limit=500&of=${encodeURIComponent(`ip:${text}`)}`).catch(() => null));
    for (const row of root.querySelectorAll('[data-range]')) if (row.dataset.range === text) paint(row);
  }
  asking = false;
}
function paint(row) {
  const text = row.dataset.range, r = range(text), found = marks.get(text), count = $('.amt b', row), ln = $('.ln', row), told = row.dataset.seen;
  // The history has whole hours only. Until then, the worker may at least know how many there are.
  const known = found && found.status !== 'no_data' ? found.talker_count : told ? Number(told) : null;
  count.textContent = known ?? '?';
  count.nextSibling.textContent = known == null ? 'unknown' : 'seen';
  if (!r) return ln.replaceChildren();
  if (!found || found.status === 'no_data') return ln.replaceChildren(...gap(0, 1, !marks.has(text) ? 'asking' : found ? 'no full hour yet' : 'unknown').filter(Boolean));
  ln.replaceChildren(...found.talkers.map(x => within(x.address, r)).filter(x => x != null).map(x => h('span', { class: 'seen', style: { left: `${x * 100}%` } })));
}
const ruled = text => h('div', { class: 'tr ruler low2' }, h('div', { class: 'hd' }, text), h('div', { class: 'ln' }, h('span', { class: 't first' }, 'first address'), h('span', { class: 't end' }, 'last')));

/** One row. n: { name, cidrs }, change(part), remove() or null. */
function row(n, i, { change, remove, seen, fresh, path, readOnly }) {
  const one = n.cidrs.length === 1 ? n.cidrs[0] : '', label = n.name || n.cidrs[0] || 'the new network';
  const spell = h('small', null, spelled(one) || (n.cidrs.length > 1 ? `${n.cidrs.length} ranges` : ''));
  const el = h('div', { class: `tr${fresh ? ' new' : ''}`, style: { '--c': colour(n.name) }, 'data-range': one && range(one) ? one : '', 'data-seen': seen }, h('div', { class: 'hd' }, h('span', { class: `chip${n.name ? '' : ' dash'}` }),
    h('div', { 'data-path': `${path}.name` }, h('input', { class: 'in', id: `${path}-name`, 'data-name': true, value: n.name, placeholder: 'Name it', 'aria-label': `Name of ${n.cidrs[0] || 'the new network'}`, list: 'names', maxlength: 100, disabled: readOnly, oninput: event => { const name = event.target.value.trim(); el.style.setProperty('--c', colour(name)); $('.chip', el).classList.toggle('dash', !name); change({ name }); } })),
    h('div', { class: 'rg', 'data-path': `${path}.cidrs` }, h('input', { class: 'in mono', id: `${path}-cidrs`, value: n.cidrs.join(', '), placeholder: '192.0.2.0/24', 'aria-label': `Range of ${label}`, spellcheck: 'false', disabled: readOnly, oninput: event => { const cidrs = split(event.target.value); spell.textContent = cidrs.length === 1 ? spelled(cidrs[0]) : ''; change({ cidrs }); }, onchange: () => { const text = split($(`[id="${path}-cidrs"]`)?.value || ''); el.dataset.range = text.length === 1 && range(text[0]) ? text[0] : ''; paint(el); mark(el.parentNode); } }), spell),
    h('div', { class: 'amt' }, h('b', null, '?'), h('small', null, 'unknown')), remove && !readOnly ? tog('×', remove, { class: 'tog rm', 'aria-label': `Take out ${label}` }) : h('span')), h('div', { class: 'ln' }));
  paint(el);
  return el;
}
export function table(text, rows) {
  const el = h('div', { class: 'deck nets', 'data-path': 'networks' }, ruled(text), rows.map(([n, options], i) => row(n, i, options)));
  setTimeout(mark, 0, el);
  return el;
}

// ---- the section in Admin

let rebuild = true;
const fresh = n => !before('networks').some(x => x.id === n.id);
/** Networks whose addresses belong to something else than before. A new name alone moves nothing. */
const moved = () => {
  const was = before('networks'), is = value('networks');
  return [...is.filter(n => {
    const old = was.find(x => x.id === n.id);
    return String(old?.cidrs || '') !== String(n.cidrs) || (old && old.kind !== n.kind);
  }), ...was.filter(x => x.cidrs.length && !is.some(n => n.id === x.id))];
};

export function past(at) {
  const all = moved();
  if (!dirty()) return null;
  if (!all.length) return value('networks').some(n => before('networks').some(x => x.id === n.id && n.name !== x.name))
    && note('A new name also appears on past traffic. No rebuild is needed.');
  const one = all.length === 1 && fresh(all[0]) && all[0].name;
  return askPast(at, { title: one ? `${one} is new. What about the past?` : 'Addresses move. What about the past?', text: one ? `Count past flows in ${all[0].cidrs.join(', ')} under ${one}, or leave them where they are.` : 'History keeps the old networks unless it is counted again.',
    stays: 'stays as it is', becomes: one ? `becomes ${one}` : 'counted again', paint: colour(one || all[0].name) });
}
/** Whether a change also counts for the hours that are over. Networks and sampling rates ask the same way. */
export function askPast(at, { title, text, stays, becomes, paint, since = 0 }) {
  const span = again(before('keep.raw_days'), since), start = moment(at.flows?.recording_started);
  const from = moment(span.from), older = start != null && start < from;
  const left = older ? Math.min(.8, Math.max(.2, (from - start) / (Date.now() - start))) : 0;
  const titleFrom = since > (start || 0) && since >= from ? 'Rebuild since you added it'
    : start == null ? 'Rebuild recorded hours' : `Rebuild from ${when(span.from)}`;
  const choice = (yes, title, text) => h('label', { class: 'rad' }, h('input', { type: 'radio', name: 'past', id: `past-${yes}`, checked: rebuild === yes, onchange: () => { rebuild = yes; at.redraw(); } }), h('span', null, h('b', null, title), h('small', null, text)));
  return h('section', { class: 'fail', 'aria-labelledby': 'past' }, h('h2', { class: 'big', id: 'past' }, title),
    h('p', null, text),
    h('div', { class: 'then' }, h('div', { class: 'bar2', 'aria-hidden': 'true' }, (left > 0 || !rebuild) && h('span', { style: { width: rebuild ? `${left * 100}%` : '99%' } }, h('span', { class: 'tag' }, stays)), h('span', { class: 'new2', style: { '--c': paint } }, rebuild && h('span', { class: 'tag' }, becomes))),
      h('div', { class: 'ends' }, h('span', null, start != null ? monthDay(start) : 'start'), rebuild && older && h('span', null, monthDay(from)), h('span', null, 'now'))),
    h('div', { role: 'radiogroup', 'aria-labelledby': 'past' },
      choice(true, titleFrom, `A backup comes first. The running hour follows at ${when((moment(span.to) + 15 * 60e3) / 1000)}.`),
      choice(false, 'Only from now on', 'Nothing older changes.')));
}

export const thenRebuild = (asked, since) => rebuild && asked && dirty() ? { text: 'Save, back up and rebuild', run: () => rebuildHistory(before('keep.raw_days'), since) } : null;

export const rebuildNetworks = () => thenRebuild(moved().length);

export const networks = {
  draw(at) {
    const all = value('networks'), readOnly = locked('networks'), seen = (at.state.seen_networks || []).filter(s => !all.some(n => n.cidrs.includes(s.cidr)));
    const remove = i => { const gone = all[i]; edit('networks', i, null);
      // Names and rules must not point at a network that is gone.
      if (value('hosts').some(x => x.network === gone.id)) set('hosts', value('hosts').map(x => x.network === gone.id ? { ...x, network: null } : x));
      if (value('counting.inside').length) set('counting.inside', value('counting.inside').map(x => ({ ...x, networks: x.networks.filter(id => id !== gone.id) })).filter(x => x.networks.length));
      at.redraw(); };
    const hold = h('div', null, past(at)), grow = cidrs => { add('networks', { id: newId(), name: '', cidrs, site: '', kind: 'normal' }); at.redraw(); document.getElementById(`networks.${value('networks').length - 1}-name`)?.focus(); };
    return [all.length ? many(all.length, 'network') : 'No network yet', [h('p', null, 'A network is a range of addresses with a name. If ranges overlap, the most specific one wins.'), readOnly && note('Networks are set by ', code(readOnly), '. Change them there, then restart.')],
      suggestions(), all.length > 0 && table('Name, range, addresses seen in 7 days', all.map((n, i) => [n, { path: `networks.${i}`, readOnly, fresh: fresh(n), remove: () => remove(i), seen: at.state.seen_networks?.find(s => n.cidrs.includes(s.cidr))?.addresses, change: part => { edit('networks', i, part); hold.replaceChildren(...[past(at)].filter(Boolean)); } }])),
      !readOnly && line(button('Add a network', () => grow([]), { id: 'grow' })),
      !readOnly && seen.length > 0 && h('section', { class: 'box' }, h('h2', null, 'Seen, but in no network'), h('ul', { class: 'unk' }, seen.map(s => h('li', null, h('i'), h('span', null, h('b', null, s.cidr), h('small', null, s.addresses == null ? 'unknown how many addresses' : `${s.addresses} address${s.addresses === 1 ? '' : 'es'}`)), tog('Name it', () => grow([s.cidr]), { 'aria-label': `Name it: ${s.cidr}` }))))),
      hold];
  },
  extra: rebuildNetworks,
};
