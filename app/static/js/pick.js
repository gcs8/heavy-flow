// Type-ahead over everything the API knows: hosts, addresses, networks, providers and services.

import { $, h, debounce } from './dom.js';
import { Line } from './api.js';
import { learn, colour, itemNetwork, networkName, thingName, bare } from './names.js';
import { hasProvider, credit } from './parts.js';

let serial = 0;
// One question at a time for all fields: typing in one ends the search of another.
const line = new Line();
/** Ends a search that nobody waits for any more. */
export const stopLooking = () => line.cancel();

const small = s => [
  s.type === 'network' ? (s.item.endsWith(':internet') ? 'every provider' : s.ranges?.length ? `network, ${s.ranges.slice(0, 2).join(', ')}` : 'network')
    : s.type === 'service' ? 'service' : s.type === 'client_port' ? 'client port' : s.type === 'range' ? 'address range' : s.type === 'provider' ? `internet provider${s.name ? `, AS${s.as}` : ''}`
      : [s.kind, s.type === 'host' && (s.addresses || (s.name && s.address ? [s.address] : [])).join(', '), s.type === 'address' && (s.name ? `${s.name}, this address only` : 'one address'), s.network && networkName(s.network)].filter(Boolean).join(', '),
  s.raw_only && 'raw flows only',
].filter(Boolean).join(', ');

/**
 * box: "any" or "service", what to look for. only: keeps suggestions that pass. take(suggestion): it was chosen.
 * back(): Backspace in an empty field. paste(text): returns true if it took the text.
 */
export function picker({ id, box, label, placeholder, describedby, only = null, take, back, paste, aside = () => '' }) {
  const listId = `list-${id}-${++serial}`;
  let found = [], hint = '', current = -1, answered = null, pending = null;
  const pop = h('div', { class: 'pop', id: listId, role: 'listbox', 'aria-label': 'Suggestions', hidden: true });
  const input = h('input', {
    id, type: 'text', role: 'combobox', 'aria-expanded': 'false', 'aria-controls': listId, 'aria-autocomplete': 'list', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false',
    placeholder, 'data-box': box, 'aria-label': label, 'aria-describedby': describedby,
  });
  const close = () => { pop.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); current = -1; };
  const paint = message => {
    pop.replaceChildren(...message ? [h('p', null, message)] : found.map((s, i) => h('div', { role: 'option', id: `${listId}-${i}`, 'data-i': i, 'aria-selected': String(i === current), style: { '--c': s.box === 'service' ? 'var(--Master)' : colour(s.network || itemNetwork(s.item)) } },
      h('i'), h('span', null, s.item.startsWith('-') && h('em', null, 'not '), s.type === 'network' ? networkName(bare(s.item).slice(8)) : thingName(s), h('small', null, [small(s), aside(s)].filter(Boolean).join(', '))))), ...(hint ? [h('p', null, hint)] : []));
    pop.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    if (current >= 0 && !message) { input.setAttribute('aria-activedescendant', `${listId}-${current}`); $('[aria-selected=true]', pop)?.scrollIntoView({ block: 'nearest' }); } else input.removeAttribute('aria-activedescendant');
  };
  const look = async () => {
    const text = input.value.trim();
    hint = '';
    if (box === 'service' && !text) { found = []; answered = text; return paint('Type a name such as SMB, or a port number.'); }
    const mine = pending = {};      // the same text can be asked for twice
    input.setAttribute('aria-busy', 'true');
    try {
      const answer = await line.ask('/api/suggest', { q: text, box, limit: only ? 40 : 10 });
      if (input.value.trim() !== text) return;
      found = answer.suggestions.filter(only || Boolean).slice(0, 10);
      found.forEach(learn);
      hint = answer.notes?.find(n => n.code === 'no_provider_names')?.text || '';
      if (hasProvider(found)) credit(true);
      answered = text;
      current = text && found.length ? 0 : -1;
      if (document.activeElement === input) paint(found.length ? '' : box === 'service' ? 'No service by that name. A port number works too.' : 'Nothing by that name. An address, a range such as 192.0.2.0/24, or AS15169 works too.');
    } catch (problem) {
      if (problem.kind !== 'cancelled') {
        found = []; answered = null; current = -1;
        if (document.activeElement === input) paint(problem.kind === 'refused' ? problem.message : 'Suggestions are not available right now. Full addresses still work.');
      }
    } finally { if (pending === mine) { pending = null; input.removeAttribute('aria-busy'); } }
  };
  const soon = debounce(look, 140);
  const choose = i => { const s = answered === input.value.trim() ? found[i] : null; if (!s) return; soon.stop(); line.cancel(); close(); input.value = ''; found = []; answered = null; take(s); };

  input.addEventListener('input', () => { found = []; answered = null; current = -1; soon(); });
  input.addEventListener('click', () => { if (pop.hidden) look(); });
  input.addEventListener('blur', () => { soon.stop(); line.cancel(); setTimeout(close, 150); });
  input.addEventListener('paste', e => { if (paste?.(e.clipboardData?.getData('text') || '')) e.preventDefault(); });
  input.addEventListener('keydown', async e => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (pop.hidden || answered !== input.value.trim()) { soon.stop(); await look(); }
      if (answered === input.value.trim() && found.length) { current = Math.max(0, Math.min(found.length - 1, current + (e.key === 'ArrowDown' ? 1 : -1))); paint(); }
    } else if (e.key === 'Escape') { if (!pop.hidden) { e.preventDefault(); e.stopPropagation(); close(); } }
    else if (e.key === 'Enter') {
      e.preventDefault();
      const text = input.value.trim();
      // Typed faster than the answer came: wait for the list that belongs to this text.
      if (text && answered !== text) { soon.stop(); await look(); if (input.value.trim() !== text) return; }
      choose(text ? Math.max(0, current) : current);
    } else if (e.key === 'Backspace' && !input.value && back) { e.preventDefault(); close(); back(); }
  });
  pop.addEventListener('pointerdown', e => e.preventDefault());
  pop.addEventListener('click', e => { const option = e.target.closest('[data-i]'); if (option) choose(+option.dataset.i); });
  return { input, pop };
}

// ---- pasted lists

const ipv4 = text => { const p = text.split('.'); return p.length === 4 && p.every(x => /^\d{1,3}$/.test(x) && +x < 256); };
function addressItem(text) {
  const [address, bits, extra] = text.split('/');
  if (extra != null || (bits != null && !/^\d{1,3}$/.test(bits))) return null;
  if (ipv4(address)) return bits == null || +bits <= 32 ? `ip:${text}` : null;
  if (!address.includes(':') || !/^[0-9a-f:.]+$/i.test(address) || +bits > 128) return null;
  try { new URL(`http://[${address}]`); return `ip:${text}`; } catch { return null; }
}
/** Turns pasted text into items. Names are looked up through `line`; what nothing is called by that name is reported back. */
export async function understand(text, line) {
  const pieces = text.split(/[,;\n\r\t]+/).map(x => x.trim()).filter(Boolean).flatMap(x => { const each = x.split(/\s+/); return each.length > 1 && each.every(y => addressItem(y.replace(/^[-!]/, ''))) ? each : [x]; });
  const items = [], unknown = [];
  for (const piece of pieces.slice(0, 200)) {
    const out = /^[-!]/.test(piece) ? '-' : '', word = piece.replace(/^[-!]/, '').trim(), provider = /^as\s?(\d{1,10})$/i.exec(word);
    let item = addressItem(word) || (provider && `as:${provider[1]}`);
    if (!item && word) {
      const { suggestions } = await line.ask('/api/suggest', { q: word, box: 'side', limit: 10 });
      const hit = suggestions.find(s => [s.label, s.name].some(n => n?.toLowerCase() === word.toLowerCase()));
      if (hit) { learn(hit); item = hit.item; }
    }
    if (item) items.push(out + item); else unknown.push(piece);
  }
  return { items, unknown };
}
