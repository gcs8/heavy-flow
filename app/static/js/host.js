// Host: everything one host talks to, one track for each peer and service.

import { $, h, button, words } from './dom.js';
import { Line } from './api.js';
import { Board, daysOf, lastName, scaleChoice, windowChoice } from './board.js';
import { add, joined, sum, timeline } from './deck.js';
import { bytes, error, plural, portion } from './format.js';
import { colour, learn, thingName } from './names.js';
import { absence, amounts, caveat, collected, compared, credit, facts, hasProvider, hasUsual, hostPage, key, limits, marks, nothing, slotBig, slotText, thingLink, toExplore, trouble, waiting } from './parts.js';
import { picker } from './pick.js';
import { link, range } from './question.js';
import { address, recall, remember, settings } from './state.js';
import { dayName, hourSpan, spanName } from './time.js';

export function host(root, { args, query, title, drawn }) {
  recall('solo', query);
  return args[0] ? one(root, args[0], title, drawn) : loudest(root, title);
}

/** Without a name, goes to the busiest host. The address then names it, so that it can be shared. */
function loudest(root, title) {
  const line = new Line();
  let gone = false;
  title('Host');
  const go = async () => {
    const wait = waiting('Looking for the loudest host', () => line.cancel()), box = h('div', null, wait.el);
    root.replaceChildren(h('h1', { tabindex: -1 }, 'Listening…'), box);
    try {
      const answer = await line.ask('/api/talkers', { of: '-network:internet', last: settings.last, limit: 1 }), top = answer.talkers.find(t => t.type === 'host');
      if (gone) return;
      if (top) return location.replace(hostPage(top));
      root.replaceChildren(h('h1', { tabindex: -1 }, 'No host to show yet'), h('p', null, `No host was seen in the last ${lastName()}.`), h('div', { class: 'solo' }, field()));
    } catch (problem) {
      if (gone) return;
      if (!problem.kind) throw problem;
      root.replaceChildren(h('h1', { tabindex: -1 }, 'Which host?'), h('div', { class: 'solo' }, field()), trouble(problem, go));
    } finally { wait.stop(); }
  };
  go();
  return { leave: () => { gone = true; line.cancel(); } };
}

const field = () => {
  const { input, pop } = picker({
    id: 'hp', box: 'side', label: 'Host', placeholder: 'name or address', only: s => ['host', 'address'].includes(s.type) && !s.raw_only && !s.item.startsWith('-'),
    take: s => { location.hash = hostPage({ name: s.name, address: s.address || s.item.replace(/^ip:/, '') }); },
  });
  return h('div', { class: 'fld one' }, h('label', { for: 'hp' }, 'Host'), input, pop);
};

function one(root, name, title, drawn) {
  const board = new Board(root, range => `Talking to, ${range ? 'in this range' : 'this hour'}`, drawn);
  title(name);
  remember('solo', name);

  function redo(what, value) {
    remember('solo', name);
    controls();
    if (what === 'scale') board.redraw(); else load();
    $(`[data-${what}="${value}"]`, root)?.focus({ preventScroll: true });
  }
  const controls = () => board.controls.replaceChildren(field(), windowChoice(redo), scaleChoice(settings.scale, v => { settings.scale = v; redo('scale', v); }));

  function show(answer, status) {
    if (settings.host !== name) { settings.host = name; remember('solo', name); }
    const f = facts(answer), slots = timeline(answer.slots, f.to, f.blank), t = daysOf(), { total, groups, rest } = answer, me = answer.host.name || answer.host.addresses[0], item = answer.question.a[0];
    const totals = add(total.a_to_b.track, total.b_to_a.track), unseen = answer.status === 'cannot_see', sums = groups.map(g => add(g.a_to_b.track, g.b_to_a.track));
    learn({ item, label: me });
    (answer.question?.providers || []).forEach(learn);
    groups.forEach(g => { learn(g.peer); learn(g.service); });
    const tracks = [{ kind: 'master', name: words(me, toExplore({ a: [item], t }, me)), note: 'sent plus received', amount: unseen ? 'unseen' : bytes(total.bytes), up: totals, colour: 'var(--Master)' },
      ...groups.map((g, i) => ({
        name: words(thingLink(g.peer), toExplore({ a: [item], b: [g.peer.item], svc: [g.service.item], t }, `${me} and ${thingName(g.peer)}`)), note: [g.service.label, error(g.sampling)].filter(Boolean).join(', '),
        amount: bytes(g.bytes), up: g.a_to_b.track, down: g.b_to_a.track, at: sums[i], colour: colour(g.peer.network),
      }))];
    if (rest) tracks.push({ name: h('a', { class: 'nx', href: link({ a: [item], t, by: 'pair' }) }, plural(rest.count, 'smaller one')), note: 'both directions', amount: bytes(rest.bytes), up: rest.track, colour: 'var(--Unmapped)' });
    headline();
    board.deck(`host ${name} ${settings.last}`, {
      slots, tracks, own: settings.scale === 'own', look: 'solo', show: bytes, marks: marks(slots, f, status), hint: 'One track for each host and service it talks to. Up is sent, down is received.',
      go: (a, b, many) => ({ href: link({ a: [item], t: range(slots[a].a, slots[b].b) }), text: many ? `Explore ${spanName(slots[a].a, slots[b].b)}` : 'Explore this hour' }),
      read: (a, b) => {
        const s = joined(slots, a, b + 1), value = sum(totals, a, b);
        return {
          time: a === b ? `${dayName(s.a).slice(0, 3)} ${hourSpan(s.a)}` : spanName(s.a, s.b), big: slotBig(s, value, bytes),
          text: value == null ? slotText(s) : `Sent ${bytes(sum(total.a_to_b.track, a, b))}, received ${bytes(sum(total.b_to_a.track, a, b))}. ${slotText(s)}`,
        };
      },
      moved: (a, b) => {
        const slot = joined(slots, a, b + 1), now = groups.map((g, k) => [g, sum(sums[k], a, b)]).filter(([, v]) => v > 0).sort((x, y) => y[1] - x[1]), here = range(slot.a, slot.b), small = rest && sum(rest.track, a, b);
        const items = now.map(([g, v]) => ({ network: g.peer.network, name: thingLink(g.peer), small: g.service.label, amount: bytes(v), more: toExplore({ a: [item], b: [g.peer.item], svc: [g.service.item], t: here }, `${me} and ${thingName(g.peer)}`) }));
        if (small > 0) items.push({ name: plural(rest.count, 'smaller one'), amount: bytes(small) });
        board.list.replaceChildren(items.length ? amounts(items) : nothing(slot));
      },
    }, totals, status);
    board.boxes.replaceChildren(key(), caveat(answer, status));
    credit(hasProvider(groups.map(g => g.peer)));

    function headline() {
      const { usual } = answer, change = usual?.change_percent, first = groups[0], warn = board.warnings(answer, status);
      const about = [answer.host.kind, answer.host.name ? answer.host.addresses.slice(0, 3).join(', ') : 'No name on file'].filter(Boolean).join(', ');
      const text = answer.status === 'ok' ? [h('b', null, bytes(total.bytes)), ` in ${collected(f)}${first.share_percent == null ? ', mostly' : `, ${portion(first.share_percent)} of it`} ${first.a_to_b.bytes > first.b_to_a.bytes ? 'to' : 'from'} `, thingLink(first.peer), ` over ${first.service.label}.`]
        : unseen ? 'It only talks through the gateway, so the switches never hear it.' : answer.status === 'no_traffic' ? 'None seen. Many devices only look at some packets, so a short exchange is easy to miss.' : absence(f, answer.status, 'host');
      board.say(unseen ? `${me} is out of earshot` : answer.status === 'no_traffic' ? `${me} is keeping quiet` : answer.status !== 'ok' ? `No data for ${me}`
        : hasUsual(usual) ? (change > 90 ? `${me} is ${(1 + change / 100).toFixed(1)} times louder than usual` : change > 8 ? `${me} is ${Math.round(change)}% louder than usual` : change < -8 ? `${me} is ${Math.round(-change)}% quieter than usual` : `${me} sounds like it always does`)
          : usual?.hours_compared >= 6 ? `${me} was not seen at these times before` : `${me} moved ${bytes(total.bytes)}`,
      h('p', null, words(`${about}.`, h('span', null, text), (hasUsual(usual) || usual?.hours_compared >= 6) && usual.hours_compared < usual.hours && `That is${compared(usual).replace(',', '')}.`)), warn);
    }
  }

  const actions = problem => problem.code === 'unknown_host' ? [button('Show the loudest host', () => { location.hash = address('solo'); })] : [];
  const load = again => board.load(`/api/hosts/${encodeURIComponent(name)}`, { last: settings.last, limit: limits().rows }, { last: settings.last }, show, { actions, again });
  controls();
  load();
  return { leave: () => board.leave(), redraw: () => board.redraw(), refresh: () => load(true) };
}
