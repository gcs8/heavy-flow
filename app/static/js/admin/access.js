// People and sign-in, and OIDC.

import { h, button } from '../dom.js';
import { ask, session } from '../ask.js';
import { code, copy, fail, faults, field, forget, line, main, note, pad, question, row, signInAgain, tog } from '../forms.js';
import { dirty, value } from './draft.js';
import { onOff, plain } from './fields.js';
import { low, many, when } from './words.js';

const roles = (id, role) => h('select', { id, required: true }, [['viewer', 'Viewer: sees all traffic'], ['admin', 'Admin: changes settings too']].map(([v, t]) => h('option', { value: v, selected: v === role }, t)));
const newPassword = () => h('input', { type: 'password', autocomplete: 'new-password', maxlength: 512 });

// ---- people

let opened = null;      // the login that is being edited, or '' for a new one
const USERS = '/api/admin/users';
/** Does one thing to a person, at once: accounts are not part of the settings. */
async function act(at, form, method, path, body, own) {
  try { await ask(method, path, body); } catch (problem) { faults(form, { account: problem.status === 422 ? 'Heavy Flow refused that. Is the name taken already, or would no admin be left?' : problem.message }); return; }
  opened = null;
  forget(form);
  // A change ends the sessions of that person.
  if (own && !(await session(true)).role) await signInAgain(at.who.name).catch(() => {});
  await at.reload();
}
function person(at, user, users) {
  const own = at.who.kind === 'local' && at.who.name === user.login, last = user.role === 'admin' && user.enabled && users.filter(x => x.role === 'admin' && x.enabled).length === 1, path = `${USERS}/${encodeURIComponent(user.login)}`;
  const role = roles('person-role', user.role), password = newPassword();
  role.disabled = last;
  const form = h('li', { class: 'edit' }, h('form', { class: 'fm', 'data-path': 'account', onsubmit: event => {
    event.preventDefault();
    if (password.value && password.value.length < 12) return faults(form, { password: 'At least 12 characters.' });
    const change = { ...(role.value !== user.role && { role: role.value }), ...(password.value && { password: password.value }) };
    if (Object.keys(change).length) act(at, form, 'PATCH', path, change, own); else { opened = null; at.redraw(); }
  } }, h('h2', null, user.login), h('div', { class: 'two' }, field('Role', role, last ? 'The last admin with a password stays admin.' : null), field('New password', password, 'Empty leaves it as it is. A new one ends all sessions and tokens of this person.', 'password')),
  line(h('button', { class: 'btn main', type: 'submit' }, 'Save'), button('Close', () => { opened = null; at.redraw(); }), !last && [button(user.enabled ? 'Lock out' : 'Let in again', async () => { if (!user.enabled || await question(`Lock out ${user.login}?`, ['They are signed out at once and cannot sign in.', 'Their API tokens stop working. "Let in again" brings both back.'], [['no', 'Keep'], ['yes', 'Lock out']]) === 'yes') act(at, form, 'PATCH', path, { enabled: !user.enabled }, own); }), button('Remove', async () => { if (await question(`Remove ${user.login}?`, 'Their tokens stop working too.', [['no', 'Keep'], ['yes', 'Remove']]) === 'yes') act(at, form, 'DELETE', path, undefined, own); })])));
  return form;
}
function newcomer(at) {
  const login = h('input', { id: 'person-new', autocomplete: 'off', required: true, maxlength: 64, autocapitalize: 'none', spellcheck: 'false' }), password = newPassword(), role = roles('person-role', 'viewer');
  const form = h('form', { class: 'box pad fm', novalidate: true, 'data-path': 'account', onsubmit: event => {
    event.preventDefault();
    const wrong = {};
    if (!/^[a-zA-Z0-9_.-]{1,64}$/.test(login.value.trim())) wrong.login = 'Letters, digits, dot, underscore and hyphen only.';
    if (password.value.length < 12) wrong.password = 'At least 12 characters.';
    faults(form, wrong);
    if (!Object.keys(wrong).length) act(at, form, 'POST', USERS, { login: login.value.trim(), password: password.value, role: role.value });
  } }, h('h2', null, 'Add a person'), h('div', { class: 'three' }, field('User name', login, null, 'login'), field('First password', password, 'At least 12 characters.', 'password'), field('Role', role)), line(h('button', { class: 'btn main', type: 'submit' }, 'Add'), button('Close', () => { opened = null; at.redraw(); })));
  return form;
}
// ---- what admins did

const PAGE = 50, DID = {
  'sign-in': () => 'signed in', create: x => `added ${x}`, update: x => `changed ${x}`, delete: x => `removed ${x}`, password: x => `set a new password for ${x}`, 'replace setup code': () => 'made a new setup code', 'issue token': () => 'made an API token', 'revoke token': () => 'removed an API token',
  config: x => `saved the settings (version ${x})`, backup: () => 'started a backup', rebuild: () => 'started to rebuild the history', restore: x => /Z$/.test(x) ? `went back to the backup from ${when(x)}` : 'asked to go back to a backup', retry: () => 'started stuck work again', 'go back': () => 'went back to how it was before a restore', test_alert: () => 'sent a test message', check_update: () => 'looked for updates', 'test oidc': () => 'tested OIDC', apply: () => 'sent the settings to the collector again',
}, BY = { setup: 'The first setup', console: 'Somebody at the console', worker: 'Heavy Flow' };
let log = null, more = false, missed = '';
async function older(at) {
  const from = log?.at(-1)?.id;
  try { const got = await ask('GET', `/api/admin/audit?limit=${PAGE}${from ? `&before=${from}` : ''}`); log = [...log || [], ...got]; more = got.length === PAGE; missed = ''; } catch (problem) { missed = problem.message; }
  at.redraw();
}
const doings = at => [line(button(log ? 'Hide what was done' : 'Show what was done', () => { if (log) { log = null; at.redraw(); } else older(at); }, { id: 'log', 'aria-expanded': String(!!log) })),
  log && h('ul', { class: 'rows', 'aria-label': 'What admins did, newest first' }, log.map(x => row('var(--mute)', BY[x.actor] || x.actor.replace(/^\w+:/, ''), '', Object.hasOwn(DID, x.action) ? DID[x.action](x.target) : `${x.action} ${x.target}`, when(x.created)))),
  missed && h('p', { class: 'err', role: 'alert' }, missed), log && more && line(button('Show older', () => older(at), { id: 'older' }))];

export const people = {
  load: () => { log = null; return ask('GET', USERS); },
  draw(at) {
    const users = at.data.people, proxy = value('proxy.enabled');
    return [`${many(users.filter(x => x.enabled).length, 'person', 'people')} can sign in`, 'An admin can change settings. A viewer sees all traffic pages, but not Admin.',
      h('ul', { class: 'rows' }, users.map(x => opened === x.login ? person(at, x, users) : row(x.role === 'admin' ? 'var(--ink)' : 'var(--mute)', x.login, at.who.kind === 'local' && x.login === at.who.name && 'you', x.role === 'admin' ? 'Admin' : 'Viewer', x.enabled ? '' : 'locked out', tog('Edit', () => { opened = x.login; at.redraw(); document.getElementById('person-role')?.focus(); }, { 'aria-label': `Edit ${x.login}` })))),
      opened === '' ? newcomer(at) : line(button('Add a person', () => { opened = ''; at.redraw(); document.getElementById('person-new').focus(); })),
      pad('Ways to sign in', h('div', { class: 'set' }, h('span', null, h('b', null, 'Name and password'), h('small', null, 'Kept in Heavy Flow. Always on, and the last admin with a password cannot be removed.')), h('b', null, 'On')),
        h('div', { class: 'set' }, h('span', null, h('b', null, 'OIDC'), h('small', null, `One account for all your services. ${value('oidc.enabled') ? 'It is on.' : 'It is off.'}`)), h('a', { class: 'btn', href: '#/admin/oidc', 'aria-label': 'Open OIDC' }, 'Open')),
        onOff('proxy.enabled', 'A proxy that already checked', 'For Authentik, Authelia and the like in front. Heavy Flow believes the name the proxy sends, but only from the address you allow.', at),
        proxy && h('div', { class: 'three' }, plain('proxy.trusted_peer', 'Address of the proxy', {}, { list: true, hint: 'Exact addresses. Never one that others share.' }), plain('proxy.user_header', 'Header with the name'), plain('proxy.admins', 'Who is an admin', {}, { list: true, hint: 'Names as the proxy sends them. Everybody else is a viewer.' }))),
      h('section', { class: 'box' }, h('h2', null, 'Nobody can get in any more?'), h('p', null, 'On the machine itself, with your own name at the end: ', code('docker compose exec web python -m app.accounts nora'))), doings(at)];
  },
};

// ---- OIDC

const RESULT = {
  admin: 'You would come in as an admin.', viewer: 'You would come in as a viewer.', busy: 'Two others are being checked right now. Try again in a moment.',
  certificate: 'Heavy Flow does not trust the certificate. Check the service name and the certificate authority.',
  address: 'Heavy Flow could not reach the sign-in service. Check its address and network access.',
  answer: 'Heavy Flow could not understand or verify the answer. Check the issuer address and provider settings.',
  client: 'The service refused the sign-in request. Check the client ID, secret and callback address.',
  group: 'No matching group. Check the groups claim and your membership in an admin or viewer group.',
  failed: 'Sign-in did not finish. Start a new test in this browser.',
  start: 'Heavy Flow could not reach the service, or something is still missing. Is the address right, and is everything filled in?',
};
let problem = '';
export const oidc = { draw(at) {
  const back = `${location.origin}/api/session/callback`, on = value('oidc.enabled'), result = problem ? '' : at.query.get('test'), good = result === 'admin' || result === 'viewer', wrong = problem || (!good && RESULT[result]);
  // The browser goes to the service and comes back here, with the result in the address.
  const go = async () => { problem = ''; at.query.delete('test'); try { location.assign((await ask('POST', '/api/admin/oidc/test', {})).url); } catch (no) { problem = no.status === 401 ? RESULT[no.message] || RESULT.start : no.message; at.redraw(); } };
  return ['Sign in with your own ID service', 'OIDC lets people use the account they already have, for example in Authentik or Keycloak.',
    location.protocol !== 'https:' && low('This needs HTTPS, and this site is open without it'),
    good && h('section', { class: 'box pad', role: 'status' }, h('h2', null, 'The test worked'), h('p', null, RESULT[result], on ? '' : ' Now you can switch it on below.')),
    wrong && fail('The test did not work', h('p', null, wrong), line(main('Try again', go, { disabled: dirty() }))),
    h('div', { class: 'two' }, h('section', { class: 'box pad fm' }, h('h2', null, 'The service'), plain('oidc.issuer', 'Address', { placeholder: 'https://id.example.net/heavy-flow', type: 'url' }), plain('oidc.client_id', 'Client ID'), plain('oidc.secret', 'Client secret', {}, { secret: true }),
        plain('oidc.groups_claim', 'Groups claim', {}, { hint: 'The name of the ID token field that lists your groups. Usually groups.' })),
      h('section', { class: 'box pad fm' }, h('h2', null, 'Who may do what'), plain('oidc.admin_groups', 'Group for admins', {}, { list: true }), plain('oidc.viewer_groups', 'Group for viewers', {}, { list: true }), note('Anyone else stays out.'), h('div', { class: 'fi' }, h('span', { class: 'lbl' }, 'Give this address to the service'), h('div', { class: 'lk open' }, code(back)), h('small', null, 'It must match exactly.')), copy(back, 'Copy the address'))),
    h('section', { class: 'box pad' }, h('h2', null, 'Switch it on'), h('ol', { class: 'how' }, h('li', null, 'Fill in the values above and save.'), h('li', null, 'Test: sign in at the service once. Nothing changes for others yet.'), h('li', null, 'Come back here and switch it on.')),
      line(button('Test it', go, { disabled: dirty(), id: 'oidc-test' }), note(dirty() ? 'Save first.' : 'This takes you to the service and back.')), onOff('oidc.enabled', 'OIDC', on ? 'People can use it.' : 'Nobody can use it yet.', at))];
} };
