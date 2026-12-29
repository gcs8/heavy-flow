// Builds the page from nodes and text. Names from the network only ever become text, never HTML.

export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function fill(node, props, kids) {
  for (const [name, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (name === 'style') for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
    else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
    else if (name === 'value') node.value = value;
    else node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...kids.flat(9).filter(k => k != null && k !== false && k !== ''));
  return node;
}

export const h = (tag, props, ...kids) => fill(document.createElement(tag), props, kids);
export const svg = (tag, props, ...kids) => fill(document.createElementNS('http://www.w3.org/2000/svg', tag), props, kids);

/** Puts sentences into a paragraph with spaces between them. A list is one sentence and gets no spaces. */
export const words = (...parts) => parts.filter(p => p != null && p !== false && p !== '').flatMap((p, i) => i ? [' ', p].flat() : [p].flat());

export const button = (text, onclick, props) => h('button', { type: 'button', class: 'btn', onclick, ...props }, text);

/** A row of buttons of which one is pressed. `list` holds [value, text]. */
export const choices = (label, current, list, pick, name) => h('div', { class: 'grp', role: 'group', 'aria-label': label },
  list.map(([value, text]) => button(text, () => pick(value), { [`data-${name}`]: value, 'aria-pressed': String(value === current) })));

export const phone = () => innerWidth <= 736;
export const wide = () => innerWidth > 2300;

export function debounce(run, ms) {
  let timer;
  const later = (...args) => { clearTimeout(timer); timer = setTimeout(run, ms, ...args); };
  later.stop = () => clearTimeout(timer);
  return later;
}
