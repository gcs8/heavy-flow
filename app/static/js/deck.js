// The deck: a ruler, tracks on one shared clock, and a playhead. Every view draws its traffic with it.

import { $, $$, h, svg, phone } from './dom.js';
import { parts, hourName, monthDay, dayName, DAY, HOUR } from './time.js';

const COVERED = new Set(['full', 'partial']);
const percent = (i, n) => `${(i / n * 100).toFixed(3)}%`;
const peak = values => values.reduce((m, v) => v > m ? v : m, 0);

/** The slots of an answer as moments: {a, b, state, hours}. Slots that end before `blank`, the first record, are "early". */
export function timeline(slots, end, blank) {
  return slots.start.map((s, i) => {
    const a = Date.parse(s), b = i + 1 < slots.start.length ? Date.parse(slots.start[i + 1]) : end, state = slots.state[i];
    return { a, b, hours: slots.hours_with_data[i], size: slots.size, state: state === 'no_data' && b <= blank ? 'early' : state };
  });
}

/** The slots from up to, not including, `to` as one slot. */
export function joined(slots, from, to) {
  const all = slots.slice(from, to), first = all[0].state;
  // What is unknown in part is unknown as a whole.
  const state = all.every(s => s.state === first) ? first : all.some(s => s.state === 'unknown') ? 'unknown' : all.some(s => COVERED.has(s.state)) ? 'partial' : all.some(s => s.state === 'no_data') ? 'no_data' : 'early';
  return { a: all[0].a, b: all.at(-1).b, state, hours: all.reduce((sum, s) => sum + s.hours, 0) };
}

/** Weeks instead of days, for narrow screens. Returns the slots and a function that folds a track the same way. */
export function weeks(slots) {
  const groups = [];
  for (let end = slots.length; end > 0; end -= 7) groups.unshift([Math.max(0, end - 7), end]);
  return {
    slots: groups.map(([from, to]) => ({ ...joined(slots, from, to), size: 'week' })),
    fold: (values, isRate) => values && groups.map(([from, to]) => {
      let sum = null, weight = 0;
      for (let i = from; i < to; i++) if (values[i] != null) { sum = (sum || 0) + values[i] * (isRate ? slots[i].hours : 1); weight += slots[i].hours; }
      return sum != null && isRate ? sum / Math.max(1, weight) : sum;
    }),
  };
}

export const isHourly = slots => slots.length > 0 && (slots[0].size ? slots[0].size === 'hour' : slots[0].b - slots[0].a === HOUR);

function ticks(slots) {
  const n = slots.length, narrow = phone(), hourly = isHourly(slots), out = [];
  slots.forEach((s, i) => {
    const p = parts(s.a);
    if (hourly) {
      if (n <= 48 ? p.hour % (n <= 8 ? 1 : narrow ? 6 : 3) === 0 : p.hour === 0) out.push([i, n <= 48 ? hourName(s.a) : narrow ? p.weekday : dayName(s.a)]);
    } else if (n <= 62 && (s.size ? s.size === 'day' : s.b - s.a <= DAY + HOUR)) { if (n <= 8 || i % (narrow ? 7 : 4) === 1) out.push([i, monthDay(s.a)]); }
    else if (i && p.month !== parts(slots[i - 1].a).month && (!narrow || p.month % 3 === 0)) out.push([i, p.monthName]);
  });
  const room = narrow || (n > 48 && n <= 168) ? .11 : .04;
  return out.filter(([i]) => (n - i) / n > room);
}

function bars(values, most, direction) {
  let d = '';
  values.forEach((v, i) => { if (v > 0) d += `M${i + .07} 0h.86v${(direction * Math.max(.012, v / most * .94)).toFixed(4)}h-.86z`; });
  return d;
}

const TAGS = {
  no_data: ['no data', 'no data'], early: ['not recording yet', 'not recording yet'], not_kept: ['not kept this far back', 'gone'], cannot_see: ['the switches cannot see this', 'not visible'], unknown: ['not listed for these hours', 'not listed'],
};

function runs(slots, state) {
  const out = [];
  slots.forEach((s, i) => { const v = state(i); if (out.length && out.at(-1)[0] === v) out.at(-1)[2] = i + 1; else out.push([v, i, i + 1]); });
  return out;
}

function overlays(track, slots, frame, first) {
  const n = slots.length, out = [], state = i => track.state ? track.state[i] : slots[i].state;
  const tag = (text, middle) => h('span', { class: 'tag', style: { left: percent(middle, n), top: '50%', transform: 'translate(-50%,-50%)' } }, text);
  for (const [s, from, to] of runs(slots, state)) {
    if (s === 'full') continue;
    const wideEnough = (to - from) / n > (phone() || s === 'unknown' || s === 'early' ? .2 : .07);
    out.push(h('span', { class: s === 'partial' ? 'part' : 'gap', style: { left: percent(from, n), width: percent(to - from, n) } }));
    if (s in TAGS && wideEnough) out.push(tag(s === 'early' && first ? `${phone() ? '' : 'recording, '}first total soon after ${first}` : TAGS[s][phone() ? 1 : 0], (from + to) / 2));
    if (s === 'partial' && to === n && track.kind === 'master' && (to - from) / n > .08) out.push(h('span', { class: 'tag', style: { right: '0', top: '0' } }, 'reads low'));
  }
  if (track.kind !== 'master' && n <= 24) {
    const empty = i => COVERED.has(state(i)) && !track.up[i] && !track.down?.[i] && !(frame && (i < frame[0] || i >= frame[1])) ? 'zero' : '';
    for (const [s, from, to] of runs(slots, empty)) if (s && (to - from > 2 || n < 6)) out.push(tag('0', (from + to) / 2));
  }
  return out;
}

/** Adds up a track from slot a to b. null if nothing is known there. */
export const sum = (track, a, b) => track.slice(a, b + 1).reduce((s, v) => v == null ? s : (s || 0) + v, null);

/**
 * slots: from timeline(). tracks: {name, note, buttons, amount, up, down, colour, kind: "master"|"sub"|"", muted, share, state}.
 * own: each track has its own scale. first: when the first total can be there, while the first hour runs. frame: [first, last) slot of the period, when more is drawn around it.
 * What is picked is [a, b], first and last slot; for the playhead alone both are the same. sum(track, a, b): its amount there.
 * read(a, b): {time, big, text} for the display. go(a, b, isRange): {href, text} for its button. moved(a, b, at, from): the
 * playhead stopped at `at`, and a range began at `from`, or null.
 */
export function deck(o) {
  const n = o.slots.length, together = Math.max(1, ...o.tracks.filter(t => t.kind !== 'master').map(t => Math.max(peak(t.up), peak(t.down || []))));
  const lines = ticks(o.slots), grid = n <= 24 ? o.slots.map((_, i) => i) : lines.map(([i]) => i);
  const input = h('input', { type: 'range', min: 0, max: n - 1, 'aria-label': 'Playhead', id: 'play' });
  const region = h('div', { class: 'rgn', hidden: true }), recorders = h('div', { class: 'recs' });

  const row = (t, k) => {
    const most = t.kind === 'master' || o.own ? Math.max(1e-9, peak(t.up), peak(t.down || [])) : together, both = !!t.down;
    return h('div', { class: `tr ${t.kind || ''} ${t.muted ? 'muted' : ''}`, style: { '--c': t.colour, ...(both ? {} : { '--base': 'calc(100% - 1px)' }) } },
      h('div', { class: 'hd' }, h('span', { class: 'chip' }),
        h('div', null, h('div', { class: 'nm' }, t.name), t.note && h('small', null, t.note), t.buttons?.length ? h('div', { class: 'bt' }, t.buttons) : null),
        h('div', { class: 'amt' }, t.amount, h('small', { 'data-at': k })), t.share == null ? null : h('span', { class: 'shr' }, h('i', { style: { width: `${t.share}%` } }))),
      h('div', { class: 'ln', 'data-lane': true },
        svg('svg', { viewBox: `0 -1 ${n} ${both ? 2 : 1}`, preserveAspectRatio: 'none', 'aria-hidden': 'true' },
          svg('path', { class: 'gl', d: grid.map(i => `M${i} -1v2`).join('') }), svg('path', { d: bars(t.up, most, -1) }), both && svg('path', { class: 'dn', d: bars(t.down, most, 1) })),
        overlays(t, o.slots, o.frame, o.first)));
  };
  const outside = (from, to) => h('div', { class: 'outr', style: { '--l': from / n, '--w': (to - from) / n } });
  const el = h('div', { class: `deck ${o.look || ''}`, style: o.height ? { '--rh': `${o.height}rem` } : {} },
    h('div', { class: 'tr ruler' }, h('div', { class: 'hd' }, o.hint), h('div', { class: 'ln' },
      lines.map(([i, text]) => h('span', { class: 't', style: { left: percent(i, n) } }, text)),
      (o.marks || []).map(([i, text]) => h('span', { class: `mk ${i / n > .5 ? 'l' : ''}`, style: { left: percent(i, n) } }, text)), input)),
    o.tracks.map(row), recorders, o.frame && [outside(0, o.frame[0]), outside(o.frame[1], n)], region, h('div', { class: 'head' }));

  // ---- playhead and range
  const lcd = h('div', { class: 'lcd', id: 'lcd', 'aria-live': 'polite' });
  let at = 0, picked = false, anchor = null, extend = false, dragging = null;
  const add = o.sum || sum;
  /** Puts the playhead on slot i. from: the other end of a range. */
  const move = (i, from = null) => {
    at = Math.max(0, Math.min(n - 1, i));
    picked = from != null && from !== at;
    anchor = picked ? from : null;
    const a = picked ? Math.min(from, at) : at, b = picked ? Math.max(from, at) : at, go = o.go?.(a, b, picked);
    region.hidden = !picked;
    region.style.setProperty('--l', a / n);
    region.style.setProperty('--w', (b - a + 1) / n);
    el.style.setProperty('--p', (at + .5) / n);
    input.value = at;
    const x = o.read(a, b), slot = joined(o.slots, a, b + 1);
    input.setAttribute('aria-valuetext', x.time);
    lcd.replaceChildren(...[h('div', { class: 'tc' }, x.time), h('div', { class: 'big' }, x.big), h('p', null, x.text), go && h('a', { class: 'go', href: go.href }, go.text)].filter(Boolean));
    for (const cell of $$('[data-at]', el)) {
      const t = o.tracks[+cell.dataset.at], up = add(t.up, a, b), down = t.down ? add(t.down, a, b) : null, state = t.state ? joined(o.slots.map((s, k) => ({ ...s, state: t.state[k] })), a, b + 1).state : slot.state;
      cell.textContent = COVERED.has(state) ? o.show(t.at ? add(t.at, a, b) : up == null && down == null ? null : (up || 0) + (down || 0)) : { not_kept: 'not kept', cannot_see: '', unknown: '?' }[state] ?? 'no data';
    }
    o.moved?.(a, b, at, picked ? from : null);
  };
  input.addEventListener('keydown', e => {
    extend = e.shiftKey;
    // At either end a key moves nothing, so it has to drop the range here.
    if (picked && !extend && /^(Escape|Arrow|Home|End|Page)/.test(e.key)) move(at);
    if (extend && anchor == null) anchor = at;
  });
  input.addEventListener('input', () => { move(+input.value, extend ? anchor : null); });
  input.addEventListener('pointerdown', () => { extend = false; });
  const follow = e => {
    const box = (e.target.closest?.('[data-lane]') || $('[data-lane]', el)).getBoundingClientRect(), v = Math.max(0, Math.min(n - 1, Math.floor((e.clientX - box.left) / box.width * n)));
    dragging ??= v;
    move(v, dragging);
  };
  el.addEventListener('pointerdown', e => { if (e.button === 0 && e.target.closest('[data-lane]')) { dragging = null; el.setPointerCapture?.(e.pointerId); follow(e); input.focus({ preventScroll: true }); e.preventDefault(); } });
  el.addEventListener('pointermove', e => dragging != null && follow(e));
  for (const end of ['pointerup', 'pointercancel']) el.addEventListener(end, () => { dragging = null; });

  /**
   * Shows which exporter sent flows when. `exporters` is from /api/status for the same period.
   * Those that are off on purpose share one line, which opens and closes them. toggled(open): it did.
   */
  const setRecorders = (exporters, open, toggled) => {
    const folded = exporters.filter(x => x.folded).map(recorder), more = h('div', { class: 'recs', id: 'off', hidden: !open }, folded);
    const line = h('button', { type: 'button', class: 'fold', 'aria-expanded': String(open), 'aria-controls': 'off', onclick: () => {
      more.hidden = !more.hidden;
      line.setAttribute('aria-expanded', String(!more.hidden));
      toggled(!more.hidden);
    } }, `${folded.length} with export off`);
    recorders.replaceChildren(...exporters.filter(x => !x.folded).map(recorder), ...(folded.length ? [h('div', { class: 'tr rec' }, h('div', { class: 'hd' }, h('span', { class: 'chip' }), line), h('div', { class: 'ln', 'data-lane': true })), more] : []));
  };
  const recorder = x => h('div', { class: 'tr rec' },
    h('div', { class: 'hd' }, h('span', { class: 'chip' }), h('div', { class: 'nm' }, x.label), h('div', { class: 'amt' }, x.text)),
    h('div', { class: 'ln', 'data-lane': true }, runs(o.slots, i => x.during(o.slots[i])).map(([s, from, to]) => [
      h('span', { class: { on: 'on', off: 'gap', early: 'gap', unknown: 'unk' }[s], style: { left: percent(from, n), width: percent(to - from, n) } }),
      s !== 'on' && (to - from) / n > (phone() ? .3 : { off: .045, early: .2 }[s] || .07) && h('span', { class: 'tag', style: { left: percent((from + to) / 2, n), top: '50%', transform: 'translate(-50%,-50%)' } }, s === 'early' ? x.note || 'not recording yet' : s),
    ])));

  return { el, lcd, move, setRecorders, get at() { return at; } };
}

/** The slot with the most traffic, or the last one with data. */
export function busiest(slots, values, frame) {
  let best = -1;
  values.forEach((v, i) => { if (v > (values[best] || 0) && (!frame || (i >= frame[0] && i < frame[1]))) best = i; });
  if (best >= 0) return best;
  if (frame) return frame[1] - 1;
  const last = slots.findLastIndex(s => COVERED.has(s.state));
  return last >= 0 ? last : slots.length - 1;
}
export const add = (a, b) => a.map((v, i) => v == null && b[i] == null ? null : (v || 0) + (b[i] || 0));
