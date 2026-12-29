// Explore: choose what is on each side of a flow, and see how much moved and as what.

import { $, h, button, choices, phone, wide, words } from './dom.js';
import { Line } from './api.js';
import { Board, scaleChoice } from './board.js';
import { add, joined, sum, timeline, weeks } from './deck.js';
import { bytes, capital, count, error, inUnit, longCount, plural, portion, rate, share, whole } from './format.js';
import { about, bare, colour, flip, isAlso, isOut, itemName, itemNetwork, learn, networkName, settle, split, thingName } from './names.js';
import { absence, amounts, covering, credit, facts, firstHour, hasProvider, limits, marks, nothing, slotBig, slotText, UNSEEN, warnings } from './parts.js';
import { picker, understand } from './pick.js';
import { days, hours, isStart, link, params, period, periodName, range, read, sideName, wantedName, span, unit } from './question.js';
import { DAY, HOUR, dayName, fromField, hourName, hourSpan, iso, longDate, ms, spanName, toField, weekday, thisHour, zoneWord } from './time.js';
import { recall, settings } from './state.js';

const PRESETS = [
  ['Who uses the internet?', { b: ['network:internet'], by: 'a' }],
  ['Where does it go?', { b: ['network:internet'], by: 'b' }],
  ['Who talks to whom?', { by: 'pair' }],
  ['Storage traffic', { svc: ['2049', '445', '3260'], by: 'pair' }],
  ['Who asks for DNS?', { svc: ['53'], by: 'pair' }],
  ['Networks this week', { t: '7d', by: 'net' }],
  ['Addresses without a network', { a: ['network:unmapped'], by: 'aip' }],
  ['Internet without VPN', { b: ['network:internet'], svc: ['-1194', '-41641/udp', '-51820/udp'], by: 'svc' }],
];
const PROTOCOLS = [['', 'Any'], ['tcp', 'TCP'], ['udp', 'UDP'], ['icmp', 'ICMP']];
const FILTERS = { a: 'a', b: 'b', s: 'svc' };

// What outlives one question: the way back, the open filters on a phone, a message, and where the focus goes next.
const trail = [];
let message = '', messageFor = '', openFilters = false, focusNext = null, exporters = [];

export function explore(root, { query, title, drawn }) {
  const board = new Board(root, range => range ? 'In this range' : 'At the playhead', drawn), around = new Line(), pasting = new Line(), panel = h('div', { class: 'patchb' }), tools = h('div', { class: 'tb' });
  recall('explore', query);
  let q = read(query), answer = null, drawnFor = '', pastes = 0;
  root.classList.add('xq');
  root.firstElementChild.classList.add('one');
  root.firstElementChild.after(panel, tools);

  // ---- changing the question

  function ask(next, focus) {
    // Another question starts with its first rows again.
    const to = link(next.rows === q.rows ? { ...next, rows: '' } : next), from = link(q);
    stopPaste();
    focusNext = focus;
    if (to === from) return render();
    trail.push(from);
    if (trail.length > 30) trail.shift();
    location.hash = to;
  }
  const change = (part, focus) => ask({ ...q, ...part }, focus);
  const HEAD = 'h1', at = (name, value) => `[data-${name}="${CSS.escape(value)}"]`;
  /** Changes how the same answer is drawn. */
  const redraw = (part, focus) => { q = { ...q, ...part }; history.replaceState(null, '', link(q)); recall('explore', `scale=${q.scale}${settings.off ? '&off=1' : ''}`); drawPanel(); board.redraw(); $(focus, root)?.focus({ preventScroll: true }); };
  /** A message stays until the question changes. */
  const tell = (text, about) => { message = text; messageFor = link(about); };
  const say = (text, focus) => { tell(text, q); focusNext = focus; render(); };

  // ---- the panel

  function chip(item, box, i) {
    const name = split(item).value === 'internet' ? 'Internet' : itemName(item), sub = split(item).kind === 'ip' ? about(item).sub : null, list = q[FILTERS[box]];
    const drop = () => change({ [FILTERS[box]]: settle(list.filter((_, j) => j !== i)) }, `#in-${box}`);
    const keys = e => { if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); drop(); } };
    return h('span', { class: `cp ${isOut(item) ? 'not' : ''}`, style: { '--c': box === 's' ? 'var(--Master)' : colour(itemNetwork(item)) } },
      h('button', { type: 'button', class: 'cn', 'data-flip': `${box}${i}`, title: isOut(item) ? 'Include again' : 'Click to leave it out instead', onkeydown: keys, onclick: () => change({ [FILTERS[box]]: list.map((x, j) => j === i ? flip(x) : x) }, `[data-flip="${box}${i}"]`) },
        isOut(item) ? h('em', null, 'not ') : isAlso(item) && h('em', null, 'and '), name, sub && h('small', null, ` ${sub}`)),
      h('button', { type: 'button', class: 'cx', 'aria-label': `Remove ${name}`, onkeydown: keys, onclick: drop }, '\u00d7'));
  }
  const put = (question, box, item) => { const at = FILTERS[box], list = settle(question[at]).filter(x => bare(x) !== bare(item)); return { ...question, [at]: settle([...list, item]) }; };
  const boxFor = (item, box) => ['service', 'client'].includes(split(item).kind) ? 's' : box;

  function field(box, label, empty) {
    const items = q[FILTERS[box]];
    const { input, pop } = picker({
      id: `in-${box}`, box: box === 's' ? 'service' : 'any', label: box === 's' ? 'Service or port' : `Side ${label}`, placeholder: items.length ? (phone() ? 'add' : 'add another') : empty, describedby: 'xhelp',
      aside: s => box !== 's' && s.box === 'service' ? 'goes to Service' : '',
      take: s => ask(put(q, boxFor(s.item, box), s.item), `#in-${box}`),
      back: () => { if (items.length) change({ [FILTERS[box]]: settle(items.slice(0, -1)) }, `#in-${box}`); },
      paste: text => { if (!/[\s,;]/.test(text.trim())) return false; paste(text, box); return true; },
    });
    return h('div', { class: `fld ${box === 's' ? 'sv' : 'sd'}` }, h('label', { for: `in-${box}`, class: box === 's' ? null : 'jack' }, label), h('div', { class: 'cps' }, items.map((x, i) => chip(x, box, i)), input), pop);
  }
  const LOOKING = 'Looking up the list…';
  /** A paste belongs to the question it was made for. */
  function stopPaste() { pastes++; pasting.cancel(); if (message === LOOKING) message = ''; }
  async function paste(text, box) {
    stopPaste();
    const mine = pastes;
    say(LOOKING, `#in-${box}`);
    try {
      const { items, unknown } = await understand(text, pasting);
      if (mine !== pastes) return;
      const next = items.reduce((all, item) => put(all, boxFor(item, box), item), q);
      tell(`Added ${items.length}.${unknown.length ? ` Not recognised: ${unknown.slice(0, 4).join(', ')}${unknown.length > 4 ? ` and ${unknown.length - 4} more` : ''}.` : ''}`, next);
      ask(next, `#in-${box}`);
    } catch (problem) { if (mine === pastes && problem.kind !== 'cancelled') say(`The list could not be looked up: ${problem.message}`, `#in-${box}`); }
  }

  function drawPanel() {
    const start = isStart(q), narrow = phone(), s = span(q.t), custom = !s.days, set = q.svc.length + (q.proto.length ? 1 : 0) + (q.exp.length ? 1 : 0);
    const other = q.proto.filter(p => !PROTOCOLS.some(([v]) => v === p)), one = q.proto.length === 1 ? q.proto[0] : q.proto.length ? null : '';
    const protocols = [...PROTOCOLS, ...other.map(p => [p, about(`proto:${p}`).label || `Protocol ${p}`])];
    const switches = exporters.filter(x => x.state !== 'export_off'), seen = switches.length > 1 || q.exp.length > 0;
    const filters = [
      field('s', 'Service', 'any service or port'),
      h('div', { class: 'fl' }, h('span', { class: 'lb' }, 'Protocol'), choices('Protocol', one, protocols, v => change({ proto: v ? [v] : [] }, at('proto', v)), 'proto')),
      seen && h('div', { class: 'fl' }, h('span', { class: 'lb' }, 'Seen by'), choices('Exporter', q.exp.length > 1 ? null : q.exp[0] || '', [['', 'All'], ...switches.map(x => [x.item, x.label]), ...q.exp.filter(x => !switches.some(y => y.item === x)).map(x => [x, x])], v => change({ exp: v ? [v] : [] }, at('exp', v)), 'exp')),
    ];
    const end = custom ? s.to : thisHour(), begin = custom ? s.from : end - s.days * DAY;
    const times = [['1d', '24 h'], ['7d', '7 days'], ['30d', '30 days'], ['365d', '1 year']];
    // One end moved past the other takes it along.
    const setTime = moved => {
      const a = $('#t0', root).value, b = $('#t1', root).value;
      let from = fromField(a), to = fromField(b);
      if (from == null || to == null) {
        if (a && b) say(`That ${zoneWord} hour was skipped when clocks sprang forward.`, `#${moved}`);
        return;
      }
      if (to <= from) { if (moved === 't0') to = from + (end - begin); else from = to - (end - begin); }
      change({ t: range(from, to) }, `#${document.activeElement?.id || moved}`);
    };
    // `min` only says on which minute the hours start: 30 in India.
    const moment = (id, name, at) => h('input', { type: 'datetime-local', step: 3600, min: `2000-01-01T00:${toField(at).slice(-2)}`, id, 'aria-label': `${name}, ${zoneWord} time`, value: toField(at), onchange: () => setTime(id) });
    const time = h('div', { class: 'fl tm' }, h('span', { class: 'lb' }, 'Time'),
      choices('Time range', custom ? 'c' : q.t, [...times, ...(!custom && !times.some(([v]) => v === q.t) ? [[q.t, plural(s.days, 'day')]] : []), ['c', 'Custom']], v => change({ t: v === 'c' ? range(begin, end) : v }, v === 'c' ? '#t0' : `[data-time="${v}"]`), 'time'),
      custom && h('span', { class: 'cu' }, moment('t0', 'From', begin), h('span', null, 'to'), moment('t1', 'To', end)));
    const preset = i => ask({ ...read(''), ...PRESETS[i][1], scale: q.scale }, HEAD);
    panel.replaceChildren(...[
      h('div', { class: 'sides' }, field('a', 'A', narrow ? 'anything, or type a host or IP' : 'anything'),
        h('div', { class: 'mid' }, choices('Direction', q.dir, [['ab', 'A to B'], ['ba', 'B to A'], ['both', 'Both']], v => change({ dir: v }, `[data-dir="${v}"]`), 'dir'),
          button('Swap sides', () => change({ a: q.b, b: q.a, dir: { ab: 'ba', ba: 'ab', both: 'both' }[q.dir], by: { a: 'b', b: 'a', aip: 'bip', bip: 'aip' }[q.by] || q.by }, '[data-swap]'), { 'data-swap': true })),
        field('b', 'B', narrow ? 'anything, or type a host or IP' : 'anything')),
      narrow && h('details', { class: 'mf', open: openFilters || set > 0, ontoggle: e => { openFilters = e.target.open; } }, h('summary', null, `Service, protocol, exporter${set ? `: ${set} set` : ''}`), h('div', { class: 'fils' }, filters)),
      h('div', { class: 'fils' }, narrow ? null : filters, time),
      h('div', { class: 'ft' },
        h('p', { id: 'xhelp', class: 'hlp' }, message && messageFor === link(q) ? h('strong', { role: 'status' }, message) : 'Type a host, IP, range, network, provider or service. Enter adds it, a leading - leaves it out, and you can paste a whole list. Backspace removes the last one.'),
        h('div', { class: 'end' },
          !start && h('select', { class: 'btn', id: 'presel', 'aria-label': 'Presets', onchange: e => e.target.value && preset(+e.target.value) }, h('option', { value: '' }, 'Presets'), PRESETS.map(([text], i) => h('option', { value: i }, text))),
          trail.length > 0 && button('Undo', () => { focusNext = trail.length > 1 ? '[data-undo]' : '#in-a'; location.hash = trail.pop(); }, { 'data-undo': true }),
          !start && button('Copy link', copy, { 'data-copy': true }), !start && button('Reset', () => ask(read(''), '#in-a'), { class: 'btn rst', 'data-reset': true }))),
      start && h('div', { class: 'pre' }, h('span', { class: 'lb' }, 'Start with'), PRESETS.map(([text], i) => button(text, () => preset(i), { 'data-preset': i }))),
    ].filter(Boolean));

    const any = !q.a.length && !q.b.length, side = { aip: 'a', bip: 'b' }[q.by] || q.by;
    const splits = [['svc', 'Service'], ['proto', 'Protocol'], ['a', any ? 'Sender' : 'A side'], ['b', any ? 'Receiver' : 'B side'], ['pair', 'Pairs'], ['net', 'Networks'], ['exp', 'Exporter'], ['cport', 'Client port']];
    const units = [['b', 'Bytes'], ['p', 'Packets'], ['r', narrow ? 'Rate' : 'Average rate']], scale = v => redraw({ scale: v === 'same' ? v : '' }, narrow ? '#scalesel' : at('scale', v));
    const select = (id, name, list, current, pick) => h('select', { id, class: 'btn', 'aria-label': name, onchange: e => pick(e.target.value) }, list.map(([v, text]) => h('option', { value: v, selected: v === current }, text)));
    const group = (side === 'a' || side === 'b') && choices('Group as', q.by, [[side, 'Hosts'], [`${side}ip`, 'IPs']], v => change({ by: v }, `[data-group="${v}"]`), 'group');
    tools.replaceChildren(...(narrow ? [h('div', { class: 'fl' },
      select('bysel', 'Split by', splits.map(([v, text]) => [v, `By ${/side$/.test(text) ? text : text.toLowerCase()}`]), side, v => change({ by: v }, '#bysel')), select('msel', 'Unit', units, q.m, v => change({ m: v }, '#msel')),
      select('scalesel', 'Scale', [['own', 'Own scale'], ['same', 'Same scale']], q.scale || 'own', scale), group)]
      : [h('div', { class: 'fl' }, h('span', { class: 'lb' }, 'Split by'), choices('Split by', side, splits, v => change({ by: v }, `[data-by="${v}"]`), 'by'), group),
        h('div', { class: 'fl' }, h('span', { class: 'lb' }, 'Show'), choices('Unit', q.m, units, v => change({ m: v }, `[data-unit="${v}"]`), 'unit'), scaleChoice(q.scale || 'own', scale))]));
  }

  /** Draws the panel again when names or switches became known, without disturbing somebody who types. */
  function refreshPanel() {
    const active = document.activeElement, inside = panel.contains(active) || tools.contains(active);
    if (inside && (active.value && active.dataset.box !== undefined || $('.pop:not([hidden])', panel) || active.ariaBusy === 'true' || active.type === 'datetime-local')) return;
    const mark = inside && (active.id ? `#${active.id}` : Object.entries(active.dataset).map(([k, v]) => `[data-${k}="${CSS.escape(v)}"]`)[0]);
    drawPanel();
    if (mark) $(mark, root)?.focus({ preventScroll: true });
  }

  async function copy() {
    const text = location.href, done = t => { const b = $('[data-copy]', root); if (b) b.textContent = t; };
    try { await navigator.clipboard.writeText(text); done('Copied'); } catch {
      const input = h('input', { class: 'cpy', readonly: true, value: text, 'aria-label': 'Link to this view' });
      $('.cpy', root)?.remove();
      $('[data-copy]', root).after(input);
      input.select();
      done('Copy this');
    }
  }

  // ---- the answer in one line

  function headline(f) {
    const A = sideName(q.a), B = sideName(q.b), noA = !q.a.length, noB = !q.b.length, wanted = q.svc.filter(x => !isOut(x)), u = unit(q), { total, groups, status } = answer;
    const of = wanted.some(isAlso) ? ` of ${wantedName(q.svc)}` : wanted.length ? ` of ${wanted.length < 3 ? wanted.map(itemName).join(' and ') : `${wanted.length} services`}` : q.proto.length === 1 ? ` of ${q.proto[0].toUpperCase()}` : '';
    if (status === 'cannot_see') return `Out of sight: ${A} and ${B} meet at the gateway, not at the switches`;
    if (status === 'not_kept') return `Gone: ${answer.source.name === 'raw' ? 'raw flows are' : 'this data is'} kept for ${answer.source.kept_for}`;
    if (status === 'no_data') return firstHour(f) ? 'Recording' : f.started == null ? 'No data yet' : f.to <= f.started ? `Recording only started on ${longDate(f.started)}` : 'No data: nobody was counting in this whole range';
    if (status !== 'ok') return noA && noB ? `None seen${of.replace(' of', ' for')}` : noA || noB ? `None seen for ${noA ? B : A}${of}` : `None seen between ${A} and ${B}${of}`;
    const amount = bytes(total.bytes) + of, top = groups[0], single = items => items.length === 1 && !isOut(items[0]) && ['host', 'as'].includes(split(items[0]).kind);
    const sends = (x, y, noX, noY) => noX && noY ? `${amount} moved` : noX ? `${y} received ${amount}` : noY ? `${x} sent ${amount}` : `${x} sent ${amount} to ${y}`;
    let tail = '';
    if (top?.share_percent != null && !(groups.length === 1 && (q.by === 'svc' && wanted.length || q.by === 'proto' && q.proto.length || single(q[q.by[0]] || []) || q.by === 'exp'))) {
      const name = rowName(top), how = { svc: name, proto: name, a: `${q.dir === 'ab' ? 'from' : q.dir === 'ba' ? 'to' : 'with'} ${name}`, b: `${q.dir === 'ab' ? 'to' : q.dir === 'ba' ? 'from' : 'with'} ${name}`, pair: `between ${name}`, net: name.replace(/^Within/, 'within').replace(/^(?!within)/, 'between '), exp: `seen by ${name}`, cport: `on client port ${name}` };
      tail = `, ${portion(top.share_percent)} of ${u === 'packets' ? 'the packets' : 'it'} ${how[{ aip: 'a', bip: 'b' }[q.by] || q.by]}`;
    }
    return capital(q.dir === 'ab' ? sends(A, B, noA, noB) : q.dir === 'ba' ? sends(B, A, noB, noA) : noA && noB ? sends(A, B, true, true) : noA || noB ? `${noA ? B : A} moved ${amount}` : `${amount} moved between ${A.replace(' and ', ' + ')} and ${B.replace(' and ', ' + ')}`) + tail;
  }
  const rowName = g => g.type === 'pair' ? `${thingName(g.a)} and ${thingName(g.b)}` : g.type === 'network_pair' ? (g.a === g.b ? `Within ${networkName(g.a)}` : `${networkName(g.a)} and ${networkName(g.b)}`) : thingName(g);
  const rowNote = g => g.type === 'service' ? (g.port ? g.protocol : null) : g.type === 'client_port' ? g.protocol : g.type === 'provider' ? (g.name ? `AS${g.as}` : 'provider') : g.type === 'host' || g.type === 'internet_address' ? [q.by.endsWith('ip') ? g.name : g.kind, g.provider, g.network && networkName(g.network)].filter(Boolean).join(', ') : null;
  const rowKey = g => JSON.stringify([g.item, g.a?.item ?? g.a, g.b?.item ?? g.b, g.label]);

  /** Only this row: the answer that a click on its name asks for. It keeps the filters. */
  function only(g) {
    const narrow = (items, item) => {
      // A row of a service names its protocol, which the filter may leave open.
      const base = items.filter(x => !isOut(x) && !isAlso(x)), open = items === q.svc ? item.split('/')[0] : item;
      if (items.includes(`+${item}`)) return items;
      if (items.includes(`+${open}`)) return items.map(x => x === `+${open}` ? `+${item}` : x);
      return !base.length || base.includes(item) || base.includes(open) ? [...items.filter(x => isOut(x) || isAlso(x)), item] : [...items, `+${item}`];
    };
    if (g.type === 'pair') return change({ a: narrow(q.a, g.a.item), b: narrow(q.b, g.b.item), by: 'svc' }, HEAD);
    if (g.type === 'network_pair') return change({ a: narrow(q.a, `network:${g.a}`), b: narrow(q.b, `network:${g.b}`), by: 'pair' }, HEAD);
    if (g.type === 'service' || g.type === 'client_port') return change({ svc: narrow(q.svc, g.item), by: 'pair' }, HEAD);
    if (g.type === 'protocol') return change({ proto: [{ 6: 'tcp', 17: 'udp' }[g.item] || g.item], by: 'svc' }, HEAD);
    if (g.type === 'exporter') return change({ exp: [g.item], by: 'svc' }, HEAD);
    const side = q.by[0];
    return change({ [side]: narrow(q[side], g.item), by: 'svc' }, HEAD);
  }
  function without(g) {
    if (g.type === 'exporter') { const rest = exporters.filter(x => x.state !== 'export_off' && x.counted !== false && x.item !== g.item && (!q.exp.length || q.exp.includes(x.item))); return rest.length ? () => change({ exp: rest.map(x => x.item) }, HEAD) : null; }
    const at = g.type === 'service' || g.type === 'client_port' ? 'svc' : ['a', 'b', 'aip', 'bip'].includes(q.by) ? q.by[0] : null;
    return at && g.item ? () => change({ [at]: [...q[at].filter(x => bare(x) !== g.item), `-${g.item}`] }, HEAD) : null;
  }

  // ---- drawing the answer

  function show(got, status, wider) {
    answer = got;
    if (status) exporters = status.exporters;
    // Names first, because the sentences below use them. Tolerates an API without provider names.
    (answer.question?.providers || []).forEach(learn);
    answer.groups.forEach(g => { learn(g); learn(g.a?.item && g.a); learn(g.b?.item && g.b); if (g.type === 'protocol') learn({ item: `proto:${g.item}`, label: g.label }); });
    const f = facts(answer), u = unit(q), A = sideName(q.a), B = sideName(q.b), any = !q.a.length && !q.b.length, seen = answer.status === 'ok';
    // Labels and switches that this answer taught us.
    const known = JSON.stringify([[...q.a, ...q.b, ...q.svc].map(itemName), exporters.map(x => x.item)]);
    if (known !== drawnFor) { drawnFor = known; refreshPanel(); }
    // A few hours are shown inside their day, so that they have something to stand out from.
    const narrowSlots = timeline(answer.slots, f.to, f.blank), context = wider && timeline(wider.slots, ms(wider.period.asked.to), facts(wider).blank), offset = context ? context.findIndex(s => s.a === narrowSlots[0]?.a) : -1, framed = offset >= 0 && context.length > narrowSlots.length;
    const daily = framed ? context.map((s, i) => narrowSlots[i - offset] || s) : narrowSlots, frame = framed ? [offset, offset + narrowSlots.length] : null, folded = phone() && daily.length > 120 && answer.slots.size !== 'hour' ? weeks(daily) : null, slots = folded?.slots || daily;
    const fit = (track, outer) => { const all = framed ? daily.map((_, i) => track[i - offset] !== undefined ? track[i - offset] : outer?.[i] ?? null) : track; return folded ? folded.fold(all, u === 'rate') : all; };
    const none = answer.slots.start.map(() => null), way = (x, name) => x?.[name]?.track, up = q.dir === 'ba' ? 'b_to_a' : 'a_to_b';
    const single = q.dir !== 'both' || !(answer.total.b_to_a?.bytes > 0);
    const both = (x, outer) => {
      const first = fit(way(x, up) || none, way(outer, up)), second = fit(way(x, 'b_to_a') || none, way(outer, 'b_to_a'));
      return q.dir !== 'both' ? { up: first } : single ? { up: add(first, second) } : { up: first, down: second };
    };
    const lead = x => u === 'packets' ? count(x.packets) : u === 'rate' ? rate(x.bits_per_second) : bytes(x.bytes);
    const unsure = s => s.low_confidence ? h('strong', { class: 'few' }, error(s, u)) : error(s, u);
    const sampled = status?.host_file?.networks > 0;
    const more = x => {
      const parts = [share(x.share_percent), u !== 'bytes' && bytes(x.bytes), u !== 'packets' && `${count(x.packets)} packets`, u !== 'rate' && rate(x.bits_per_second), unsure(x.sampling), sampled && x.may_be_double_bytes > x.bytes / 2 && h('strong', null, 'may be double')].filter(Boolean);
      return parts.flatMap((p, i) => i ? [', ', p] : [p]);
    };
    const outer = new Map((wider?.groups || []).map(g => [rowKey(g), g])), total = both(answer.total, wider?.total), groups = answer.groups;
    // The day around the range lists its own rows. One that is missing there had nothing, unless more rows were left out: then nobody said.
    const silence = wider && !wider.rest ? Object.fromEntries(['a_to_b', 'b_to_a'].map(name => [name, { track: wider.total[name]?.track.map(v => v && 0) }])) : null;
    const beyond = groups.map(g => outer.get(rowKey(g)) || silence), rows = groups.map((g, i) => both(g, beyond[i]));
    const outside = i => framed && (i < frame[0] || i >= frame[1]), unlisted = daily.map((x, i) => outside(i) && (x.state === 'full' || x.state === 'partial') ? 'unknown' : x.state);
    const whole = add(total.up, total.down || total.up.map(() => null));
    const tracks = [{
      kind: 'master', name: capital(q.dir === 'ab' ? `${A} to ${B}` : q.dir === 'ba' ? `${B} to ${A}` : any ? 'everything' : q.a.length && q.b.length ? `${A} and ${B}` : q.a.length ? A : B),
      note: any ? 'each packet once' : q.dir === 'both' ? 'both directions' : 'one direction', amount: seen ? lead(answer.total) : answer.status === 'cannot_see' ? 'unseen' : answer.status === 'no_traffic' ? '0' : '?', colour: 'var(--Master)', ...total,
    }];
    groups.forEach((g, i) => {
      const can = !['pair', 'network_pair', 'exporter'].includes(g.type) ? !!g.item : g.type !== 'exporter' || groups.length > 1, off = groups.length > 1 && without(g);
      tracks.push({
        name: [can ? h('button', { type: 'button', class: 'nx', 'data-only': i, title: 'Show only this', onclick: () => only(g) }, rowName(g)) : rowName(g), rowNote(g) && h('span', { class: 'sb' }, ` ${rowNote(g)}`)],
        note: more(g), amount: lead(g), share: g.share_percent, colour: q.by === 'exp' ? 'var(--Master)' : colour(g.main_sender), ...rows[i], state: framed && !beyond[i] ? unlisted : null, buttons: off ? [button('Mute', off, { class: 'tog', 'data-out': i, 'aria-label': `Mute ${rowName(g)}` })] : null,
      });
    });
    const { rest } = answer, folds = rest && (folded ? folded.fold(rest.track, u === 'rate') : rest.track), restAt = i => frame ? folds[i - frame[0]] ?? null : folds[i];
    if (rest) {
      const part = 100 * (u === 'packets' ? rest.packets / answer.total.packets : rest.bytes / answer.total.bytes);
      // Which ones are the smaller ones is only known inside the range.
      tracks.push({
        name: plural(rest.count, 'smaller one'), note: more({ ...rest, share_percent: part }), amount: lead(rest), share: part, colour: 'var(--Unmapped)', up: slots.map((_, i) => restAt(i)), state: framed ? unlisted : null,
        buttons: q.rows ? null : [button('Show more', () => { q = { ...q, rows: 'all' }; history.replaceState(null, '', link(q)); $(HEAD, root).focus({ preventScroll: true }); load(); }, { class: 'tog', 'data-all': true })],
      });
    }
    // A rate is an average over the hours with data, everything else adds up.
    const time = (a, b) => u === 'rate' ? Math.max(1, sum(slots.map((s, i) => whole[i] == null ? null : s.hours), a, b)) : 1;
    const during = (track, a, b) => { const v = sum(u === 'rate' ? track.map((x, i) => x == null ? null : x * slots[i].hours) : track, a, b); return v == null ? null : v / time(a, b); };
    const line = headline(f);
    title(line);
    board.say(line, h('p', { class: 'ss' }, sentence()), warnings(answer, status && q.exp.length ? { ...status, exporters: [] } : status), ways());
    const per = folded ? 'week' : answer.slots.size, most = wide() ? 52 : 26, least = wide() ? 4.7 : 3.35;
    board.deck(`explore ${q.t}`, {
      slots, tracks, frame, sum: during, own: !q.scale, look: 'xp', height: Math.min(wide() ? 9 : 6, Math.max(least, most / Math.max(1, tracks.length - 1))).toFixed(2), show: v => inUnit(v, u), marks: marks(slots, f, status),
      hint: words(single ? 'Drag across the tracks to zoom in. Click a name to see only that.' : `Up is ${A} to ${B}. Down is the way back.${answer.total.both_ways_bytes ? ' Traffic with both ends on one side is drawn up.' : ''} Drag to zoom.`, frame && 'The dimmed hours are outside your range.'),
      go: (a, b, many) => { const from = slots[a].a, to = slots[b].b; return from === f.from && to === f.to ? null : { href: link({ ...q, t: range(from, to) }), text: many ? `Zoom to ${spanName(from, to)}` : `Zoom to this ${per}` }; },
      read: (a, b) => {
        const s = joined(slots, a, b + 1), first = during(total.up, a, b), second = total.down ? during(total.down, a, b) ?? 0 : 0, value = first == null ? null : first + second;
        return {
          time: a !== b ? spanName(s.a, s.b) : per === 'hour' ? `${dayName(s.a).slice(0, 3)} ${hourSpan(s.a)}` : (per === 'week' ? 'Week of ' : '') + dayName(s.a, true), big: slotBig(s, value, v => inUnit(v, u)),
          text: words(value != null && !single && `A to B ${inUnit(first, u)}, back ${inUnit(second, u)}.`, slotText(s), frame && (b < frame[0] || a >= frame[1] ? 'Outside your range.' : (a < frame[0] || b >= frame[1]) && 'Partly outside your range.')).join(''),
        };
      },
      moved: (a, b) => {
        const past = outside(a) || outside(b), all = during(whole, a, b) || 0, small = rest && !past ? during(slots.map((_, i) => restAt(i)), a, b) : null;
        const top = groups.map((g, k) => [g, (during(rows[k].up, a, b) || 0) + (rows[k].down && during(rows[k].down, a, b) || 0), past && framed && !beyond[k]]).filter(([, v, unlisted]) => v > 0 && !unlisted).sort((x, y) => y[1] - x[1]).slice(0, wide() ? 9 : 6), items = top.map(([g, v]) => ({ network: q.by === 'exp' ? null : g.main_sender, name: rowName(g), amount: inUnit(v, u) }));
        // Rows too small for the list, and rows that are not listed at all.
        const others = top.reduce((n, [, v]) => n - v, all);
        if (past ? others > all * 1e-6 : small > 0) items.push(past ? { name: 'Everything else', amount: inUnit(others, u) } : { name: plural(rest.count, 'smaller one'), amount: inUnit(small, u) });
        board.list.replaceChildren(items.length ? amounts(items) : nothing(joined(slots, a, b + 1)));
      },
    }, whole, status);
    board.stage.append(quote(status));
    board.boxes.replaceChildren(source(status));
    credit(hasProvider(groups.flatMap(g => [g, g.a, g.b])) || [...q.a, ...q.b].some(x => /^-?\+?as:[1-9]/.test(x)));

    function sentence() {
      if (answer.status === 'cannot_see') return 'This traffic goes through the gateway and never enters the switches. A blind spot, not a quiet day.';
      const name = span(q.t).days ? `${periodName(q.t)}, to ${hourName(f.to)} ${weekday(f.to)}` : spanName(f.from, f.to), when = covering(f, name);
      if (answer.status === 'no_traffic') return `${when}. Many devices only look at some packets, so a short exchange is easy to miss. None seen does not prove they never talk.`;
      if (!seen) return `${name}. ${absence(f, answer.status, 'time')}`;
      const { total: t } = answer, bold = text => h('b', null, text), inner = t.both_ways_bytes || 0, s = answer.sampling, err = error(s, u);
      return words([`${when}. `, bold(longCount(t.packets)), ' packets, ', bold(rate(t.bits_per_second)), ' on average.'],
        !single && [`${capital(A)} to ${B} `, bold(bytes(t.a_to_b.bytes - inner)), ', back ', bold(bytes(t.b_to_a.bytes)), ...(inner ? [', both ends on one side ', bold(bytes(inner))] : []), '.'],
        !s.estimated ? 'Counted, not sampled.' : s.low_confidence ? ['Estimate from ', h('strong', { class: 'few' }, error(s)), ', so treat it as a hint.'] : err && err !== 'sampled' ? `Estimate, ${err}.` : 'Estimate.');
    }
    /** Ways out when part of the answer is gone. */
    function ways() {
      if (!f.hours.not_kept) return null;
      const back = ms(answer.source.goes_back_to), lone = [...q.a, ...q.b].find(x => split(x).kind === 'ip' && about(x).as);
      return h('p', { class: 'acts' }, f.from < back && f.to > back && button(`Ask for the last ${answer.source.kept_for}`, () => change({ t: range(back, f.to) }, HEAD), { 'data-kept': true }),
        lone && button(`Ask for all of ${itemName(`as:${about(lone).as}`)} instead`, () => { const swap = l => l.flatMap(x => x !== lone ? x : isAlso(x) && l.includes(`as:${about(x).as}`) ? [] : `${isOut(x) ? '-' : isAlso(x) ? '+' : ''}as:${about(x).as}`); change({ a: swap(q.a), b: swap(q.b) }, HEAD); }),
        q.raw && button('Use hourly history', () => change({ raw: '' }, HEAD)), q.by === 'cport' && button('Split by service instead', () => change({ by: 'svc' }, HEAD)));
    }
  }

  // ---- what stands behind the number

  const OWN = new Set(['not_kept', 'recording_started', 'no_data', 'reads_low', 'not_over', 'no_traffic', 'cannot_see', 'seen_only', 'may_be_double', 'by_provider']);
  function quote(status) {
    const s = answer.sampling, err = error(s, unit(q)), codes = new Set(answer.notes.map(n => n.code)), note = (head, text) => h('p', null, h('b', null, head), ` ${text}`);
    return h('section', { class: 'box nts' }, h('h2', null, 'Before you quote this'), h('div', null, [
      note('Seen, not total.', UNSEEN),
      codes.has('may_be_double') && note('Up to double.', `${bytes(answer.double_counting.bytes)} here is between networks that the gateway may route. If both hosts are on the switches, it was sampled going up and again coming back.${status?.host_file && !status.host_file.networks ? ' Nobody told Heavy Flow which networks those are, so it suspects every pair.' : ''}`),
      s.estimated && note(`${capital(err)}.`, `From ${plural(s.samples, 'sampled packet')}, 1 in ${whole(s.one_in)}.${err.startsWith('at least') ? ' Hourly data merges packets, so the real error is at least this.' : ''} That covers sampling luck, not missing devices.`),
      codes.has('by_provider') && note('Internet by provider.', 'History keeps the provider of an internet address, not the address. Raw flows have it.'),
      answer.status === 'ok' && q.by !== 'exp' && note('Colour', 'is the network that sent most of a row. The bar under a name is its share.'),
      answer.notes.filter(n => !OWN.has(n.code)).map(n => h('p', null, n.text)),
    ]));
  }
  function source(status) {
    const kept = status?.kept, names = { raw: ['Raw flows', 'single internet addresses if split by IP, and most client ports'], hourly: ['Hourly history', 'internet by provider, no client ports'], zone: ['Network totals', 'networks and protocols only'] }, used = answer.source.name, forced = used === 'raw' && !q.raw;
    const age = name => kept[name].goes_back_to ? (Date.now() - ms(kept[name].goes_back_to)) / DAY : 3650, longest = kept && Math.max(...Object.keys(names).map(age));
    return h('section', { class: 'box' }, h('h2', null, `Answered from ${names[used][0].toLowerCase()}, kept ${answer.source.kept_for}`),
      kept && h('ul', { class: 'reach' }, Object.entries(names).map(([name, [text, what]]) => h('li', { class: name === used ? 'on' : null }, h('span', null, text, name === used && [' ', h('em', null, 'used here')]), h('i', { style: { width: `${100 * Math.sqrt(age(name) / longest)}%` } }), h('small', null, `${kept[name].for}: ${what}`)))),
      h('p', null, answer.source.reason), !forced && button(q.raw ? 'Use hourly history' : 'Use raw flows', () => change({ raw: q.raw ? '' : '1' }, HEAD), { 'data-raw': true }));
  }

  // ---- loading

  /** Smaller questions to offer when this one was refused as too broad. */
  function smaller(problem) {
    if (problem.kind === 'refused' && !/^too_/.test(problem.code)) return [button('Start over', () => ask(read(''), '#in-a'))];
    if (problem.kind !== 'refused' && !['timeout', 'too_much_memory', 'too_many_rows'].includes(problem.code)) return [];
    const long = days(q.t), raw = q.raw || q.by === 'cport' || q.svc.some(x => split(x).kind === 'client');
    return [
      q.raw && button('Use hourly history', () => change({ raw: '' }, HEAD)),
      long > 30 && !raw && button('Ask for the last 30 days', () => change({ t: '30d' }, HEAD)), long > 1 && button('Ask for the last 24 hours', () => change({ t: '1d' }, HEAD), { 'data-shorter': true }),
      q.by !== 'svc' && button('Split by service instead', () => change({ by: 'svc' }, HEAD)), q.by === 'pair' && button('Split by networks instead', () => change({ by: 'net' }, HEAD)),
      button('Name a host', () => $('#in-a', root).focus()),
    ].filter(Boolean);
  }

  function load(again) {
    const limit = q.rows ? 60 : limits().rows, s = span(q.t);
    let wider = null, last = null, surroundings = null, health = period(q.t);
    around.cancel();
    if (s.from && hours(q.t) < 12 && !q.raw && q.by !== 'cport' && !q.svc.some(x => split(x).kind === 'client')) {
      const now = thisHour(), end = Math.min(now, s.from + Math.ceil((s.to - s.from) / HOUR / 2) * HOUR + 12 * HOUR);
      if (s.to <= now) {
        // The status covers what is drawn, so that the recorders below know about the dimmed hours too.
        health = { from: iso(end - DAY), to: iso(end) };
        surroundings = () => around.ask('/api/explore', { ...params(q, 100), ...health }, { fresh: again }).then(got => { wider = got; if (last) draw(...last); }, () => { });
      }
    }
    const draw = (got, status) => {
      last = [got, status];
      // Asked for last, so that it never delays the answer itself.
      surroundings?.();
      surroundings = null;
      const focused = document.activeElement?.closest?.('.deck, .say') && document.activeElement.dataset.only;
      show(got, status, wider);
      if (focused != null) $(`[data-only="${focused}"]`, root)?.focus({ preventScroll: true });
    };
    title('Explore');
    board.load('/api/explore', params(q, limit), health, draw, { asking: 'Asking for the traffic', more: days(q.t) > 60 ? 'A long period over many hosts can take a while. A shorter one or a named host is quicker.' : '', actions: smaller, again });
  }
  function render() {
    drawPanel();
    if (focusNext) { $(focusNext, root)?.focus({ preventScroll: true }); focusNext = null; }
  }

  render();
  load();
  return {
    /** The same view with another question. Focus and scroll stay where they are. */
    update(next) { stopPaste(); recall('explore', next); q = read(next); render(); load(); return true; },
    leave() { stopPaste(); around.cancel(); board.leave(); root.classList.remove('xq'); },
    redraw() { drawPanel(); board.redraw(); },
    refresh: () => load(true),
  };
}
