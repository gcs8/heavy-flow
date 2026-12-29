// Counting: for each kind of traffic, the devices to trust. Two devices that may see the same packets never count together
// until somebody says that they see different traffic.

import { h, button } from '../dom.js';
import { code, fail, line, main, note } from '../forms.js';
import { hourName } from '../time.js';
import { list } from '../format.js';
import { past, rebuildNetworks } from './networks.js';
import { first, locked, owner, set, setMain, startOf, value } from './draft.js';

let twice = null;       // { row, id }: what was pressed and would count something again

export const counting = { draw(at) {
  const all = value('devices').filter(d => d.enabled), main_ = value('counting.main'), inside = value('counting.inside'), internet = value('counting.internet'), nets = value('networks');
  const readOnly = ['counting.main', 'counting.internet', 'counting.inside', 'counting.separate'].map(locked).find(Boolean), name = id => all.find(d => d.id === id)?.name || 'a device', inMain = id => main_.some(x => x.device === id);
  const counts = main_.map(x => name(x.device)), virtual = nets.filter(n => n.kind !== 'normal').map(n => n.id), redraw = at.redraw;
  if (twice && !all.some(d => d.id === twice.id)) twice = null;
  const plug = (row, d, text, state, press) => { const double = twice?.row === row && (twice.id === d.id || inMain(d.id)); return h('button', { type: 'button', id: `plug-${row}-${d.id}`, class: `plug${double ? ' dbl' : ''}`, disabled: state === 'no' || readOnly, 'aria-pressed': state === 'no' ? null : String(state === 'yes' || (double && twice.id === d.id)), onclick: () => { twice = null; press?.(); redraw(); } }, h('b', null, d.name), h('small', null, double && twice.id === d.id ? 'would count again' : text)); };
  const row = (title, text, plugs) => h('div', null, h('div', { class: 'what' }, h('b', null, title), h('small', null, text)), h('div', { class: 'plugs' }, plugs));

  const pressMain = d => { if (inMain(d.id)) { setMain(main_.filter(x => x.device !== d.id)); } else if (main_.length) twice = { row: 'main', id: d.id }; else join(d.id); };
  const join = id => { if (internet?.device === id) set('counting.internet', null); setMain([...main_, owner('counting.main', id)]); };
  const between = all.map(d => d.role === 'hypervisor' ? plug('main', d, 'cannot see it', 'no') : plug('main', d, inMain(d.id) ? 'counts' : d.role === 'gateway' ? 'sees part of it' : main_.length ? 'watched, not counted' : 'does not count', inMain(d.id) ? 'yes' : 'seen', () => pressMain(d)));
  const outside = all.map(d => d.role === 'hypervisor' ? plug('internet', d, 'cannot see it', 'no')
    : internet?.device === d.id ? plug('internet', d, 'counts', 'yes', () => set('counting.internet', null))
      : inMain(d.id) ? plug('internet', d, internet ? 'sees it, not counted' : 'counts', internet ? 'seen' : 'yes', () => internet && set('counting.internet', null))
        : plug('internet', d, d.role === 'gateway' ? 'sees it, not counted' : 'watched, not counted', d.role === 'gateway' ? 'seen' : 'no', () => { if (main_.length) twice = { row: 'internet', id: d.id }; else join(d.id); }));
  const within = all.map(d => { const on = inside.find(x => x.device === d.id); return d.role !== 'hypervisor' ? plug('inside', d, 'cannot see it', 'no') : plug('inside', d, on ? 'counts' : virtual.length ? 'does not count' : 'pick its networks below', on ? 'yes' : virtual.length ? 'seen' : 'no', () => set('counting.inside', on ? inside.filter(x => x !== on) : [...inside, owner('counting.inside', d.id, { networks: virtual })])); });

  const mark = (n, on) => {
    set('networks', nets.map(x => x.id === n.id ? { ...x, kind: on ? 'vms' : 'normal' } : x));
    const now = value('networks').filter(x => x.kind !== 'normal').map(x => x.id);
    set('counting.inside', now.length ? inside.map(x => owner('counting.inside', x.device, { networks: now })) : []);
    redraw();
  };
  const other = twice && name(twice.id), leave = () => { twice = null; redraw(); }, them = counts.length > 1 ? 'the others' : counts[0];
  const blocked = twice && fail(twice.row === 'internet' ? 'This would count the internet twice' : 'This could count the same traffic twice',
    h('p', null, `${list(counts)} already ${counts.length > 1 ? 'count' : 'counts'} it. With ${other} on as well, a 1 GB ${twice.row === 'internet' ? 'download' : 'copy that passes both'} would show as 2 GB.`),
    line(main(`Leave ${other} out`, leave), button(`Trust ${other} instead of ${them}`, () => { const id = twice.id; if (twice.row === 'internet') set('counting.internet', owner('counting.internet', id)); else { if (internet?.device === id) set('counting.internet', null); setMain([owner('counting.main', id)]); } leave(); }),
      twice.row === 'main' && button('They see different traffic', () => { const id = twice.id; join(id); set('counting.separate', true); leave(); })),
    twice.row === 'main' && note('Different traffic means that no packet passes both, such as two switches with their own machines. The cable between the two must not report.'));
  return ['Who counts what?', [h('p', null, 'Several devices can see the same packet. For each kind of traffic, pick the ones to trust. Filled means it counts.'), readOnly && note('Counting is set by ', code(readOnly), '. Change it there, then restart.')],
    all.length ? h('div', { class: 'bay', 'data-path': 'counting' }, row('Between your machines', 'PC to NAS, server to server', between), row('To and from the internet', 'downloads, streaming, updates', outside), row('Between virtual machines on one host', 'never leaves the host', within)) : h('p', { class: 'box' }, 'There is no device yet. ', h('a', { href: '#/admin/devices' }, 'Go to Devices')),
    blocked, all.length > 0 && !main_.length && h('p', { class: 'low' }, h('span', null, 'No device counts traffic between your machines, so the site stays empty')),
    all.some(d => d.role === 'hypervisor') && h('section', { class: 'box' }, h('h2', null, 'Which networks hold virtual machines or containers?'), nets.length ? h('div', { class: 'line' }, nets.map(n => h('label', { class: 'rad' }, h('input', { type: 'checkbox', id: `kind-${n.id}`, checked: n.kind !== 'normal', disabled: readOnly || locked('networks'), onchange: event => mark(n, event.target.checked) }), h('span', null, n.name)))) : h('p', null, 'Name a network first. ', h('a', { href: '#/admin/networks' }, 'Go to Networks')), h('p', { class: 'note' }, 'Hosts can share these networks. Each counts only traffic that stays on that host.')),
    past(at),
    h('div', { class: 'two' }, h('section', { class: 'box' }, h('h2', null, 'From when?'), h('p', null, first() ? `The first device counts from the current hour, ${hourName(Date.parse(startOf('counting.main')))}. Later rules start with the next full hour.` : `A new rule starts with the next full hour, ${hourName(Date.parse(startOf('')))}. Older hours keep the devices that counted them.`)),
      h('section', { class: 'box' }, h('h2', null, 'Why switches first?'), h('p', null, 'They see your machines talk to each other, which a router mostly does not. With only a router, the router counts everything.')))];
}, extra: rebuildNetworks };
