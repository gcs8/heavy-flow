// The settings of Mix, Host and Year. The address is the whole state: each view takes its settings from
// there and writes back what it uses, so a reload or a shared link always shows the same. Every link to a
// view comes from address(), which carries the settings that the view has.

import { $$, wide } from './dom.js';

const WINDOWS = ['24h', '7d'];
// Which settings a view has. The others wait for the next view that does, in the links of the header.
const OWN = { mix: ['last', 'without', 'open', 'all', 'scale', 'off'], solo: ['last', 'scale', 'off'], year: ['without', 'since', 'scale', 'off'], explore: ['scale', 'off'] };
const usual = () => ({ last: wide() ? '7d' : '24h', without: new Set(), open: new Set(), all: false, since: false, scale: 'own', off: false });

export const settings = { ...usual(), host: '' };

const decode = text => { try { return decodeURIComponent(text); } catch { return text; } };
const names = text => new Set((text || '').split(',').filter(Boolean).map(decode));

/** Takes the settings of a view from its address. What the address does not name gets its default. Explore reads the rest itself. */
export function recall(view, query) {
  const p = new URLSearchParams(query), found = {
    last: WINDOWS.includes(p.get('last')) ? p.get('last') : null, without: names(p.get('without')), open: names(p.get('open')),
    all: p.get('all') === '1', since: p.get('since') === 'start', scale: p.get('scale') === 'same' ? 'same' : 'own', off: p.get('off') === '1',
  };
  for (const name of OWN[view]) settings[name] = found[name] ?? usual()[name];
  header();
}

/**
 * The address of a view with everything it shows. The window is always named, because its default depends on the screen.
 * query: what only this view knows. own: settings that differ from the current ones.
 */
export function address(view, { host = '', query = '', own = {} } = {}) {
  const s = { ...settings, ...own }, list = set => [...set].map(encodeURIComponent).join(',');
  const said = { last: s.last, without: list(s.without), open: list(s.open), all: s.all && '1', since: s.since && 'start', scale: s.scale !== 'own' && s.scale, off: s.off && '1' };
  const text = [query, ...OWN[view].filter(name => said[name]).map(name => `${name}=${encodeURIComponent(said[name]).replace(/%2C/g, ',')}`)].filter(Boolean).join('&');
  return `#/${view}${host ? `/${encodeURIComponent(host)}` : ''}${text ? `?${text}` : ''}`;
}

/** Writes the settings into the links of the header. */
function header() {
  for (const a of $$('.brand, nav [data-nav]')) { const view = a.dataset.nav || 'mix'; a.setAttribute('href', address(view, { host: view === 'solo' ? settings.host : '' })); }
}

/** Opens or closes the lanes of exporters that are off. The address keeps everything else that it says, whatever the view. */
export function unfold(open) {
  settings.off = open;
  const [path, query = ''] = (location.hash || '#/mix').split(/\?(.*)/s), rest = query.split('&').filter(x => x && !x.startsWith('off='));
  history.replaceState(null, '', [path, [...rest, ...(open ? ['off=1'] : [])].join('&')].filter(Boolean).join('?'));
  header();
}

/** Writes the settings into the address bar and into the links of the header. */
export function remember(view, host) {
  history.replaceState(null, '', address(view, { host }));
  header();
}

export function toggle(set, value) { if (set.has(value)) set.delete(value); else set.add(value); }
