// Managed installs only: who is signed in, the way out, and the doors to My account and Admin. Their code and style load when they are opened.

import { $, h } from './dom.js';
import { onEnd, session, signOut } from './ask.js';

const who = session(), toAdmin = h('a', { href: '#/admin' }, 'Admin'), toAccount = h('a', { class: 'out', href: '#/account' }, 'My account');
let style = null;

who.then(({ name, role }) => {
  if (role === 'admin') $('nav').append(toAdmin);
  $('.right').prepend(toAccount, h('button', { class: 'out', type: 'button', onclick: signOut }, `Sign out ${name}`));
}, () => { /* the page itself says that nothing answers */ });

/** Like every view: draws into root and returns how to leave it. run(me, say, focus) loads the rest. */
function door(root, about, name, link, run) {
  const title = h('h1', { tabindex: -1 }, name);
  let view = null, here = true;
  root.replaceChildren(h('div', { class: 'say one' }, h('div', null, title)));
  about.title(name);
  link.setAttribute('aria-current', 'page');
  if (style) style.disabled = false;
  else { style = h('link', { rel: 'stylesheet', href: '/static/admin.css' }); style.ready = new Promise(done => { style.onload = style.onerror = done; }); document.head.append(style); }
  const say = (head, ...text) => { title.textContent = head; root.replaceChildren(h('div', { class: 'say one' }, h('div', null, title, text, h('p', null, h('a', { href: '#/mix' }, 'Go to Mix'))))); };
  (async () => {
    const me = await who, [forms, start] = await Promise.all([import('./forms.js'), run(me, say), style.ready]);
    onEnd(() => forms.signInAgain(me.kind === 'local' ? me.name : ''));
    if (here && start) view = start(root, about, me, document.activeElement === title);
  })().catch(problem => here && say(`${name} did not open`, h('p', { role: 'alert' }, problem.message)));
  return { still: true, stay: () => view?.stay?.(), leave() { here = false; view?.leave?.(); link.removeAttribute('aria-current'); style.disabled = true; } };
}

export const admin = (root, about) => door(root, about, 'Admin', toAdmin, async (me, say) => me.role === 'admin' ? (await import('./admin/frame.js')).open : say('Only an admin can open this', h('p', null, 'You can see all traffic, but not change settings.')));
export const account = (root, about) => door(root, about, 'My account', toAccount, async () => (await import('./account.js')).open);
