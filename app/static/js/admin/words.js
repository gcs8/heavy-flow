// Times, numbers and address ranges in words, for Admin and setup.

import { h } from '../dom.js';
import { DAY, clockName, hourName, monthDay, parts } from '../time.js';

/** Seconds, an ISO time, or the name of a backup: 20261228T042000Z. */
export const moment = x => x == null ? null : typeof x === 'number' ? x * 1000 : Date.parse(x.replace(/^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z$/, '$1-$2-$3T$4:$5:$6Z'));
const today = at => monthDay(at) === monthDay(Date.now()) && Math.abs(Date.now() - at) < DAY;
/** "4:05 PM" today, "Dec 23, 4:05 PM" before. Unknown stays unknown. */
export const when = x => { const at = moment(x); return at == null || Number.isNaN(at) ? 'an unknown time' : today(at) ? clockName(at) : `${monthDay(at)}, ${clockName(at)}`; };
const NUMBERS = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten'];
export const many = (n, word, more = `${word}s`) => `${NUMBERS[n] ?? n} ${n === 1 ? word : more}`;
export const low = text => h('p', { class: 'low' }, h('span', null, text));
/** A value that may be missing. */
export const known = (x, show = String) => x == null ? 'unknown' : show(x);

// ---- the ruler and lanes of the last hours

const percent = x => `${(x * 100).toFixed(3)}%`;
export const gap = (a, b, text) => [h('span', { class: 'gap', style: { left: percent(a), width: percent(b - a) } }), text && b - a > (text.length > 8 ? .2 : .06) && h('span', { class: 'tag', style: { left: percent((a + b) / 2), top: '50%', transform: 'translate(-50%,-50%)' } }, text)];
const on = (a, b) => h('span', { class: 'on', style: { left: percent(a), width: percent(b - a) } });
/** A lane from `from` to `to`. ranges: when something came. null: nobody knows. */
export function lane(from, to, ranges, blank = 'not recording yet') {
  if (!ranges) return h('div', { class: 'ln' }, gap(0, 1, 'unknown'));
  const at = x => Math.min(1, Math.max(0, (x - from) / (to - from))), out = [];
  let end = 0;
  for (const [a, b] of [...ranges].sort((x, y) => x[0] - y[0])) {
    if (b <= from) continue;
    if (at(a) > end) out.push(gap(end, at(a), end ? '' : blank));
    out.push(on(Math.max(end, at(a)), at(b)));
    end = Math.max(end, at(b));
  }
  if (end < .995) out.push(gap(end, 1, end ? 'off' : ranges.length ? 'off' : blank));
  return h('div', { class: 'ln' }, out);
}
export function ruler(text, from, to, mark) {
  const hour = 36e5, step = (to - from) / hour > 12 ? 3 : 0, ticks = [];
  if (step) for (let x = Math.ceil(from / hour) * hour; x < to; x += hour) { if (parts(x).hour % step === 0 && (to - x) / (to - from) > .07) ticks.push([x, hourName(x)]); }
  else for (const x of [.02, .35, .68]) ticks.push([from + (to - from) * x, clockName(from + (to - from) * x)]);
  return h('div', { class: 'tr ruler' }, h('div', { class: 'hd' }, text), h('div', { class: 'ln' }, ticks.map(([x, t], i) => h('span', { class: i % 2 ? 't' : 't odd', style: { left: percent((x - from) / (to - from)) } }, t)), mark && h('span', { class: 'mk l', style: { left: percent(Math.max(.2, (mark[0] - from) / (to - from))) } }, mark[1])));
}

// ---- address ranges

/** An address as a number, or null. */
function number(text) {
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(text)) return text.split('.').every(x => x < 256) ? { value: text.split('.').reduce((n, x) => n * 256n + BigInt(x), 0n), bits: 32 } : null;
  const halves = text.toLowerCase().split('::');
  if (!text.includes(':') || halves.length > 2) return null;
  const [left, right] = halves.map(x => x ? x.split(':') : []), missing = 8 - left.length - (right?.length || 0);
  const all = right ? [...left, ...Array(Math.max(0, missing)).fill('0'), ...right] : left;
  return all.length === 8 && all.every(x => /^[0-9a-f]{1,4}$/.test(x)) ? { value: all.reduce((n, x) => n * 65536n + BigInt(`0x${x}`), 0n), bits: 128 } : null;
}
export const isAddress = text => number(text) != null;
/** { from, size, bits } of "192.0.2.0/24", or null. */
export function range(text) {
  const [address, length, more] = text.split('/'), n = number(address);
  if (!n || more !== undefined || !/^\d{1,3}$/.test(length || '') || +length > n.bits) return null;
  return { from: n.value, size: 1n << BigInt(n.bits - length), bits: n.bits };
}
/** Where an address is in a range, from 0 to 1, or null. */
export function within(address, r) {
  const n = number(address);
  return n && n.bits === r.bits && n.value >= r.from && n.value < r.from + r.size ? Number((n.value - r.from) * 10000n / r.size) / 10000 + .5 / Number(r.size) : null;
}
/** "192.0.2.0 to .63" */
export function spelled(text) {
  const r = range(text);
  if (!r) return '';
  if (r.bits === 128) return r.size === 1n ? 'one address' : '';
  const show = n => [24n, 16n, 8n, 0n].map(s => n >> s & 255n), a = show(r.from), b = show(r.from + r.size - 1n), same = a.findIndex((x, i) => x !== b[i]);
  return same < 0 ? 'one address' : `${a.join('.')} to ${same === 0 ? '' : '.'}${b.slice(same).join('.')}`;
}
