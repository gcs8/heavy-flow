// Mix: one track per network, and everything together on top.

import { $, h, button, phone, wide, words } from './dom.js';
import { Line } from './api.js';
import { Board, daysOf, mute, muted, scaleChoice, windowChoice } from './board.js';
import { joined, sum, timeline } from './deck.js';
import { bytes, plural, portion } from './format.js';
import { colour, networkName } from './names.js';
import { absence, caveat, collected, compared, credit, facts, firstHour, hasProvider, hasUsual, icon, key, marks, nameOf, slotBig, slotText, thingLink, toExplore } from './parts.js';
import { link, range } from './question.js';
import { recall, remember, settings, toggle } from './state.js';
import { hourName, hourSpan, spanName, weekday, dayName } from './time.js';

const FEW = () => phone() ? 8 : 12;

/** One track of a network. For the internet, up is upload, as seen from here. */
export function networkTrack(n, t, extra = {}) {
  const net = n.name === 'internet', unseen = n.status === 'cannot_see';
  return {
    name: h('a', { class: 'nx', href: link({ a: [n.item], t }), title: 'Open in Explore' }, nameOf(n), icon()),
    note: unseen ? 'goes to the internet past the switches' : n.partly_blind ? 'its internet traffic goes past the switches' : net ? 'up is upload, down is download' : null,
    amount: unseen ? 'unseen' : bytes(n.bytes), up: net ? n.track_received : n.track_sent, down: net ? n.track_sent : n.track_received, at: n.track,
    colour: colour(n.name), muted: settings.without.has(n.name), ...extra,
  };
}

export function everything(answer, t, note) {
  const out = [...settings.without], sides = muted();
  return {
    kind: 'master', name: words(out.length ? `Without ${out.map(networkName).join(', ')}` : 'Everything', toExplore({ ...sides, t }, 'everything')), note,
    amount: bytes(answer.total.bytes), up: answer.total.track, colour: 'var(--Master)',
  };
}

export function mix(root, { query, title, drawn }) {
  recall('mix', query);
  remember('mix');
  const board = new Board(root, range => `Loudest pairs ${range ? 'in this range' : 'this hour'}`, drawn);
  const more = new Line(), focus = selector => $(selector, root)?.focus({ preventScroll: true });
  let current = null, asked = [], loaded = new Set(), hostError = null;
  title('Mix');

  function redo(name, value) {
    remember('mix');
    controls();
    if (name === 'scale') board.redraw(); else load();
    $(`[data-${name}="${CSS.escape(value)}"]`, root)?.focus({ preventScroll: true });
  }
  const controls = () => board.controls.replaceChildren(windowChoice(redo), scaleChoice(settings.scale, v => { settings.scale = v; redo('scale', v); }));

  async function openHosts(name) {
    toggle(settings.open, name);
    remember('mix');
    hostError = null;
    const missing = [...settings.open].filter(x => !loaded.has(x) && current?.networks.some(n => n.name === x && (n.host_count ?? 0) > 0));
    board.redraw();
    focus(`[data-open="${CSS.escape(name)}"]`);
    if (!missing.length) { more.cancel(); return; }
    const target = current;
    try {
      const got = await more.ask('/api/overview', {
        from: target.period.asked.from, to: target.period.asked.to, slot: target.slots.size,
        hosts: 5, hosts_of: missing.map(x => `network:${x}`), without: [...settings.without],
      });
      if (current !== target) return;
      const byName = new Map(got.networks.map(x => [x.name, x]));
      for (const net of target.networks) if (missing.includes(net.name) && byName.has(net.name)) {
        net.hosts = byName.get(net.name).hosts || [];
        loaded.add(net.name);
      }
      for (const note of got.notes || []) if (!target.notes.some(x => x.code === note.code)) target.notes.push(note);
      const active = document.activeElement?.dataset?.open;
      board.redraw();
      if (active) focus(`[data-open="${CSS.escape(active)}"]`);
    } catch (problem) {
      if (!problem.kind) throw problem;
      if (problem.kind === 'cancelled' || current !== target) return;
      hostError = problem;
      board.redraw();
    }
  }

  function show(answer, status) {
    if (answer !== current) {
      current = answer;
      loaded = new Set([...asked, ...answer.networks.filter(n => n.hosts?.length).map(n => n.name)]);
      hostError = null;
    }
    const f = facts(answer), slots = timeline(answer.slots, f.to, f.blank), t = daysOf(), totals = answer.total.track, sides = muted(), week = settings.last === '7d';
    const internet = answer.networks.find(n => n.name === 'internet'), tracks = [everything(answer, t, settings.without.size ? 'unmute to restore' : 'each packet once')];
    const listed = answer.networks.filter(n => n.status !== 'no_traffic' || settings.without.has(n.name)), visible = settings.all ? answer.networks : listed.slice(0, listed.length === FEW() + 1 ? FEW() + 1 : FEW()), hidden = answer.networks.length - visible.length;
    for (const n of visible) {
      const open = settings.open.has(n.name), hosts = n.hosts || [], off = settings.without.has(n.name), number = n.host_count ?? hosts.length;
      tracks.push(networkTrack(n, t, {
        state: n.state?.map((s, i) => s === 'no_data' ? slots[i].state : s),
        buttons: n.status === 'cannot_see' ? null : [
          mute(n.name, off, () => { toggle(settings.without, n.name); redo('mute', n.name); }),
          number > 0 && button(plural(number, n.name === 'internet' ? 'provider' : 'host'), () => openHosts(n.name), { class: 'tog', 'data-open': n.name, 'aria-expanded': String(open) }),
        ],
      }));
      if (open) for (const x of hosts.slice(0, wide() ? 3 : 5)) tracks.push({
        kind: 'sub', name: words(thingLink(x), x.type === 'host' && toExplore({ a: [x.item], t }, x.label)), amount: bytes(x.bytes), colour: colour(n.name),
        up: n.name === 'internet' ? x.track_received : x.track_sent, down: n.name === 'internet' ? x.track_sent : x.track_received, at: x.track,
      });
    }
    headline(answer, status, f, slots);
    board.deck(`mix ${settings.last}`, {
      slots, tracks, own: settings.scale === 'own', show: bytes, marks: marks(slots, f, status),
      hint: 'Drag the playhead or use the arrow keys. Drag across the tracks to pick a time range.',
      go: (a, b, many) => ({ href: link({ ...sides, t: range(slots[a].a, slots[b].b) }), text: many ? `Explore ${spanName(slots[a].a, slots[b].b)}` : 'Explore this hour' }),
      read: (a, b) => {
        const s = joined(slots, a, b + 1), out = internet && sum(internet.track, a, b), total = sum(totals, a, b);
        return {
          time: a === b ? `${dayName(s.a).slice(0, 3)} ${hourSpan(s.a)}` : spanName(s.a, s.b), big: slotBig(s, total, bytes),
          text: total == null ? slotText(s) : words(!settings.without.size && out != null && `Inside ${bytes(total - out)}, internet ${bytes(out)}.`, slotText(s)).join(''),
        };
      },
      moved: (a, b) => board.listPairs(joined(slots, a, b + 1), sides),
    }, totals, status);
    if (hidden > 0 || settings.all) board.stage.append(button(settings.all ? 'Show fewer networks' : `Show ${plural(hidden, 'more network')}`, () => { settings.all = !settings.all; remember('mix'); board.redraw(); focus('[data-more]'); }, { 'data-more': true, class: 'btn more' }));
    board.boxes.replaceChildren(key(), caveat(answer, status));
    credit(hasProvider(answer.networks.filter(n => settings.open.has(n.name)).flatMap(n => n.hosts || [])));

    function headline() {
      const total = answer.total.bytes, top = answer.networks.find(n => n.bytes > 0 && !settings.without.has(n.name)), gone = answer.notes.find(n => n.code === 'hosts_not_kept');
      const warn = [...board.warnings(answer, status), gone && h('p', { class: 'low' }, h('span', null, gone.text)), hostError && h('p', { class: 'low' }, h('span', null, `Could not load hosts: ${hostError.message}`))];
      if (answer.status === 'no_traffic') return board.say(settings.without.size ? 'Muted into silence' : 'Not a peep', h('p', null, settings.without.size ? 'Everything that was seen touches a muted network. Unmute one to hear it again.' : `Flows were recorded, but none is counted in ${collected(f)}.`), warn);
      if (answer.status !== 'ok' || !top) return board.say(firstHour(f) ? 'Recording' : f.started == null ? 'No data yet' : 'No data', h('p', null, absence(f, answer.status, 'network')), warn);
      const own = top.track, loud = own.reduce((m, v, i) => v > (own[m] ?? -1) ? i : m, 0), usual = answer.usual, change = usual?.change_percent;
      board.say(`${nameOf(top)} is the loudest${f.covered >= 6 ? `, and it peaked ${week ? `on ${weekday(slots[loud].a)}` : `at ${hourName(slots[loud].a)}`}` : f.covered < f.hours.asked ? ' so far' : ''}`,
        h('p', null, words(
          [h('b', null, bytes(total)), ` moved in ${collected(f)}.`],
          !settings.without.size && `${portion(top.bytes / total * 100)[0].toUpperCase()}${portion(top.bytes / total * 100).slice(1)} of it touched ${nameOf(top)}.`,
          hasUsual(usual) ? `${Math.abs(change) < 5 ? 'That is about usual' : `That is ${Math.abs(Math.round(change))}% ${change > 0 ? 'more' : 'less'} than usual`}${compared(usual)}.` : 'It is too early to say what is usual here.')),
        warn);
    }
  }

  const load = again => {
    more.cancel();
    asked = [...settings.open];
    const hosts_of = asked.length ? asked.map(n => `network:${n}`) : 'none';
    return board.load('/api/overview', { last: settings.last, hosts: 5, hosts_of, without: [...settings.without] }, { last: settings.last }, show, { again });
  };
  controls();
  load();
  return { leave: () => { more.cancel(); board.leave(); }, redraw: () => board.redraw(), refresh: () => load(true) };
}
