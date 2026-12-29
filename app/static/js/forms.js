// Fields, buttons and questions for setup, sign-in and Admin.

import { $, $$, h, svg, button } from './dom.js';
import { enter, session } from './ask.js';

export const lockIcon = () => svg('svg', { class: 'lockic', viewBox: '0 0 14 16', 'aria-hidden': 'true' }, svg('path', { fill: 'currentColor', d: 'M2 7h10v8H2z' }), svg('path', { fill: 'none', stroke: 'currentColor', 'stroke-width': 2, d: 'M4 7V4.5a3 3 0 0 1 6 0V7' }));
export const main = (text, onclick, props) => button(text, onclick, { class: 'btn main', ...props });
export const tog = (text, onclick, props) => button(text, onclick, { class: 'tog', ...props });
export const line = (...kids) => h('div', { class: 'line' }, kids);
export const note = (...kids) => h('p', { class: 'note' }, kids);
export const box = (title, ...kids) => h('section', { class: 'box' }, title && h('h2', null, title), kids);
export const pad = (title, ...kids) => h('section', { class: 'box pad' }, title && h('h2', null, title), kids);
/** Something that needs a decision or did not work. */
export const fail = (title, ...kids) => h('section', { class: 'fail', role: 'alert' }, h('h2', { class: 'big' }, title), kids);
export const code = text => h('code', null, text);

let last = 0;
/** A field with its label, a hint, and a place for what is wrong with it. `path` is what the server calls it. */
export function field(label, input, hint, path) {
  const id = input.id ||= `f${++last}`;
  input.classList.add('in');
  if (hint) input.setAttribute('aria-describedby', `${id}-hint`);
  return h('div', { class: 'fi', 'data-path': path }, h('label', { for: id }, label), input.type === 'password' ? secret(input) : input, hint && h('small', { id: `${id}-hint` }, hint));
}
/** Empties what must not stay on the page once it is saved, wherever the cursor is. */
export const forget = root => { for (const input of $$('[data-secret]', root)) input.value = ''; };
function secret(input) {
  input.dataset.secret = '';
  const show = button('Show', () => { const open = input.type === 'password'; input.type = open ? 'text' : 'password'; show.textContent = open ? 'Hide' : 'Show'; }, { 'aria-label': 'Show or hide what is typed' });
  return h('div', { class: 'pw' }, input, show);
}
export const lockedField = (label, value, variable, hint = 'Change it there, then restart.') => h('div', { class: 'fi' }, h('span', { class: 'lbl' }, label), h('div', { class: 'lk' }, lockIcon(), h('span', null, value)), h('small', null, 'Set by ', code(variable), `. ${hint}`));

/** Writes what is wrong next to the fields it is about. Returns what has no field on this page. */
export function faults(root, fields) {
  for (const old of $$('[data-fault]', root)) old.remove();
  for (const input of $$('[aria-invalid]', root)) { input.removeAttribute('aria-invalid'); input.classList.remove('bad'); }
  const left = new Map(Object.entries(fields || {}));
  // The most exact field first: networks.0.cidrs before networks.
  for (const place of $$('[data-path]', root).sort((a, b) => b.dataset.path.length - a.dataset.path.length)) {
    const path = place.dataset.path, mine = [...left.keys()].filter(x => x === path || x.startsWith(`${path}.`));
    if (!mine.length) continue;
    const input = $('.in', place), id = `${input?.id || path}-fault`;
    place.append(h('small', { class: 'err', id, 'data-fault': true, role: 'alert' }, mine.map(x => left.get(x)).join(' ')));
    if (input) { input.classList.add('bad'); input.setAttribute('aria-invalid', 'true'); input.setAttribute('aria-errormessage', id); }
    for (const x of mine) left.delete(x);
  }
  return [...left.values()];
}

export const copy = (text, label = 'Copy') => {
  const made = button(label, async () => {
    // Outside HTTPS and localhost only the old way works. If not even that, the text is at least selected.
    try { await navigator.clipboard.writeText(text); made.textContent = 'Copied'; } catch { getSelection().selectAllChildren($('pre, .lk code', made.closest('.lcd, .box'))); made.textContent = document.execCommand('copy') ? 'Copied' : 'Selected, press Ctrl+C'; }
    setTimeout(() => { made.textContent = label; }, 2500);
  });
  return made;
};
/** Something to run or paste. */
export const paste = (title, text, ...more) => h('div', { class: 'lcd flat' }, title && h('h2', null, title), h('pre', null, text), more, copy(text));

/** A question on top of the page. Resolves to the value of the button, or null when it is closed. */
export function question(title, text, answers) {
  return new Promise(done => {
    const box = h('dialog', { class: 'ask', 'aria-labelledby': 'ask-title', onclose: () => { box.remove(); done(box.returnValue || null); } },
      h('h2', { class: 'big', id: 'ask-title' }, title), [text].flat().map(t => h('p', null, t)), line(answers.map(([value, label], i) => button(label, () => box.close(value), i ? {} : { class: 'btn main' }))));
    document.body.append(box);
    box.showModal();
  });
}

/** Name and password. `done` runs once the server has let somebody in. */
export function signInForm(done, name = '') {
  const login = h('input', { name: 'login', autocomplete: 'username', required: true, value: name, maxlength: 64, autocapitalize: 'none', spellcheck: 'false' }), password = h('input', { name: 'password', type: 'password', autocomplete: 'current-password', required: true, maxlength: 512 });
  const go = h('button', { class: 'btn main full', type: 'submit' }, 'Sign in'), form = h('form', { class: 'fm', onsubmit: async event => {
    event.preventDefault();
    go.disabled = true;
    try { await enter('login', { login: login.value.trim(), password: password.value }); await done(); } catch (problem) {
      faults(form, { password: problem.status === 401 ? 'Name or password is wrong. After 5 wrong tries, each new one has to wait.' : problem.message });
      password.select();
    }
    go.disabled = false;
  } }, field('User name', login), field('Password', password, null, 'password'), go);
  return form;
}

let asking = null;
/** The session has ended while somebody was working. The page behind stays as it is. */
export function signInAgain(name) {
  return asking ||= new Promise((done, stop) => {
    let entered = false;
    const box = h('dialog', { class: 'ask', 'aria-labelledby': 'again-title', onclose: async () => { box.remove(); asking = null; if (entered || (await session(true).catch(() => null))?.role) done(); else stop(Object.assign(new Error('You are signed out. Nothing you typed is lost.'), { status: 401, fields: {} })); } },
      h('h2', { class: 'big', id: 'again-title' }, 'Your sign-in has ended'), h('p', null, 'Sign in again to go on. Nothing you typed is lost.'),
      signInForm(() => { entered = true; box.close(); }, name), h('p', { class: 'note' }, 'You use single sign-on? ', h('a', { href: '/signin', target: '_blank' }, 'Sign in in a new tab'), ', then close this.'), button('Close', () => box.close()));
    document.body.append(box);
    box.showModal();
  });
}

/** Once per page, where passwords and settings travel in the open. The server has the same words in WARNING. */
export const unsafe = who => who.encrypted === false && h('p', { class: 'note', 'data-unsafe': true }, h('b', null, 'Not encrypted.'), ' Anyone who can listen in on this network can read your password. Use one you use nowhere else.');
/** The session ended while nobody did anything. `since` is when the page last heard something. */
export const ended = (since, again) => h('section', { class: 'box pad' }, h('h2', null, 'Your sign-in has ended'), h('p', null, `What you see is from ${since}.`), line(button('Sign in again', again, { id: 'again' })));

/** A row of a list: colour, name, and three more columns. */
export const row = (colour, name, sub, middle, right, end) => h('li', { class: 'rw', style: { '--c': colour } }, h('i'), h('div', null, h('b', null, name), sub && h('small', null, sub)), h('div', null, middle), h('div', null, right), h('div', { class: 'end' }, end));

/** Where you are in setup. */
export const steps = at => h('ol', { class: 'steps', 'aria-label': 'Setup' }, ['Account', 'Devices', 'Networks', 'Done'].map((text, i) => h('li', { class: i < at ? 'done' : i === at ? 'now' : null, 'aria-current': i === at ? 'step' : null }, h('span', null, text), h('i', null, i === at && h('b')))));
