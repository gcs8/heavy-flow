// What the worker of this install knows, and the work it can be given. Shared by Admin and setup.

import { ask } from '../ask.js';
import { thisHour, HOUR, DAY, iso } from '../time.js';
import { draft } from './draft.js';

/** Null and missing mean: nobody can tell. The page says so. */
export const at = { state: {}, jobs: null, flows: null, data: {} };
const quietly = (path, calm) => ask('GET', path, undefined, calm).catch(problem => { if (problem.status === 401) throw problem; return null; });
export async function look(calm = false) {
  const from = performance.now(), timed = flows => { at.took = flows && (performance.now() - from) / 1000; return flows; };
  try {
    const [state, jobs, flows] = await Promise.all(['/api/admin/state', '/api/admin/jobs', '/api/status?last=24h'].map((path, i) => i < 2 ? quietly(path, calm) : quietly(path, calm).then(timed)));
    const found = state || {}, collector = found.collector;
    if (jobs) at.restoring = (jobs.jobs || jobs).find(j => j.kind === 'restore' && ['running', 'waiting'].includes(j.state))?.restore_name;
    Object.assign(at, { state: collector?.state ? { ...found, ...collector, collector: collector.state } : found, jobs: jobs?.jobs || jobs, flows, ended: null, heard: Date.now() });
  } catch (problem) {
    if (problem.status === 401) at.ended ||= at.heard || Date.now();
    throw problem;
  }
}
export async function job(kind, args = {}) {
  const result = await ask('POST', '/api/admin/jobs', { kind, args, version: draft.version });
  if (kind === 'restore') at.restoring = args.name;
  return result;
}
/** Use whole hours, including the one that finishes after the save. */
export function again(days, since = 0) {
  const now = thisHour(), first = Math.max(Date.parse(at.flows?.recording_started) || 0, since);
  const start = Math.max(now - days * DAY + 3 * HOUR, Math.floor(first / HOUR) * HOUR);
  return { from: iso(Math.min(now, start)), to: iso(now + HOUR) };
}

export async function rebuild(days, since) {
  await job('backup');
  await job('rebuild', again(days, since));
}
