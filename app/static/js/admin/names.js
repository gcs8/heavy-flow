// Machine names: a name for one or more addresses.

import { h, button } from '../dom.js';
import { ask } from '../ask.js';
import { code, field, line, lockIcon, main, note, tog } from '../forms.js';
import { bytes, whole } from '../format.js';
import { colour } from '../names.js';
import { add, edit, locked, set, value } from './draft.js';
import { isAddress } from './words.js';

let find = '', opened = null, bulk = false, limit = 60;
const row = (network, name, sub, middle, right, end) => h('li', { class: 'rw', style: { '--c': colour(network) } }, h('i'), h('div', null, h('b', null, name), sub && h('small', null, sub)), h('div', null, middle), h('div', null, right), h('div', { class: 'end' }, end));
const mono = text => h('span', { class: 'mono' }, text), place = network => network || 'no network';
const split = text => text.split(/[\s,;]+/).filter(Boolean);

/** Lines such as "192.0.2.17 walnut" or "walnut, 192.0.2.17". */
function read(text, hosts) {
  const out = hosts.map(x => ({ ...x })), wrong = [];
  for (const one of text.split('\n').map(x => x.trim()).filter(x => x && !x.startsWith('#'))) {
    const words = split(one), addresses = words.filter(isAddress), name = words.find(x => !isAddress(x));
    if (!name || !addresses.length) { wrong.push(one); continue; }
    const old = out.find(x => x.name.toLowerCase() === name.toLowerCase());
    if (old) old.addresses = [...new Set([...old.addresses, ...addresses])]; else out.push({ name, addresses, network: null });
  }
  return { out, wrong };
}

export const names = {
  load: () => ask('GET', '/api/talkers?last=7d&limit=500&of=-network:internet').catch(() => null),
  draw(at) {
    const hosts = value('hosts'), nets = value('networks'), readOnly = locked('hosts'), seen = at.data.names?.status === 'no_data' ? null : at.data.names, netName = id => nets.find(n => n.id === id)?.name;
    const owned = new Set(hosts.flatMap(x => x.addresses)), talkers = (seen?.talkers || []).filter(x => x.type === 'host'), bare = talkers.filter(x => !x.name && !owned.has(x.address)), filed = talkers.filter(x => x.name && !owned.has(x.address) && !hosts.some(y => y.name === x.name));
    const match = (...all) => !find || all.some(x => String(x).toLowerCase().includes(find.toLowerCase()));
    const editor = i => { const x = hosts[i]; return h('li', { class: 'edit' }, h('div', { class: 'three' }, field('Name', h('input', { id: `hosts.${i}-name`, value: x.name, maxlength: 100, oninput: event => edit('hosts', i, { name: event.target.value }) }), null, `hosts.${i}.name`), field('Addresses', h('input', { id: `hosts.${i}-addresses`, value: x.addresses.join(', '), spellcheck: 'false', oninput: event => edit('hosts', i, { addresses: split(event.target.value) }) }), 'One machine can have several.', `hosts.${i}.addresses`),
      field('Network', h('select', { id: `hosts.${i}-network`, onchange: event => edit('hosts', i, { network: event.target.value || null }) }, h('option', { value: '' }, 'by its address'), nets.map(n => h('option', { value: n.id, selected: n.id === x.network }, n.name))), null, `hosts.${i}.network`)), line(button('Close', () => { opened = null; at.redraw(); }), button('Take the name away', () => { opened = null; edit('hosts', i, null); at.redraw(); }))); };
    const grow = addresses => { add('hosts', { name: '', addresses, network: null }); opened = value('hosts').length - 1; find = ''; at.redraw(); document.getElementById(`hosts.${opened}-name`)?.focus(); };
    const shown = hosts.map((x, i) => [x, i]).filter(([x, i]) => i === opened || match(x.name, ...x.addresses)), area = h('textarea', { rows: 6, id: 'bulk', placeholder: '192.0.2.17 walnut' });
    return [seen ? `${whole(talkers.length - bare.length)} of ${talkers.length < seen.talker_count ? `the ${whole(talkers.length)} loudest` : whole(talkers.length)} machines have a name` : hosts.length ? `${whole(hosts.length)} machines have a name` : 'No machine has a name yet', [h('p', null, 'Without one, a machine shows as its address.'), !seen && note('Nobody can tell yet which machines are the loudest.'), readOnly && note('Names are set by ', code(readOnly), '. Change them there, then restart.')],
      line(h('div', { class: 'fld one' }, h('label', { for: 'find' }, 'Find'), h('input', { id: 'find', value: find, placeholder: 'name or address', oninput: event => { find = event.target.value; at.redraw(); } })), !readOnly && [button('Add a name', () => grow([])), button('Import a list', () => { bulk = !bulk; at.redraw(); }, { 'aria-expanded': String(bulk) })]),
      bulk && h('section', { class: 'box pad fm' }, field('One machine per line, with its name and addresses', area, 'Names in this format have no spaces.', 'bulk'), line(main('Read the list', () => { const { out, wrong } = read(area.value, hosts); set('hosts', out); if (!wrong.length) bulk = false; at.redraw(); if (wrong.length) document.getElementById('bulk').value = wrong.join('\n'); }), button('Close', () => { bulk = false; at.redraw(); }))),
      bare.length > 0 && !readOnly && h('section', { class: 'stack near' }, h('h2', null, 'Loudest without a name'), h('ul', { class: 'rows' }, bare.filter(x => match(x.address)).slice(0, find ? 20 : 5).map(x => row(x.network, mono(x.address), '', place(x.network), `${bytes(x.bytes)} in 7 days`, tog('Name it', () => grow([x.address]), { 'aria-label': `Name it: ${x.address}` }))))),
      (hosts.length > 0 || filed.length > 0) && h('section', { class: 'stack near', 'data-path': 'hosts' }, h('h2', null, 'Named'), h('ul', { class: 'rows' }, shown.slice(0, limit).map(([x, i]) => i === opened && !readOnly ? editor(i) : row(netName(x.network), x.name || 'no name yet', x.addresses.length > 1 && `${x.addresses.length} addresses, one machine`, mono(x.addresses.join(', ')), place(netName(x.network)), readOnly ? lockIcon() : tog('Edit', () => { opened = i; at.redraw(); }, { 'aria-label': `Edit ${x.name}` }))),
        filed.filter(x => match(x.name, x.address)).slice(0, limit).map(x => row(x.network, x.name, '', mono(x.address), place(x.network), [lockIcon(), h('span', { class: 'note' }, 'from file')]))), shown.length > limit && button(`Show all ${shown.length}`, () => { limit = Infinity; at.redraw(); }), !shown.length && !filed.some(x => match(x.name, x.address)) && h('p', { class: 'note' }, 'No name fits.')),
      filed.length > 0 && note(lockIcon(), ' Names marked "from file" come from the file set by ', code('HEAVY_FLOW_HOSTS_FILE'), '. Change them there.')];
  },
};
