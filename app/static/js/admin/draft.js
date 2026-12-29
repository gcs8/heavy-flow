// The settings, and the changes to them that are not saved yet. Every screen edits through here, so there is one way:
// change, see what will happen, save or throw away.

import { ask } from '../ask.js';
import { plural } from '../format.js';
import { HOUR, hourName, iso, thisHour } from '../time.js';

const PATH = '/api/admin/settings', NEEDS_COLLECTOR = /^(networks|devices|counting)/, SIGN_IN = /^(oidc|proxy|session|login)\./;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export const draft = { version: 0, now: {}, changes: {}, fields: {}, problem: '', busy: false, clash: null, saved: '' };
let tell = () => {}, timer = 0, run = 0;
/** Runs after every change, preview and save. */
export const onDraft = then => { tell = then; };

const take = got => { draft.version = got.version; draft.now = got.settings; };
export async function load() { take(await ask('GET', PATH)); }

export const value = path => path in draft.changes ? draft.changes[path] : draft.now[path]?.value;
export const before = path => draft.now[path]?.value;
export const locked = path => draft.now[path]?.locked ? draft.now[path].variable : null;
export const dirty = () => Object.keys(draft.changes).length > 0;

export function set(path, next) {
  if (same(next, before(path))) delete draft.changes[path]; else draft.changes[path] = next;
  Object.assign(draft, { fields: {}, problem: '', saved: '' });
  clearTimeout(timer);
  run++;
  if (dirty() && !draft.clash) timer = setTimeout(preview, 400);
  tell();
}
export function drop() { clearTimeout(timer); run++; Object.assign(draft, { changes: {}, fields: {}, problem: '', clash: null }); tell(); }

// ---- lists: networks, devices, hosts

/** Changes one thing in a list. A null takes it out. */
export const edit = (path, i, change) => set(path, change ? value(path).map((x, j) => j === i ? { ...x, ...change } : x) : value(path).filter((_, j) => j !== i));
/** crypto.randomUUID() is missing on plain HTTP, where most installs start. */
export const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map(x => x.toString(16).padStart(2, '0')).join('');
export const add = (path, thing) => set(path, [...value(path), thing]);

// ---- who counts

/** Nothing was counted before this hour: no device was ever picked, or only since this hour. The server checks the same. */
export const first = () => draft.now['counting.main']?.source === 'default' || (before('counting.main').length > 0 && before('counting.main').every(x => Date.parse(x.from) === thisHour()));
/** The first device counts from the current hour, so that there is something to see soon. Every later rule waits for the next one. */
export const startOf = path => iso(thisHour() + (path === 'counting.main' && first() ? 0 : HOUR));
/** A rule that was there before keeps its start. */
const known = (path, device) => [before(path)].flat().find(x => x?.device === device);
export const owner = (path, device, more = {}) => { const old = known(path, device), next = { ...old, device, from: startOf(path), ...more }; return old && same({ ...next, from: old.from }, old) ? old : next; };
/** An hour may have passed since the change was made. */
function onTime(changes) {
  const out = { ...changes }, late = (path, x) => x && x.from < startOf(path) && !same(x, known(path, x.device)) ? { ...x, from: startOf(path) } : x;
  for (const path of ['counting.main', 'counting.inside']) if (out[path]) out[path] = out[path].map(x => late(path, x));
  if (out['counting.internet']) out['counting.internet'] = late('counting.internet', out['counting.internet']);
  return out;
}
export function setMain(list) { set('counting.main', list); if (list.length < 2) set('counting.separate', false); }
/** Takes a device out of every rule: it is gone, off, or has become something else. */
export function uncount(id) {
  setMain(value('counting.main').filter(x => x.device !== id));
  set('counting.inside', value('counting.inside').filter(x => x.device !== id));
  if (value('counting.internet')?.device === id) set('counting.internet', null);
}
/** A new device. The first switch or router counts. Any further one is only watched, because it may see the same packets. */
export function addDevice(device) {
  add('devices', device);
  if (!device.enabled || device.role === 'hypervisor') return;
  const main = value('counting.main'), roles = main.map(x => value('devices').find(d => d.id === x.device)?.role);
  // A switch sees more than a router. It takes over as long as nothing was counted yet.
  if (!main.length || (device.role === 'switch' && roles.every(r => r === 'gateway') && main.every(x => Date.parse(x.from) >= thisHour()))) setMain([owner('counting.main', device.id)]);
}

// ---- asking and saving

function refused(problem) {
  if (problem.status === 409) return stale();
  draft.fields = problem.fields || {};
  draft.problem = problem.message;
}
async function preview() {
  const mine = ++run;
  try { await ask('POST', `${PATH}/preview`, { version: draft.version, changes: onTime(draft.changes) }); } catch (problem) { if (mine === run) await refused(problem); }
  if (mine === run) tell();
}
/** Somebody else saved. Shows what they changed, and lets the reader choose. */
async function stale() {
  try {
    const got = await ask('GET', PATH), theirs = Object.keys(got.settings).filter(path => !same(got.settings[path].value, before(path)));
    draft.clash = { got, theirs, both: theirs.filter(path => path in draft.changes) };
  } catch (problem) { draft.problem = problem.message; }
}
export function settle(mine) {
  take(draft.clash.got);
  draft.clash = null;
  if (!mine) return drop();
  const wanted = draft.changes;
  draft.changes = {};
  for (const [path, next] of Object.entries(wanted)) set(path, next);
  tell();
}
/** Returns the paths that were saved, or null. */
export async function save() {
  clearTimeout(timer);
  run++;
  const changes = onTime(draft.changes);
  Object.assign(draft, { busy: true, problem: '', fields: {}, saved: '' });
  tell();
  let paths = null;
  try {
    take(await ask('PUT', PATH, { version: draft.version, changes }));
    paths = Object.keys(changes);
    Object.assign(draft, { changes: {}, saved: 'Saved.' });
  } catch (problem) { await refused(problem); }
  draft.busy = false;
  tell();
  return paths;
}

// ---- in words

const NAMES = {
  networks: 'Networks', devices: 'Devices', hosts: 'Machine names', timezone: 'Time zone', max_seconds: 'Longest question', max_memory_bytes: 'Memory for one question', max_queries: 'Questions at the same time',
  'counting.main': 'Who counts', 'counting.separate': 'Who counts', 'counting.internet': 'Who counts the internet', 'counting.inside': 'Who counts virtual machines',
  'backup.enabled': 'Nightly backup', 'backup.at': 'Time of the backup', 'backup.keep': 'Backups kept', 'names.providers': 'Provider names', 'updates.check': 'Look for updates', 'alerts.url': 'Where alerts go', 'alerts.kinds': 'What to alert about',
};
export const nameOf = path => NAMES[path] || (path.startsWith('oidc.') ? 'OIDC' : path.startsWith('proxy.') ? 'Trusted proxy' : path.startsWith('keep.') ? 'Days kept' : path);
const KEPT = { 'keep.raw_days': 'every flow', 'keep.endpoint_days': 'hourly history', 'keep.zone_days': 'totals per network' };
const list = names => names.length < 4 ? names.join(', ') : `${names.slice(0, 3).join(', ')} and ${names.length - 3} more`;

function listed(path) {
  const key = path === 'hosts' ? 'name' : 'id', was = before(path), is = value(path), find = (all, x) => all.find(y => y[key] === x[key]);
  const news = is.filter(x => !find(was, x)), gone = was.filter(x => !find(is, x)), other = is.filter(x => { const old = find(was, x); return old && !same(old, x); }), say = (all, end) => all.length ? `${list(all.map(x => x.name || 'One without a name'))} ${end}.` : '';
  return [say(news, news.length > 1 ? 'are new' : 'is new'), say(other, 'changed'), say(gone, gone.length > 1 ? 'are taken out' : 'is taken out')].filter(Boolean).join(' ');
}
/** What the changes are, and what saving them does. */
export function said() {
  const paths = Object.keys(draft.changes), out = [];
  for (const path of paths) {
    if (['networks', 'devices', 'hosts'].includes(path)) out.push(listed(path));
    else if (KEPT[path]) { const was = before(path), is = value(path); out.push(`Keep ${KEPT[path]} for ${is} days instead of ${was}.${is < was ? ` The oldest ${plural(was - is, 'day')} are deleted.` : ''}`); }
  }
  const rest = [...new Set(paths.filter(p => !['networks', 'devices', 'hosts'].includes(p) && !KEPT[p]).map(nameOf))];
  if (rest.length) out.push(`${rest.join(', ')}.`);
  if (paths.some(p => p.startsWith('counting.'))) out.push(`New rules count from ${hourName(Date.parse(startOf(paths.includes('counting.main') ? 'counting.main' : '')))}.`);
  if (paths.some(p => NEEDS_COLLECTOR.test(p))) out.push('The collector restarts, which leaves a gap of a few seconds.');
  if (paths.some(p => SIGN_IN.test(p))) out.push('Everybody has to sign in again, you too.');
  if (paths.every(p => /^(max_|timezone)/.test(p))) out.push('This works for the next question, without a restart.');
  return out;
}
export const forCollector = paths => paths.some(p => NEEDS_COLLECTOR.test(p));
export const forSignIn = paths => paths.some(p => SIGN_IN.test(p));
