// The question of Explore. It lives in the address, so a link always asks the same thing:
//   #/explore?a=h:nas&b=n:servers&dir=ab&svc=2049&t=7d&by=b

import { iso, ms, DAY, HOUR, spanName } from './time.js';
import { list, plural } from './format.js';
import { isAlso, isOut, itemName, split } from './names.js';
import { address } from './state.js';

const EMPTY = { a: [], b: [], dir: 'both', svc: [], proto: [], exp: [], t: '1d', by: 'svc', m: 'b', raw: '', scale: '', rows: '' };
const KINDS = { h: 'host', n: 'network', i: 'ip', as: 'as' };
const BY = { svc: 'service', proto: 'protocol', a: 'a', aip: 'a_ip', b: 'b', bip: 'b_ip', pair: 'pair', net: 'network_pair', exp: 'exporter', cport: 'client_port' };
const UNIT = { b: 'bytes', p: 'packets', r: 'rate' };
const DIRECTION = { both: 'both', ab: 'a_to_b', ba: 'b_to_a' };

const encode = text => encodeURIComponent(text).replace(/%3A/g, ':').replace(/%2F/g, '/');
const decode = text => { try { return decodeURIComponent(text); } catch { return text; } };
const shorten = item => item.replace(/^(-?\+?)(host|network|ip|as):/, (_, out, kind) => out + Object.keys(KINDS).find(k => KINDS[k] === kind) + ':').replace(/^(-?\+?)client:/, '$1c');
const lengthen = text => text.replace(/^(-?\+?)(h|n|i|as):/, (_, out, kind) => `${out}${KINDS[kind]}:`);

/** Reads a question from an address. Unknown filters are kept, so that the API can refuse them instead of ignoring them. */
export function read(query) {
  const q = structuredClone(EMPTY);
  for (const pair of query.split('&')) {
    const at = pair.indexOf('='), name = pair.slice(0, at), value = pair.slice(at + 1);
    if (at < 1 || !(name in EMPTY) || !value) continue;
    if (Array.isArray(EMPTY[name])) {
      const items = value.split(',').filter(Boolean).map(decode);
      q[name] = [...new Set(name === 'svc' ? items.map(x => x.replace(/^(-?\+?)c(\d)/, '$1client:$2')) : name === 'proto' ? items.map(x => x.toLowerCase()) : items.map(lengthen))];
    } else q[name] = decode(value);
  }
  if (!(q.by in BY)) q.by = EMPTY.by;
  if (!(q.m in UNIT)) q.m = EMPTY.m;
  if (!(q.dir in DIRECTION)) q.dir = EMPTY.dir;
  if (!span(q.t)) q.t = EMPTY.t;
  if (q.scale !== 'same') q.scale = '';
  if (q.rows !== 'all') q.rows = '';
  return q;
}

function write(changes) {
  const q = { ...EMPTY, ...changes }, out = [];
  for (const [name, usual] of Object.entries(EMPTY)) {
    if (Array.isArray(usual)) { if (q[name].length) out.push(`${name}=${q[name].map(x => encode(shorten(x))).join(',')}`); } else if (q[name] && q[name] !== usual) out.push(`${name}=${encode(q[name])}`);
  }
  return out.join('&');
}
/** The address of a question. It keeps the current scale unless `changes` names one. */
export const link = ({ scale, ...changes }) => address('explore', { query: write(changes), own: scale == null ? {} : { scale: scale || 'own' } });
export const isStart = q => !write({ ...q, by: EMPTY.by, m: EMPTY.m, scale: '', rows: '' });
export const unit = q => UNIT[q.m];

/** "1d", or a range of whole UTC hours such as 2026-12-23T03Z_2026-12-23T10Z. */
const stamp = moment => iso(moment).slice(0, 13) + 'Z';
export const range = (from, to) => `${stamp(from)}_${stamp(to)}`;
export function span(t) {
  const last = /^([1-9]\d{0,3})d$/.exec(t);
  if (last) return { days: +last[1] };
  const ends = /^(\d{4}-\d\d-\d\dT\d\d)Z_(\d{4}-\d\d-\d\dT\d\d)Z$/.exec(t);
  if (!ends) return null;
  const from = ms(`${ends[1]}:00:00Z`), to = ms(`${ends[2]}:00:00Z`);
  return to > from ? { from, to } : null;
}
/** The period as API parameters. */
export function period(t) {
  const s = span(t);
  return s.days ? { last: s.days === 1 ? '24h' : `${s.days}d` } : { from: iso(s.from), to: iso(s.to) };
}
export const periodName = t => { const s = span(t); return !s.days ? spanName(s.from, s.to) : s.days === 1 ? 'Last 24 hours' : s.days === 365 ? 'Last year' : `Last ${plural(s.days, 'day')}`; };
/** Roughly how long, in days. */
export const days = t => { const s = span(t); return s.days || (s.to - s.from) / DAY; };
export const hours = t => { const s = span(t); return s.days ? s.days * 24 : (s.to - s.from) / HOUR; };

/** The API has no use for what an item was before it was left out. */
const plainOut = item => item.replace(/^-\+/, '-');
export const params = (q, limit) => ({
  a: q.a.map(plainOut), b: q.b.map(plainOut), direction: DIRECTION[q.dir], service: q.svc.map(plainOut), protocol: q.proto, exporter: q.exp, ...period(q.t),
  by: BY[q.by], unit: UNIT[q.m], source: q.raw ? 'raw' : 'auto', limit,
});

/** What is asked for: "Storage and Docker", "nas in Storage", "SMB within client port 51000". Empty if anything goes. */
export function wantedName(items) {
  const isPlace = item => split(item).kind === 'network', base = items.filter(x => !isOut(x) && !isAlso(x));
  const steps = items.filter(isAlso).reverse().map(x => [itemName(x), isPlace(x)]);
  if (base.length) steps.push([list(base.map(itemName)), base.every(isPlace)]);
  // The place goes last, whichever was picked first.
  return steps.sort((x, y) => x[1] - y[1]).map(([name, place], i) => (i ? place ? ' in ' : ' within ' : '') + name).join('');
}

export function sideName(items) {
  const wanted = wantedName(items), out = items.filter(isOut).map(itemName);
  return (wanted || (out.length ? 'everything' : 'anything')) + (out.length ? ` except ${list(out)}` : '');
}
