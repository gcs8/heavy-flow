// The frame of Mix, Host and Year: headline, warnings, deck, display and lists, and the loading of their data.

import { h, button, choices, debounce } from './dom.js';
import { Line } from './api.js';
import { deck, busiest } from './deck.js';
import { amounts, credit, edgeThings, edges, hasProvider, limits, nothing, recorders, trouble, waiting, warnings } from './parts.js';
import { DAY, firstTotal, iso, ms } from './time.js';
import { range } from './question.js';
import { settings, unfold } from './state.js';

export const daysOf = () => settings.last === '24h' ? '1d' : settings.last;
export const lastName = () => settings.last === '24h' ? '24 hours' : '7 days';
export const windowChoice = redo => choices('Window', settings.last, [['24h', '24 hours'], ['7d', '7 days']], v => { settings.last = v; redo('window', v); }, 'window');
export const scaleChoice = (current, pick) => choices('Scale', current, [['own', 'Own scale'], ['same', 'Same scale']], pick, 'scale');

const PAIRS_DAYS = 31;      // EDGES_DAYS in app/overview.py

export class Board {
  main = new Line(); health = new Line(); pairs = new Line();
  title = h('h1', { tabindex: -1 }, 'Listening…');
  text = h('div', { class: 'told' });
  controls = h('div', { class: 'ctl' });
  stage = h('div', { class: 'stage' });
  display = h('div', { class: 'lcdwrap' });
  listTitle = h('h2');
  list = h('div', { id: 'at' });
  boxes = h('div', { class: 'boxes' });
  #run = 0; #timer = 0; #wait = null; #places = new Map(); #drawn = null; #calm = false; #onDraw = null;

  /** listTitle(isRange): what the list beside the deck is about. */
  constructor(root, listTitle, onDraw = null) {
    this.root = root;
    this.titled = listTitle;
    this.#onDraw = onDraw;
    this.beside = h('div', { class: 'ins' }, this.display, h('section', null, this.listTitle, this.list), this.boxes);
    root.replaceChildren(h('div', { class: 'say' }, h('div', null, this.title, this.text), this.controls), h('div', { class: 'desk' }, this.stage, this.beside));
  }

  say(title, ...text) { this.title.textContent = title; this.text.replaceChildren(...text.flat().filter(Boolean)); }

  #still(title) { this.say(title); this.beside.hidden = true; credit(false); this.#dropPairs(); }
  #dropPairs() { this.pairs.cancel(); this.settle.stop(); this.list.removeAttribute('aria-busy'); }

  /**
   * Asks for the data of the view and calls show(answer, status). `status` is null when it could not be read.
   * again: the same question after a new hour. It skips kept answers, and shows the old one until the new one is here.
   */
  async load(path, params, period, show, { asking = 'Asking for the traffic', more = '', actions = () => [], again = false } = {}) {
    const run = ++this.#run, retry = () => this.load(path, params, period, show, { asking, more, actions });
    this.stop();
    if (!again) this.#drawn = null;
    const wait = this.#wait = waiting(asking, () => this.main.cancel(), more);
    // A quick answer replaces the old one directly, without a flash.
    if (!again) this.#timer = setTimeout(() => { this.#still('Listening…'); this.stage.replaceChildren(wait.el); }, this.stage.childElementCount ? 250 : 0);
    this.root.setAttribute('aria-busy', 'true');
    let status, answer = null;
    const draw = () => { this.beside.hidden = false; show(answer, status || null); if (run === this.#run) this.#drawn = draw; };
    /** The list beside a deck that changed by itself is no sign of a reader either. */
    const first = () => { this.#calm = again; draw(); this.#calm = false; };
    const health = this.health.ask('/api/status', period, { fresh: again }).then(s => { status = s; }, () => { status = null; }).then(() => { if (run === this.#run && answer) first(); });
    try {
      const got = await this.main.ask(path, params, { fresh: again, onRetry: message => {
        wait.el.querySelector('[role=status]').textContent = message;
        if (again) this.stage.replaceChildren(wait.el);
      } });
      if (run !== this.#run) return;
      await Promise.race([health, new Promise(done => setTimeout(done, 200))]);
      if (run !== this.#run) return;
      clearTimeout(this.#timer);
      answer = got;
      first();
    } catch (problem) {
      if (run !== this.#run) return;
      if (!problem.kind) throw problem;
      clearTimeout(this.#timer);
      this.health.cancel();
      this.#drawn = null;
      this.#still(problem.kind === 'cancelled' ? 'Cancelled' : 'No headline today');
      this.stage.replaceChildren(trouble(problem, retry, actions(problem)));
    } finally {
      wait.stop();
      if (run === this.#run) this.root.removeAttribute('aria-busy');
    }
  }

  /** Draws the deck and puts the playhead and a picked range where they were, or the playhead on the busiest slot. */
  deck(place, options, totals, status) {
    const first = options.slots.every(s => s.state === 'early') && firstTotal(ms(status?.recording_started));
    if (first) options = { ...options, first, go: null, read: () => ({ time: 'Right now', big: 'recording', text: `The first total is there soon after ${first}.` }), moved: () => this.list.replaceChildren(h('p', { class: 'mute' }, 'This comes with the first total.')) };
    const d = deck({ ...options, moved: (a, b, at, from) => {
      this.#places.set(place, [at, from].map(i => options.slots[i]?.a));
      this.listTitle.textContent = this.titled(from != null);
      options.moved?.(a, b);
    } });
    d.setRecorders(recorders(status), settings.off, unfold);
    const active = document.activeElement?.id === 'play';
    this.stage.replaceChildren(d.el);
    this.display.replaceChildren(d.lcd);
    const [before, from] = (this.#places.get(place) || [NaN, NaN]).map(start => options.slots.findIndex(s => s.a === start));
    if (before >= 0) d.move(before, from >= 0 ? from : null);
    else d.move(busiest(options.slots, totals, options.frame));
    if (active) document.getElementById('play').focus({ preventScroll: true });
    this.#onDraw?.();
    this.#onDraw = null;
  }

  /** Lists the loudest conversations of a slot, once the playhead rests on it. */
  settle = debounce(async (slot, sides, calm) => {
    try {
      const answer = await this.pairs.ask('/api/edges', { ...sides, from: iso(slot.a), to: iso(slot.b), limit: limits().list }, { calm,
        onRetry: message => this.list.replaceChildren(h('p', { role: 'status' }, message)) });
      if (answer.status === 'not_kept') this.list.replaceChildren(h('p', { class: 'mute' }, `Host pairs are kept for ${answer.source.kept_for}. This is older.`));
      else this.list.replaceChildren(answer.edges.length ? amounts(edges(answer, range(slot.a, slot.b))) : nothing(slot));
      if (hasProvider(edgeThings(answer))) credit(true);
    } catch (problem) {
      if (!problem.kind) throw problem;
      // Whoever cancelled this already waits for something else.
      if (problem.kind === 'cancelled') return;
      this.list.replaceChildren(trouble(problem, () => this.settle(slot, sides)));
    }
    this.list.removeAttribute('aria-busy');
  }, 220);

  listPairs(slot, sides) {
    this.#dropPairs();
    if (slot.state !== 'full' && slot.state !== 'partial') return this.list.replaceChildren(nothing(slot));
    if (slot.b - slot.a > PAIRS_DAYS * DAY) return this.list.replaceChildren(h('p', { class: 'mute' }, `Pairs can be listed for ${PAIRS_DAYS} days at a time. Pick a shorter range.`));
    this.list.setAttribute('aria-busy', 'true');
    if (!this.list.childElementCount) this.list.replaceChildren(h('p', { class: 'mute' }, 'Listening…'));
    this.settle(slot, sides, this.#calm);
  }

  warnings(answer, status) { return [...warnings(answer, status), status ? null : h('p', { class: 'low' }, h('span', null, 'Could not check which devices report'))]; }

  stop() {
    clearTimeout(this.#timer);
    this.#wait?.stop();
    this.settle.stop();
    for (const line of [this.main, this.health, this.pairs]) line.cancel();
  }
  redraw() { this.#drawn?.(); }
  leave() { this.#run++; this.#drawn = null; this.stop(); }
}

export const mute = (name, on, toggle) => button('Mute', toggle, { class: 'tog', 'data-mute': name, 'aria-pressed': String(on), 'aria-label': `Mute ${name}` });
/** Sides that leave out the muted networks. */
export const muted = () => { const out = [...settings.without].map(n => `-network:${n}`); return { a: out, b: out }; };
