// Picks the view for the address, and keeps the line in the header honest.

import { $, $$, h, debounce, phone } from './dom.js';
import { Line } from './api.js';
import { credit } from './parts.js';
import { plural } from './format.js';
import { ago, hourName, ms, zoneShort } from './time.js';
import { stopLooking } from './pick.js';
import { mix } from './mix.js';
import { explore } from './explore.js';
import { host } from './host.js';
import { year } from './year.js';

const views = { mix, explore, solo: host, year }, root = $('#view');
let name = '', view = null, began = 0, reported = true, visit = 0;

function route() {
  if (view?.stay?.()) return;
  const [path, query = ''] = location.hash.replace(/^#\/?/, '').split(/\?(.*)/s), [first, ...rest] = path.split('/'), next = Object.hasOwn(views, first) ? first : 'mix';
  if (next === name && view?.update?.(query)) return;
  const args = rest.map(x => { try { return decodeURIComponent(x); } catch { return x; } }), moved = name !== '';
  // Admin and My account do not show the newest flow, and must not keep a session alive by asking for it.
  if (view?.still) setTimeout(check, 1200, false);
  view?.leave();
  stopLooking();
  credit(false);
  // First load starts at navigation time (0); a redirect from #/solo to #/solo/NAME keeps its start.
  if (!moved) { began = 0; reported = false; }
  else if (next !== name || reported) { began = performance.now(); reported = false; }
  // Opened in the background: it draws only when someone looks.
  if (document.hidden) reported = true;
  const mine = ++visit, target = next === 'solo' ? 'host' : next, from = began;
  const drawn = () => {
    if (reported || mine !== visit) return;
    reported = true;
    requestAnimationFrame(() => {
      if (mine !== visit) return;
      const elapsed = Math.max(0, Math.min(300000, Math.round(performance.now() - from)));
      fetch(`/api/felt?view=${target}&device=${phone() ? 'phone' : 'wide'}&ms=${elapsed}`, { keepalive: true }).catch(() => {});
    });
  };
  name = next;
  document.body.dataset.view = next;
  for (const a of $$('[data-nav]')) if (a.dataset.nav === next) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  view = views[next](root, { args, query, title: text => { document.title = `${text} · Heavy Flow`; }, drawn });
  if (moved) { scrollTo(0, 0); $('h1', root)?.focus({ preventScroll: true }); }
}
// Time spent in the background says nothing about speed.
document.addEventListener('visibilitychange', () => { if (document.hidden) reported = true; });
addEventListener('hashchange', route);
$('.skip').addEventListener('click', event => { event.preventDefault(); ($('h1', root) || root).focus(); });

let width = innerWidth;
addEventListener('resize', debounce(() => { if (innerWidth !== width) { width = innerWidth; view?.redraw?.(); } }, 150));

// ---- the newest flow, in the header

const line = new Line(), health = $('#health');
let status = null, at = 0, failed = null;
function paint() {
  if (failed?.code === 'http_401') return health.replaceChildren(h('strong', { class: 'alarm' }, 'Your sign-in has ended.'), ' ', h('button', { class: 'out', type: 'button', onclick: () => location.reload() }, 'Sign in again'));
  if (failed) return health.replaceChildren(h('strong', { class: 'alarm' }, 'Cannot check for new flows'));
  if (!status) return;
  if (status.seconds_since_newest_flow == null) return health.replaceChildren(h('strong', { class: 'alarm' }, 'No flow was ever recorded'));
  // Exporters whose flows are stored but not counted say nothing about the numbers on this page.
  const counted = status.exporters.filter(x => x.counted !== false && x.seconds_since_last_flow != null), live = counted.filter(x => x.state === 'recording').length;
  if (!counted.length) return health.replaceChildren(h('strong', { class: 'alarm' }, 'No flow was counted yet'));
  const seconds = Math.min(...counted.map(x => x.seconds_since_last_flow)) + (Date.now() - at) / 1000;
  const newest = seconds > 600 ? h('strong', { class: 'alarm' }, `Newest flow ${ago(seconds)}`) : `Newest flow ${ago(seconds)}`;
  health.replaceChildren(newest, `${live ? ` from ${plural(live, 'device')}` : ''}. Totals to ${hourName(ms(status.period.to))} ${zoneShort}.`);
}
async function check(fresh = true) {
  if (document.hidden || view?.still) return;
  const before = status?.period.to;
  try {
    status = await line.ask('/api/status', { last: '24h' }, { fresh });
    at = Date.now();
    failed = null;
    // Another hour is complete: a page left open on a wall shows it too.
    if (before && before !== status.period.to) view?.refresh?.();
  } catch (problem) { if (problem.kind === 'cancelled') return; failed = problem; }
  paint();
}
document.addEventListener('visibilitychange', () => check());
setInterval(check, 60e3);
setInterval(paint, 5e3);
// Managed installs only: who is signed in, the way out, My account, and Admin for an admin.
if ('managed' in document.documentElement.dataset) Object.assign(views, await import('./session.js'));
route();
// The view asks first. Its own status question often answers this one too.
setTimeout(check, 1200, false);
