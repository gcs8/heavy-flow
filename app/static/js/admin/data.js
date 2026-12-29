// Storage, and backup and restore.

import { h, button } from '../dom.js';
import { field, lockedField, main, note, pad, question } from '../forms.js';
import { bytes, plural } from '../format.js';
import { DAY, clockText, monthDay, parts } from '../time.js';
import { before, locked, set, value } from './draft.js';
import { onOff, plain } from './fields.js';
import { low, moment, when } from './words.js';
import { job, look } from './worker.js';

/** A tape of the disk. more: what a change adds. */
export const disk = (used, more, total) => h('div', { class: 'tape', role: 'img', 'aria-label': used == null || !total ? 'Unknown how full the disk is' : `${bytes(used + more)} of ${bytes(total)}` }, used == null || !total ? h('span', { class: 'gap all' }) : [h('i', { class: 'r', style: { width: `${Math.min(100, used / total * 100)}%` } }), more > 0 && h('i', { class: 'plus', style: { width: `${Math.min(100, more / total * 100)}%` } })]);

export const storage = { draw(at) {
  const { used, total, per_day: perDay } = at.state.disk || {}, was = before('keep.raw_days'), raw = value('keep.raw_days'), extra = perDay == null || used == null || !total ? null : (raw - was) * perDay, sum = extra == null ? null : used + extra, tight = sum > total * .85;
  const ranges = { 'keep.endpoint_days': [90, 180, 365, 730, 1825], 'keep.zone_days': [365, 730, 1825, 3650] };
  const pick = (path, title, text) => { const days = value(path), all = [...new Set([...ranges[path], days])].sort((a, b) => a - b), say = n => n % 365 ? plural(n, 'day') : plural(n / 365, 'year'); return pad(null, locked(path) ? lockedField(title, say(days), locked(path)) : field(title, h('select', { id: path, onchange: event => { set(path, Number(event.target.value)); at.redraw(); } }, all.map(n => h('option', { value: n, selected: n === days }, say(n)))), text, path)); };
  return [raw === was ? 'How long to keep things' : extra == null ? 'Will that fit? Nobody can tell' : tight ? 'That gets tight' : 'That fits', extra == null ? 'Heavy Flow does not know yet how much a day takes on this disk.' : h('p', null, raw === was ? [h('b', null, `${bytes(used)} of ${bytes(total)}`), ` is in use. One more day of every flow takes about ${bytes(perDay)}.`] : [`That is about ${bytes(Math.abs(extra))} ${extra > 0 ? 'more' : 'less'} than now, so `, h('b', null, bytes(Math.max(0, sum))), ` of ${bytes(total)}.${tight ? ' Heavy Flow asks for 15% free.' : ''}`]),
    pad('The disk', disk(extra != null && extra < 0 ? sum : used, Math.max(0, extra || 0), total), h('div', { class: 'leg' }, h('span', { class: 'ink' }, 'In use'), extra > 0 && h('span', { class: 'plus' }, 'added by this change'), h('span', { class: 'lane' }, 'Free'))),
    pad(null, locked('keep.raw_days') ? lockedField('Every flow', plural(raw, 'day'), locked('keep.raw_days')) : h('div', { class: 'fader', 'data-path': 'keep.raw_days' }, h('label', { for: 'raw' }, 'Every flow'), h('input', { class: 'fd', id: 'raw', type: 'range', min: Math.min(7, was), max: Math.max(90, was), value: raw, 'aria-valuetext': plural(raw, 'day'), oninput: event => { set('keep.raw_days', Number(event.target.value)); at.redraw(); } }), h('output', { class: 'v', for: 'raw' }, plural(raw, 'day')), h('small', null, 'Every address and port, to the second. This takes the most room.'))),
    h('div', { class: 'two' }, pick('keep.endpoint_days', 'Hourly history', 'Who talked to whom, per hour.'), pick('keep.zone_days', 'Totals per network', 'For the long view in Year.'))];
} };

// ---- nights

const dayOf = at => { const p = parts(at); return `${p.year}-${p.month}-${p.day}`; };
/** The last 14 nights: the backup of each, or none. Null when nobody can tell. */
function nights(list) {
  if (!list) return null;
  // Newest first. A backup is listed only when it was read back and found good. A day can have several.
  const byDay = list.map(x => x.name).reduce((all, name) => all.set(dayOf(moment(name)), [...all.get(dayOf(moment(name))) || [], name]), new Map());
  return Array.from({ length: 14 }, (_, i) => { const at = Date.now() - (13 - i) * DAY; return { at, backups: byDay.get(dayOf(at)) || [] }; });
}
const good = night => night.backups.length > 0;
export function nightList(list) {
  const all = nights(list);
  if (!all) return h('div', { class: 'tape', role: 'img', 'aria-label': 'Unknown which nights have a backup' }, h('span', { class: 'gap all' }));
  return [h('div', { class: 'nights', role: 'img', 'aria-label': `${all.filter(good).length} of the last 14 days have a good backup` }, all.map(x => h('i', { class: good(x) ? null : 'no' }))), h('div', { class: 'ends' }, h('span', null, monthDay(all[0].at)), h('span', null, 'today'))];
}

/** Before the first night. Null once there is a backup, or when nobody can tell. */
export function firstBackup(at) {
  if (at.state.backup?.list?.length !== 0 || !before('backup.enabled')) return null;
  const now = (at.jobs || []).some(x => x.kind === 'backup' && (x.state === 'waiting' || x.state === 'running')), [hour, minute] = before('backup.at').split(':');
  return `The first one ${now ? 'is being made now' : `runs at ${clockText(+hour, minute)}`}.`;
}

function contents(copy, brief = false) {
  if (copy.records == null) return 'Contents unknown';
  const { devices, networks, hours, records } = copy;
  if (!devices && !networks && !records) return brief ? 'Empty' : 'Empty: no devices, no history';
  const traffic = hours ? `${bytes(copy.bytes)} in ${plural(hours, 'hour')}` : records ? plural(records, 'record') : 'no history';
  if (brief && records) return traffic;
  return `${plural(devices, 'device')}, ${plural(networks, 'network')}, ${traffic}`;
}

const preferred = list => list.find(x => x.records) || list.find(x => x.devices || x.networks || x.records == null) || list[0];
let night = null, told = '';
export const backup = { draw(at) {
  const { list, last_ok: ok, last_error: error, size } = at.state.backup || {}, all = nights(list), redraw = at.redraw;
  const selected = list?.find(x => x.name === night) || preferred(list || []), one = selected?.name;
  const picked = all?.find(day => day.backups.includes(one)), went = at.jobs?.find(x => x.kind === 'restore');
  const run = async (kind, args, text) => {
    told = '';
    try { await job(kind, args); told = text; } catch (problem) { told = `That did not start: ${problem.message}`; }
    await look(true);
    redraw();
  };
  const restore = async () => { if (await question(`Go back to ${when(one)}?`, [contents(selected), 'Heavy Flow first makes a backup of now. If that fails, nothing changes. To come back to now, restore that newest backup.', 'The settings, people and history of the older backup replace what is here. Everybody has to sign in again, with the password from then.'], [['no', 'Keep everything as it is'], ['yes', 'Go back']]) === 'yes') await run('restore', { name: one }, 'Going back. The site may be away for a while.'); };
  return [!at.state.backup ? 'Is there a backup? Nobody can tell' : error ? 'The last backup failed' : ok ? 'The last backup went well' : 'No backup yet', [ok != null && h('p', null, h('b', null, size == null ? 'Unknown size' : bytes(size)), `, made ${when(ok)}.`), error ? h('p', null, error) : firstBackup(at) && h('p', null, firstBackup(at)), value('backup.enabled') === false && low('The nightly backup is off')],
    pad(null, h('div', { class: 'boxh' }, h('h2', null, 'The last 14 days'), all && h('span', { class: 'note' }, 'Pick one to go back to it')), all ? h('div', { class: 'nights pick', role: 'group', 'aria-label': 'Backups' }, all.map((x, i) => h('button', { type: 'button', id: `night-${i}`, disabled: !good(x), 'aria-label': `${monthDay(x.at)}${good(x) ? '' : ', none'}`, 'aria-pressed': good(x) ? String(x === picked) : null, onclick: () => { night = preferred(list.filter(b => x.backups.includes(b.name))).name; redraw(); } }, String(parts(x.at).day)))) : nightList(null)),
    told && h('p', { class: 'box', role: 'status' }, told),
    went?.state === 'done' && h('section', { class: 'box' }, h('h2', null, 'You went back'), h('p', null, `That was ${when(went.started)}. The state from before is in the backup made right then. Restore it to undo this.`)),
    h('div', { class: 'two' }, one && pad(`Go back to ${when(one)}`, h('p', null, 'It replaces what is here. Heavy Flow first makes a backup of now, so you can come back: restore that newest one.'), h('p', null, contents(selected)), list.length > 1 && field('Backups by time', h('select', { id: 'which', onchange: event => { night = event.target.value; redraw(); } }, list.map(x => h('option', { value: x.name, selected: x.name === one, 'aria-label': `${when(x.name)} · ${contents(x)}` }, `${when(x.name)} · ${contents(x, true)}`)))), h('ul', { class: 'unk' }, h('li', null, h('i', { class: 'full' }), h('span', null, h('b', null, 'Comes back'), h('small', null, 'history, totals, networks, devices, names, people'))), h('li', null, h('i'), h('span', null, h('b', null, 'Does not'), h('small', null, 'single flows, which are too big to back up')))), h('div', { class: 'line' }, main('Restore this one', restore, { id: 'restore' }))),
      pad('Every night', onOff('backup.enabled', 'Back up every night', '', at), h('div', { class: 'three' }, plain('backup.at', 'At', { type: 'time' }), plain('backup.keep', 'Backups to keep', { inputmode: 'numeric' }, { number: true })), note('A backup also holds the passwords and tokens of this install. Keep a copy on another machine: if this disk breaks, both are gone.'), h('div', { class: 'line' }, button('Back up now', () => run('backup', {}, 'The backup has started.')))))];
} };
