// The pages before the site: the first account, and sign-in. The later steps of setup are loaded once somebody is signed in.

import { $, $$, h, button } from './dom.js';
import { Refusal, ask, enter, session } from './ask.js';
import { code, copy, fail, faults, field, line, signInForm, steps, unsafe } from './forms.js';

const root = $('#view'), title = text => { document.title = `${text} · Heavy Flow`; };
const RESET = 'docker compose exec web python -m app.accounts';

const FAULT = 'This page has a fault', fault = problem => `What you saved is still there. If you report this, add: ${problem?.message || problem}`;
/** What nobody caught. It is said once, above the page, and the page stays as it is. */
function broken(problem) {
  // An answer of the server is already told where it was asked for.
  if (problem?.status != null || $('#fault')) return;
  root.before(h('div', { id: 'fault' }, fail(FAULT, h('p', null, fault(problem)), line(button('Load the page again', () => location.reload())))));
}
addEventListener('error', event => broken(event.error || event.message));
addEventListener('unhandledrejection', event => broken(event.reason));

/** Until somebody says otherwise, the site keeps the time of the browser that set it up. */
async function adoptZone() {
  try {
    const { version, settings } = await ask('GET', '/api/admin/settings'), zone = settings.timezone;
    if (zone.source === 'default') await ask('PUT', '/api/admin/settings', { version, changes: { timezone: Intl.DateTimeFormat().resolvedOptions().timeZone } });
  } catch { /* then it stays UTC, and Limits says so */ }
}

function account(who) {
  title('Setup');
  const secret = h('input', { class: 'code', name: 'code', autocomplete: 'one-time-code', spellcheck: 'false', autocapitalize: 'none', required: true, maxlength: 64 });
  const login = h('input', { name: 'login', autocomplete: 'username', required: true, maxlength: 64, autocapitalize: 'none', spellcheck: 'false' });
  const password = h('input', { name: 'password', type: 'password', autocomplete: 'new-password', required: true, maxlength: 512, oninput: () => count() });
  const length = field('Password', password, 'At least 12 characters.', 'password'), go = h('button', { class: 'btn main', type: 'submit' }, 'Make the account');
  const count = () => { $('small', length).textContent = `At least 12 characters.${password.value ? ` This one has ${password.value.length}.` : ''}`; };
  const form = h('form', { class: 'box pad fm', novalidate: true, onsubmit: async event => {
    event.preventDefault();
    const wrong = {};
    if (!secret.value.trim()) wrong.code = 'Copy the code from the log.';
    if (!/^[a-zA-Z0-9_.-]{1,64}$/.test(login.value.trim())) wrong.login = 'Letters, digits, dot, underscore and hyphen only.';
    if (password.value.length < 12) wrong.password = 'That is too short.';
    faults(form, wrong);
    if (Object.keys(wrong).length) return $('.bad', form).focus();
    go.disabled = true;
    try {
      await enter('setup', { code: secret.value.trim(), login: login.value.trim(), password: password.value });
      await adoptZone();
      history.replaceState(null, '', '/setup#devices');
      location.reload();
    } catch (problem) {
      faults(form, { code: problem.status === 401 ? 'That is not the code, or it is too old. Copy it again from the log.' : problem.message });
      secret.focus();
      go.disabled = false;
    }
  } }, field('One-time code', secret, null, 'code'), field('User name', login, null, 'login'), length, unsafe(who), go);
  root.replaceChildren(steps(0), h('div', { class: 'say one' }, h('div', null, h('h1', { tabindex: -1 }, 'Make the first account'), h('p', null, 'The code shows that this Heavy Flow is yours. It works once.'))),
    h('div', { class: 'acc' }, form, h('div', { class: 'ins' },
      h('div', { class: 'lcd flat' }, h('h2', null, 'Where is the code?'), h('p', null, 'Run this where you started Heavy Flow:'), h('pre', null, 'docker compose logs web'), copy('docker compose logs web', 'Copy the command'), h('p', null, 'One line looks like this:'), h('pre', null, 'Heavy Flow setup code (15 minutes): k7QfX3m9...')),
      h('div', { class: 'box' }, h('h2', null, 'Too late?'), h('p', null, 'This makes a new code: ', code(RESET))))));
}

function signIn(who) {
  title('Sign in');
  const enterSite = () => { location.replace(`/${location.hash}`); };
  const other = button('Use single sign-on', async () => {
    other.disabled = true;
    try { location.assign((await ask('POST', '/api/session/oidc', {})).url); } catch { problem.textContent = 'The sign-in service does not answer. Use a name and password, or try again.'; other.disabled = false; }
  }, { class: 'btn full' }), problem = h('small', { class: 'err', role: 'alert' });
  root.replaceChildren(h('div', { class: 'door' }, h('div', { class: 'box pad fm' }, h('h1', { tabindex: -1 }, 'Sign in'), signInForm(enterSite), unsafe(who), who.oidc && [h('div', { class: 'or' }, 'or'), other, problem],
    h('details', { class: 'q' }, h('summary', null, 'Locked out?'), h('p', null, 'Whoever runs the machine can set a new password. Put your own name at the end:'), h('p', null, code(`${RESET} nora`)))),
  h('div', { class: 'deck plain', 'aria-hidden': 'true' }, ['Storage', 'Servers', 'spare2', 'Cameras', 'Guest', 'Internet'].map((name, i) => h('div', { class: 'tr', style: { '--c': `var(--${name})` } }, h('div', { class: 'hd' }), h('div', { class: 'ln' }, h('span', { class: 'gap all' }), i === 2 && h('span', { class: 'tag mid0' }, 'sign in to listen')))))));
}

// The plain form of the server is there first. What was typed or filled in, and what it had to say, moves over.
const plain = $$('input:not([type=hidden])', root), told = $('[role=alert]', root)?.textContent;
function takeOver() {
  const held = document.activeElement?.name, typed = plain.map(x => [x.name, x.value]);
  return () => {
    for (const [name, value] of typed) { const now = $(`[name=${name}]`, root); if (now) now.value = value; if (now && name === held) now.focus(); }
    if (told) faults(root, { [$('[name=code]', root) ? 'code' : 'password']: told });
  };
}

try {
  const who = await session(), after = takeOver();
  if (who.setup) account(who);
  else if (location.pathname === '/setup') await (await import('./setup.js')).setup(root, who);
  else if (who.role) location.replace(`/${location.hash}`);
  else {
    // Also after a sign-in service said no. Its answer does not stay in the address.
    history.replaceState(null, '', `/signin${location.hash}`);
    signIn(who);
  }
  after();
} catch (problem) {
  root.replaceChildren(h('section', { class: 'state', 'data-state': 'failed', role: 'alert' }, h('h1', null, problem instanceof Refusal ? 'No answer' : FAULT), h('p', null, problem instanceof Refusal ? problem.message : fault(problem)), line(button('Try again', () => location.reload()))));
}
