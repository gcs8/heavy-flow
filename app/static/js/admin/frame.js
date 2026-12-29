// The frame of Admin: the menu, the heading, what is being worked on, and the bar with unsaved changes.
// A section is { draw(at), load?(at) }. draw returns [heading, text, ...nodes]. at holds what the page knows.

import { $, h, button } from '../dom.js';
import { ask, session, signOut } from '../ask.js';
import { ended, faults, fail, forget, line, question, signInAgain, tog, unsafe } from '../forms.js';
import { before, dirty, draft, drop, forCollector, forSignIn, load, nameOf, onDraft, said, save, settle } from './draft.js';
import { quiet, strangers } from './devices.js';
import { clockName, monthDay, thisHour } from '../time.js';
import { when } from './words.js';
import { at, look, rebuild } from './worker.js';

const MENU = [
  [null, [['overview', 'Overview', 'overview']]],
  ['Traffic', [['networks', 'Networks', 'networks'], ['devices', 'Devices', 'devices'], ['counting', 'Counting', 'counting'], ['names', 'Machine names', 'names']]],
  ['Data', [['storage', 'Storage', 'data'], ['backup', 'Backup and restore', 'data']]],
  ['Access', [['people', 'People and sign-in', 'access'], ['oidc', 'OIDC', 'access']]],
  ['System', [['alerts', 'Alerts and metrics', 'system'], ['limits', 'Limits', 'system'], ['about', 'Updates and about', 'system']]],
];
const PAGES = Object.fromEntries(MENU.flatMap(group => group[1]).map(([key, text, file]) => [key, { text, file }]));
const JOBS = { apply: 'New settings for the collector', rebuild: 'Rebuilding history', restore_counted: 'Finishing the restore', backup: 'Backup', restore: 'Going back to a backup', test_alert: 'Test message', check_update: 'Looking for updates', providers: 'Provider names' };

/** Hides a failed job that was read. */
const read = new Set();

const stuck = x => x.state === 'attention';
async function unstick(job, way) {
  try {
    await ask('POST', `/api/admin/jobs/${job.id}/${way}`, {});
    if (job.kind === 'restore') at.restoring = way === 'back' ? job.safety : job.restore_name;
    draft.problem = '';
  } catch (problem) { draft.problem = problem.message; }
  await look(true);
  at.redraw();
}

function progress(job) {
  if (job.state === 'waiting') {
    if (job.retry_at && !job.tries) {
      const which = job.retry_at * 1000 <= thisHour() + 15 * 60e3 ? 'previous' : 'running';
      return `The ${which} hour follows at ${when(job.retry_at)}.`;
    }
    return job.error || 'Waits for its turn.';
  }
  if (job.step && ['rebuild', 'restore_counted'].includes(job.kind)) {
    const time = Date.parse(job.step.replace(' ', 'T') + 'Z');
    return `${monthDay(time)}, ${clockName(time)}, ${job.percent ?? 0}%`;
  }
  return job.percent == null ? 'Working.' : `${job.percent}%`;
}

function working() {
  const jobs = at.jobs || [], now = jobs.find(x => x.state === 'running') || jobs.findLast(x => x.state === 'waiting');
  const newest = kind => jobs.filter(x => x.kind === kind).sort((a, b) => b.id - a.id)[0], bad = Object.keys(JOBS).map(newest).filter(x => x?.state === 'failed');
  // A rebuild is queued with a backup before it, and does not run without it. Both failures are told as one.
  const rebuilt = bad.find(x => x.kind === 'rebuild'), blame = rebuilt && bad.find(x => x.kind === 'backup' && x.id < rebuilt.id && x.version === rebuilt.version), failed = bad.filter(x => !read.has(x.id) && !(blame && x === rebuilt)), stopped = x => x === blame;
  return [now && h('section', { class: 'box pad' }, h('h2', null, JOBS[now.kind] || now.kind), h('p', null, progress(now)),
    now.percent != null ? h('progress', { max: 100, value: now.percent, 'aria-label': JOBS[now.kind] || now.kind }) : h('div', { class: 'run', 'aria-hidden': 'true' }, h('i'))),
  // It keeps its place in the line, so nothing after it runs.
  jobs.filter(stuck).map(x => fail(`${JOBS[x.kind]}: that needs you`, h('p', null, x.error || 'Nobody wrote down why.'), h('p', null, x.kind === 'restore' ? 'Until this is done, no other work runs and settings cannot be saved.' : 'Until this is done, no other work runs. You can save settings, and they take effect afterwards.'),
    line(button('Try again', () => unstick(x, 'retry'), { class: 'btn main', id: `retry-${x.id}` }), x.kind === 'restore' && x.safety && button('Go back to how it was', async () => {
      if (await question('Go back to how it was?', `This puts the backup from just before in place, made ${when(x.safety)}. The backup you picked is not used.`, [['no', 'Keep waiting'], ['yes', 'Go back']]) === 'yes') await unstick(x, 'back');
    }, { id: `back-${x.id}` })))),
  failed.map(x => fail(`${JOBS[x.kind]}: that failed`, h('p', null, x.error || 'Nobody wrote down why.', x.kind === 'apply' && ' The collector went back to the last settings that worked.', x.started != null && ` Started ${when(x.started)}.`),
    stopped(x) && h('p', null, 'So nothing was rebuilt, and older hours keep their old networks. The new settings are saved and count from now on.'),
    line(stopped(x) && button('Back up and rebuild again', async () => { try { await rebuild(before('keep.raw_days')); } catch (problem) { draft.problem = problem.message; } await look(); at.redraw(); }, { class: 'btn main', disabled: dirty() }), tog('I have read it', () => { read.add(x.id); at.redraw(); }))))];
}

function clash() {
  const { theirs, both } = draft.clash, names = paths => [...new Set(paths.map(nameOf))].join(', ');
  return fail('Somebody else saved first', h('p', null, theirs.length ? `They changed: ${names(theirs)}.` : 'They saved the same values as before.', both.length > 0 && ` You both changed: ${names(both)}. If you go on, yours replaces theirs.`), h('p', null, 'Your changes are still here and not saved.'),
    line(button(both.length ? 'Go on with mine' : 'Go on', () => { settle(true); at.redraw(); }, { class: 'btn main' }), button('Throw mine away', () => { settle(false); at.redraw(); })));
}

/** The bar with what is not saved yet. `more` tells what else to do after the save. */
function bar(root, left, more) {
  if (draft.clash) return clash();
  if (!dirty()) return h('p', { class: 'saved' }, draft.problem || draft.saved);
  const n = Object.keys(draft.changes).length, wrong = Object.keys(draft.fields).length > 0 || draft.problem;
  const go = async () => {
    const extra = more(), paths = await save();
    if (!paths) return $('.bad', root)?.focus();
    forget(root);
    if (forSignIn(paths) && !(await session(true)).role) await signInAgain(at.who.kind === 'local' ? at.who.name : '').catch(() => {});
    try { if (extra) await extra.run(); } catch (problem) { draft.problem = `Saved, but the work after it did not start: ${problem.message}`; }
    await look();
    if (forCollector(paths)) draft.saved = (at.jobs || []).some(stuck) ? 'Saved. It takes effect once the stuck work is done.' : 'Saved. The collector takes it over now.';
    at.redraw();
  };
  return h('div', { class: 'bar' }, h('p', null, h('b', null, `${n === 1 ? '1 unsaved change' : `${n} unsaved changes`}. `), wrong ? h('span', { class: 'err' }, left.join(' ') || 'Something above needs another look.') : said().join(' ')),
    line(button('Undo', () => { drop(); at.redraw(); }, { disabled: draft.busy, id: 'undo' }), button(draft.busy ? 'Saving…' : more()?.text || 'Save', go, { class: 'btn main', disabled: draft.busy || !!wrong, id: 'save' })));
}

// ---- leaving with something unsaved

let place = '';
/** Asked before the page follows a new address. True: it stays here, at least until there is an answer. */
function stay() {
  if (!dirty() || location.hash === place) return false;
  const next = location.hash;
  history.replaceState(null, '', place);
  if (!$('dialog[open]')) question('You have unsaved changes', said(), [['stay', 'Stay here'], ['drop', 'Throw them away']]).then(answer => { if (answer === 'drop') { drop(); location.hash = next; } });
  return true;
}
const closing = event => { if (dirty()) event.preventDefault(); };

export function open(root, about, who, focus) {
  const key = Object.hasOwn(PAGES, about.args[0]) ? about.args[0] : 'overview', page = PAGES[key];
  const title = h('h1', { tabindex: -1 }, page.text), told = h('div', { class: 'told' }), body = h('div', { class: 'stack' }), foot = h('div', { class: 'stack', 'aria-live': 'polite' }), stack = h('div', { class: 'stack' }, h('div', { class: 'say one' }, h('div', null, title, told)), body, foot, unsafe(who) || '');
  const count = h('span', { class: 'cnt', hidden: true }), side = h('nav', { class: 'side', 'aria-label': 'Admin', id: 'side' }, MENU.map(([group, items]) => [group && h('p', null, group), items.map(([k, text]) => h('a', { href: `#/admin/${k}`, 'aria-current': k === key ? 'page' : null }, text, k === 'devices' && count))]), h('a', { class: 'onphone', href: '#/account' }, 'My account'), h('button', { class: 'out onphone', type: 'button', onclick: signOut }, 'Sign out'));
  const menu = h('button', { type: 'button', class: 'btn mbtn', 'aria-expanded': 'false', 'aria-controls': 'side', onclick: () => menu.setAttribute('aria-expanded', side.classList.toggle('open')) }, h('span', null, `Admin: ${page.text}`), h('span', null, 'All settings'));
  let section = null, live = true, timer = 0;
  // What the way back from a sign-in service says. It is read once.
  at.query = new URLSearchParams(about.query);
  if (about.query) history.replaceState(null, '', `#/admin/${key}`);
  place = location.hash || '#/admin';
  root.replaceChildren(h('div', { class: 'adm' }, h('div', null, menu, side), stack));
  body.append(h('section', { class: 'state', 'data-state': 'loading' }, h('p', { class: 'big', role: 'status' }, 'Reading the settings'), h('div', { class: 'run', 'aria-hidden': 'true' }, h('i'))));
  about.title(`${page.text}, Admin`);
  if (focus) title.focus({ preventScroll: true });

  /** Draws the bar and what is wrong, but leaves the fields alone while somebody types. */
  const quick = () => {
    if (!live || !section) return;
    if (at.ended && at.restoring) {
      clearTimeout(timer);
      $('header.top')?.remove();  // The account and its navigation no longer belong to this page.
      const back = h('h1', { tabindex: -1 }, `The site is back at ${when(at.restoring)}.`);
      root.replaceChildren(h('section', { class: 'box pad' }, back,
        h('p', null, 'Sign in with the name and password from then.'),
        button('Sign in', () => location.assign('/signin'), { class: 'btn main' })));
      back.focus();
      return;
    }
    const left = faults(body, draft.fields), had = document.activeElement?.id;
    const next = h('div', null, at.ended && ended(when(at.ended / 1000), async () => { await signInAgain(who.kind === 'local' ? who.name : '').then(() => look()).catch(() => {}); redraw(); }), working(), bar(root, draft.problem && !Object.keys(draft.fields).length ? [draft.problem] : left, () => section.extra?.(at)));
    // Screen readers hear the bar only when it says something new.
    if (next.innerHTML !== foot.innerHTML) foot.replaceChildren(...next.childNodes);
    if (had && document.activeElement === document.body) document.getElementById(had)?.focus({ preventScroll: true });
    const news = quiet(at).length + strangers(at).length;
    count.textContent = news;
    count.hidden = !news;
    count.title = 'need a look';
  };
  const redraw = () => {
    if (!live || !section) return;
    const had = document.activeElement, id = body.contains(had) ? had.id : '', from = had?.selectionStart;
    const [head, text, ...nodes] = section.draw(at);
    title.textContent = head;
    told.replaceChildren(...[text].flat(3).filter(Boolean).map(t => t instanceof Node ? t : h('p', null, t)));
    body.replaceChildren(...nodes.flat(9).filter(Boolean));
    quick();
    const now = id && document.getElementById(id);
    if (now) { now.focus({ preventScroll: true }); try { if (from != null) now.setSelectionRange(from, from); } catch { /* not a text field */ } }
  };
  Object.assign(at, { who, redraw, reload: async () => { if (section.load) at.data[key] = await section.load(at); redraw(); } });
  onDraft(quick);
  addEventListener('beforeunload', closing);
  (async () => {
    try {
      const [found] = await Promise.all([import(`./${page.file}.js`), dirty() ? null : load(), look()]);
      if (!live) return;
      const wanted = found[key];
      if (wanted.load) at.data[key] = await wanted.load(at);
      if (!live) return;
      if (!dirty()) Object.assign(draft, { saved: '', problem: '' });
      section = wanted;
      redraw();
    } catch (problem) {
      if (live) body.replaceChildren(h('section', { class: 'state', 'data-state': 'failed', role: 'alert' }, h('p', { class: 'big' }, problem.status === 403 ? 'Only an admin can open this' : 'The settings did not load'), h('p', null, problem.message), button('Try again', () => { view.leave(); view = open(root, about, who, true); })));
    }
  })();
  // New facts are drawn while nobody types.
  const again = async () => {
    if (live && section && !document.hidden && !draft.busy && !at.ended) {
      await look(true).catch(() => {});
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName) || $('dialog[open]')) quick(); else redraw();
    }
    if (live) timer = setTimeout(again, (at.jobs || []).some(x => x.state === 'running' || x.state === 'waiting') ? 2000 : 10000);
  };
  timer = setTimeout(again, 5000);
  let view = { leave() { live = false; clearTimeout(timer); onDraft(() => {}); removeEventListener('beforeunload', closing); } };
  return { stay, leave: () => view.leave() };
}
