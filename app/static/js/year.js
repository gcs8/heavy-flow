// Year: the same tracks per day. On a phone, per week.

import { $, h, choices, phone, words } from './dom.js';
import { Board, mute, muted, scaleChoice } from './board.js';
import { joined, sum, timeline, weeks } from './deck.js';
import { bytes, plural } from './format.js';
import { absence, caveat, collected, facts, firstHour, key, marks, slotBig, slotText } from './parts.js';
import { everything, networkTrack } from './mix.js';
import { link, range } from './question.js';
import { recall, remember, settings, toggle } from './state.js';
import { DAY, HOUR, dayName, iso, longDate, spanName, weekday, thisHour } from './time.js';

export function year(root, { query, title, drawn }) {
  recall('year', query);
  remember('year');
  const board = new Board(root, range => `Loudest pairs ${range ? 'in this range' : phone() ? 'that week' : 'that day'}`, drawn);
  let began = null;
  title('Year');

  function redo(name, value) {
    remember('year');
    if (name === 'scale') { controls(); board.redraw(); } else load();
    $(`[data-${name}="${CSS.escape(value)}"]`, root)?.focus({ preventScroll: true });
  }
  // A young recording fills a sliver of the year. From three days on, there is something to zoom in on.
  const reach = () => began != null && Date.now() - began < 300 * DAY && (settings.since || Date.now() - began > 3 * DAY) && choices('Reach', settings.since ? 'start' : 'year', [['year', 'Whole year'], ['start', 'Since the start']], v => { settings.since = v === 'start'; redo('reach', v); }, 'reach');
  const controls = () => board.controls.replaceChildren(...[reach(), scaleChoice(settings.scale, v => { settings.scale = v; redo('scale', v); })].filter(Boolean));

  function show(answer, status) {
    const f = facts(answer), daily = timeline(answer.slots, f.to, f.blank), folded = phone() && daily.length > 62 ? weeks(daily) : null, slots = folded?.slots || daily, fold = v => folded ? folded.fold(v) : v;
    began = f.started;
    controls();
    const t = settings.since ? range(f.from, f.to) : '365d', totals = fold(answer.total.track), sides = muted(), per = folded ? 'week' : 'day', best = totals.reduce((m, v, i) => v > (totals[m] ?? -1) ? i : m, 0);
    const tracks = [{ ...everything(answer, t, `per ${per}`), up: totals }];
    for (const n of answer.networks) {
      if (n.status === 'no_traffic' && !settings.without.has(n.name)) continue;
      const state = n.status === 'cannot_see' ? slots.map(() => 'cannot_see') : null, track = networkTrack(n, t, { state, buttons: n.status === 'cannot_see' ? null : [mute(n.name, settings.without.has(n.name), () => { toggle(settings.without, n.name); redo('mute', n.name); })] });
      tracks.push({ ...track, up: fold(track.up), down: fold(track.down), at: fold(track.at) });
    }
    headline();
    board.deck(`year ${settings.since} ${per}`, {
      slots, tracks, own: settings.scale === 'own', look: 'yr', show: bytes, marks: marks(slots, f, status), hint: `One bar per ${per}. Drag across the tracks to pick a range.`,
      go: (a, b, many) => ({ href: link({ ...sides, t: range(slots[a].a, slots[b].b) }), text: many ? `Explore ${spanName(slots[a].a, slots[b].b)}` : `Explore this ${per}` }),
      read: (a, b) => {
        const s = joined(slots, a, b + 1), long = Math.round((s.b - s.a) / 3600e3);
        return { time: a === b ? (folded ? 'Week of ' : '') + dayName(s.a, true) : spanName(s.a, s.b), big: slotBig(s, sum(totals, a, b), bytes), text: `${slotText(s)}${s.hours && s.hours < long ? ` ${s.hours} of its ${long} hours have data.` : long < 23 && s.hours ? ` Only ${plural(long, 'hour')} of this day count here.` : ''}` };
      },
      moved: (a, b) => board.listPairs(joined(slots, a, b + 1), sides),
    }, totals, status);
    const kept = status?.kept;
    board.boxes.replaceChildren(key(), h('section', { class: 'box' }, h('h2', null, 'How far back?'), h('p', null, kept ? `Network totals are kept for ${kept.zone.for}. Host pairs are kept for ${kept.hourly.for}, then the list above goes quiet. Raw flows are kept for ${kept.raw.for}.` : `Network totals are kept for ${answer.source.kept_for}.`)), caveat(answer, status));

    function headline() {
      const warn = board.warnings(answer, status), total = h('b', null, bytes(answer.total.bytes));
      if (answer.status === 'no_traffic') return board.say(settings.without.size ? 'Muted into silence' : 'Not a peep', h('p', null, settings.without.size ? 'Everything that was seen touches a muted network. Unmute one to hear it again.' : `Flows were recorded, but none is counted in ${collected(f)}.`), warn);
      if (answer.status !== 'ok') return board.say(firstHour(f) ? 'Recording' : f.started == null ? 'No data yet' : 'No data', h('p', null, words(absence(f, answer.status, 'year'), f.started == null && 'Come back in a day, or in a year.')), warn);
      if (f.covered < 14 * 24) return board.say(`The tape started on ${longDate(f.started ?? f.from)}`, h('p', null, words([total, ` in ${collected(f)}.`], settings.since ? 'Give it time.' : 'The rest of the year is still blank. It fills up by itself.')), warn);
      board.say(`The loudest ${folded ? 'week started' : 'day was'} ${weekday(slots[best].a)}, ${longDate(slots[best].a).replace(/, \d+$/, '')}`,
        h('p', null, words([total, ` in ${collected(f)}.`], `That one ${per} moved ${bytes(totals[best])}.`)), warn);
    }
  }

  function load(again) {
    // The API ends a period at its own last full hour, so a clock that is off does not matter here.
    const period = settings.since && began != null ? { from: iso(began - began % HOUR), to: iso(thisHour() + 6 * HOUR) } : { last: '365d' };
    controls();
    board.load('/api/year', { ...period, without: [...settings.without] }, period, (answer, status) => {
      // Opened by a link that asks for "since the start": the first answer says when that was.
      if (settings.since && began == null && answer.period.recording_started) { began = Date.parse(answer.period.recording_started); return load(again); }
      show(answer, status);
    }, { again, asking: 'Reading a year of traffic', more: 'A whole year can take a while.' });
  }
  load();
  return { leave: () => board.leave(), redraw: () => board.redraw(), refresh: () => load(true) };
}
