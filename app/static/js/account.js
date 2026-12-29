// My account, for everybody who is signed in: the password and the API tokens of a local account.

import { $, h, button } from './dom.js';
import { ask, enter } from './ask.js';
import { copy, faults, field, forget, line, note, pad, question, row, tog, unsafe } from './forms.js';
import { many, when } from './admin/words.js';

const TOKENS = '/api/session/tokens';

function passwordForm(me, changed) {
  const old = h('input', { type: 'password', autocomplete: 'current-password', required: true, maxlength: 512 }), next = h('input', { type: 'password', autocomplete: 'new-password', required: true, maxlength: 512 });
  const go = h('button', { class: 'btn main', type: 'submit' }, 'Change it'), told = h('p', { class: 'saved', role: 'status' });
  const form = h('form', { class: 'box pad fm', novalidate: true, onsubmit: async event => {
    event.preventDefault();
    told.textContent = '';
    faults(form, { ...(!old.value && { current: 'Type the one you have now.' }), ...(next.value.length < 12 && { password: 'At least 12 characters.' }) });
    if ($('.bad', form)) return $('.bad', form).focus();
    go.disabled = true;
    try {
      const password = next.value;
      await ask('POST', '/api/session/password', { current: old.value, password });
      forget(form);
      // That ended every session of this account, this one too.
      try { await enter('login', { login: me.name, password }); } catch { return location.assign('/signin'); }
      form.reset();
      told.textContent = 'Changed. Everywhere else you are signed out, and your tokens are gone.';
      await changed();
    } catch (problem) { faults(form, problem.status === 401 ? { current: 'That is not your password. After 5 wrong tries, each new one has to wait.' } : { password: problem.message }); $('.bad', form).focus(); }
    go.disabled = false;
  } }, h('h2', null, 'Password'), h('div', { class: 'two' }, field('The one you have now', old, null, 'current'), field('The new one', next, 'At least 12 characters.', 'password')), note('A new password signs you out everywhere else and removes all your tokens.'), line(go), told);
  return form;
}

export function open(root, about, me, focus) {
  const title = h('h1', { tabindex: -1 }, 'My account'), hold = h('section', { class: 'stack' }), local = me.kind === 'local';
  let all = null, made = null, naming = false, wrong = '';
  const load = async () => { try { all = await ask('GET', TOKENS); wrong = ''; } catch (problem) { wrong = problem.message; } draw(); };
  const remove = async x => {
    if (await question(`Remove ${x.name}?`, 'The script that uses it stops working.', [['no', 'Keep'], ['yes', 'Remove']]) !== 'yes') return;
    try { await ask('DELETE', `${TOKENS}/${x.id}`); if (made?.id === x.id) made = null; } catch (problem) { wrong = problem.message; return draw(); }
    await load();
  };
  function newToken() {
    const name = h('input', { id: 'token-name', maxlength: 64, placeholder: 'wall-display' }), days = h('select', { id: 'token-days' }, [30, 90, 180, 365].map(n => h('option', { value: n, selected: n === 90 }, `${n} days`)));
    const form = h('form', { class: 'box pad fm', onsubmit: async event => {
      event.preventDefault();
      if (!name.value.trim()) return faults(form, { name: 'It needs a name.' });
      try { made = { name: name.value.trim(), ...await ask('POST', TOKENS, { name: name.value.trim(), days: Number(days.value) }) }; } catch (problem) { return faults(form, { name: problem.message }); }
      naming = false;
      await load();
    } }, h('div', { class: 'two' }, field('What is it for?', name, null, 'name'), field('Good for', days)), line(h('button', { class: 'btn main', type: 'submit' }, 'Make it'), button('Close', () => { naming = false; draw(); })));
    return form;
  }
  function draw() {
    const now = Date.now() / 1000, live = all?.filter(x => x.expires > now).length;
    hold.replaceChildren(...[h('h2', null, !all ? 'API tokens' : live ? `${many(live, 'script')} can read` : 'No script can read'), h('p', null, 'A token is a password for a script. It can ask questions and change nothing. You can have 20.'), wrong && h('p', { class: 'err', role: 'alert' }, wrong),
      made && h('div', { class: 'lcd flat' }, h('div', { class: 'tc' }, `Token for "${made.name}"`), h('pre', { class: 'token' }, made.token), h('p', null, 'Copy it now. Heavy Flow does not show it again.'), h('div', { class: 'line' }, copy(made.token), button('I have it', () => { made = null; draw(); }))),
      all?.length > 0 && h('ul', { class: 'rows' }, all.map(x => row(x.expires > now ? 'var(--ink)' : 'var(--mute)', x.name, '', x.expires > now ? 'can read everything' : 'cannot read any more', `${x.expires > now ? 'until' : 'ended'} ${when(x.expires)}`, tog('Remove', () => remove(x), { 'aria-label': `Remove ${x.name}` })))),
      naming ? newToken() : all && line(button('Make a token', () => { naming = true; draw(); $('#token-name').focus(); }), h('span', { class: 'note' }, 'Give each script its own, so you can remove one without breaking the rest.'))].filter(Boolean));
  }
  root.replaceChildren(h('div', { class: 'stack mine' }, h('div', { class: 'say one' }, h('div', null, title, h('p', null, `You are signed in as ${me.name}. ${me.role === 'admin' ? 'You can see all traffic and change settings.' : 'You can see all traffic, but not change settings.'}`))),
    local ? [passwordForm(me, async () => { made = null; await load(); }), hold] : pad('Password and API tokens', h('p', null, `Your account belongs to ${me.kind === 'oidc' ? 'your sign-in service' : 'the proxy in front of this site'}. Change the password there. Only accounts with a password in Heavy Flow can have API tokens.`)), unsafe(me)));
  about.title('My account');
  if (focus) title.focus({ preventScroll: true });
  if (local) { draw(); load(); }
  return {};
}
