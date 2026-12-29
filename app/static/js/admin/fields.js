// Fields that are bound to one setting. A setting from the environment is locked and says which variable it is.

import { h, button } from '../dom.js';
import { field, lockedField } from '../forms.js';
import { before, draft, locked, set, value } from './draft.js';

const HIDDEN = '********';
const split = text => text.split(/[\s,]+/).filter(Boolean);

/** A text field. number: whole numbers. list: several words. secret: never shown again. */
export function plain(path, label, props = {}, { number, list, secret, hint } = {}) {
  const variable = locked(path), now = value(path);
  if (!(path in draft.now)) return lockedField(label, 'unknown', path, 'This version does not have it yet.');
  if (variable) return lockedField(label, secret ? now ? 'set, not shown' : 'not set' : [now].flat().join(', ') || 'empty', variable);
  const set_ = before(path) === HIDDEN, input = h('input', { id: path, value: secret ? now === HIDDEN || now == null ? '' : now : [now].flat().join(', '), autocomplete: 'off', spellcheck: 'false', ...props, ...(secret && set_ && { placeholder: now === null ? 'will be removed' : 'set, not shown' }), type: secret ? 'password' : props.type, oninput: event => {
    const text = event.target.value.trim();
    // An empty secret means: leave it as it is.
    set(path, secret && !text ? before(path) : number ? /^\d+$/.test(text) ? Number(text) : text : list ? split(text) : text);
  } });
  const el = field(label, input, hint, path);
  if (secret && set_) el.append(button(now === null ? 'Will be removed when you save' : 'Remove it', event => { set(path, now === null ? before(path) : null); event.target.disabled = true; input.placeholder = 'will be removed'; }, { class: 'tog' }));
  return el;
}

export function onOff(path, title, text, at, props = {}) {
  const variable = locked(path), { get = () => value(path), put = yes => set(path, yes) } = props, now = get();
  return h('div', { class: 'set', 'data-path': path }, h('span', null, h('b', null, title), h('small', null, text, variable && [' Set by ', h('code', null, variable), '.'])),
    h('div', { class: 'grp', role: 'group', 'aria-label': title }, [['On', true], ['Off', false]].map(([t, yes]) => button(t, () => { put(yes); at.redraw(); }, { id: `${path}-${title}-${t}`, disabled: !!variable, 'aria-pressed': String(now === yes) }))));
}
