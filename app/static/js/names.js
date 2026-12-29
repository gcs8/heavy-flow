// What things are called, and which colour a network has.
// An item is how the API names a thing in a filter: "host:nas", "network:Docker", "ip:10.0.0.0/8", "as:15169", "445/tcp".
// A leading - leaves it out, a leading + means that it must match as well.

const COLOURS = ['storage', 'servers', 'docker', 'default', 'cameras', 'iot', 'guest', 'internet', 'unmapped'];
const SPARE = 8;
const known = new Map();

export const isOut = item => item.startsWith('-');
/** Must match on top of the plain ones, of which one is enough. */
export const isAlso = item => item.startsWith('+');
export const bare = item => item.replace(/^-?\+?/, '');
/** Leaves an item out, or takes it in again. "-+" is left out for now and was on top of the others: the item itself remembers. */
export const flip = item => isOut(item) ? item.slice(1) : `-${item}`;
/** Without a plain item, the first + becomes one. They mean the same, but another item can then be added beside it. */
export function settle(items) {
  const first = items.some(x => !isOut(x) && !isAlso(x)) ? -1 : items.findIndex(isAlso);
  return items.map((x, i) => i === first ? bare(x) : x);
}
export const split = item => { const [, kind, value] = /^-?\+?(?:(host|network|ip|as|client):)?([^]*)$/.exec(item); return { kind: kind || 'service', value }; };

/** Remembers the label and network of things from answers, so that a filter can be shown by name. */
export function learn(thing) {
  if (!thing?.item) return thing;
  // An internet address also tells the name of its provider.
  if (thing.type === 'internet_address' && thing.as && thing.provider) learn({ type: 'provider', item: `as:${thing.as}`, name: thing.provider });
  const item = bare(thing.item), old = known.get(item) || {};
  known.set(item, {
    label: thing.type === 'provider' ? thing.name || old.label || thing.label : thing.label || old.label, sub: thing.name && thing.name !== thing.label ? thing.name : old.sub,
    network: thing.network || (thing.type === 'network' ? split(item).value : old.network), as: thing.as ?? old.as,
  });
  return thing;
}
export const about = item => known.get(bare(item)) || {};

export const networkName = name => name === 'internet' ? 'Internet' : name === 'unmapped' ? 'Unmapped' : name;

/** A colour that stays the same for a name. Names are always written next to it. */
export function colour(network) {
  if (!network) return 'var(--Unmapped)';
  const name = network.toLowerCase(), at = COLOURS.indexOf(name);
  if (at >= 0) return `var(--${['Storage', 'Servers', 'Docker', 'Default', 'Cameras', 'IoT', 'Guest', 'Internet', 'Unmapped'][at]})`;
  let sum = 0;
  for (const c of name) sum = (sum * 31 + c.codePointAt(0)) % 9973;
  return `var(--spare${sum % SPARE})`;
}

export const thingName = thing => thing.type === 'provider' && thing.name ? thing.name : thing.label;

export function itemName(item) {
  const { kind, value } = split(item), label = about(item).label;
  if (kind === 'network') return value === 'internet' ? 'the internet' : networkName(value);
  if (kind === 'as') return label || (value === '0' ? 'unknown providers' : `AS${value}`);
  if (kind === 'client') return `client port ${value.split('/')[0]}`;
  if (kind === 'service') return label || (value.split('/')[0] === '0' ? 'no clear service port' : `port ${value}`);
  return value;
}
export function itemNetwork(item) {
  const { kind, value } = split(item);
  return kind === 'network' ? value : kind === 'as' ? 'internet' : about(item).network;
}
