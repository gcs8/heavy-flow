// Numbers as text. Amounts are plain bytes, packets and bits per second, as the API sends them.

const NARROW = '\u00a0';
const short = v => v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1).replace(/\.0$/, '') : v.toFixed(1);
const scaled = (value, steps, unit) => {
  if (value == null) return '?';
  if (!value) return '0';
  for (const [size, name] of steps) if (value >= size * .9995) return short(value / size) + NARROW + name;
  return Math.round(value) + NARROW + unit;
};

export const bytes = v => scaled(v, [[1e15, 'PB'], [1e12, 'TB'], [1e9, 'GB'], [1e6, 'MB'], [1e3, 'kB']], 'B');
export const rate = v => scaled(v, [[1e12, 'Tb/s'], [1e9, 'Gb/s'], [1e6, 'Mb/s'], [1e3, 'kb/s']], 'b/s');
export const whole = v => Math.round(v).toLocaleString('en-US');
export const count = v => v == null ? '?' : v >= 1e9 ? short(v / 1e9) + 'B' : v >= 1e6 ? short(v / 1e6) + 'M' : v >= 1e4 ? short(v / 1e3) + 'k' : whole(v);
export const longCount = v => v == null ? '?' : v >= 1e9 ? short(v / 1e9) + ' billion' : v >= 1e6 ? short(v / 1e6) + ' million' : whole(v);
const packets = v => v == null ? '?' : `${count(v)} packet${v === 1 ? '' : 's'}`;
export const plural = (n, word) => `${whole(n)} ${word}${n === 1 ? '' : 's'}`;

/** Hours in words: days once there are many, and "about" when they are not whole days. */
export const stretch = (hours, word = '') => hours < 48 ? plural(hours, `${word}hour`) : `${hours % 24 ? 'about ' : ''}${plural(Math.round(hours / 24), `${word}day`)}`;
/** Whether days would read as complete although hours are missing. */
const hides = (hours, all) => hours < all && Math.round(hours / 24) >= Math.floor(all / 24);
/** A part of a period, as short as it can be without reading as the whole: "165 recorded hours", "about 6 recorded days". */
export const some = (hours, all, word) => hides(hours, all) ? plural(hours, `${word}hour`) : stretch(hours, word);
/** "5 of the 24 hours", "about 179 of the 365 days", "165 of the 168 hours", "all 24 hours". */
export function partOf(hours, all) {
  if (hours === all) return all === 1 ? 'the hour' : `all ${all % 24 ? plural(all, 'hour') : stretch(all)}`;
  if (all < 48 || all % 24 || hides(hours, all)) return `${whole(hours)} of the ${plural(all, 'hour')}`;
  return `${hours < 48 ? plural(hours, 'hour') : `${hours % 24 ? 'about ' : ''}${whole(Math.round(hours / 24))}`} of the ${plural(all / 24, 'day')}`;
}

/** A value of a track in the unit it was asked for. */
export const inUnit = (value, unit) => unit === 'packets' ? packets(value) : unit === 'rate' ? rate(value) : bytes(value);

export const share = percent => percent == null ? '' : percent < .1 ? '<0.1%' : percent < 10 ? percent.toFixed(1) + '%' : Math.round(percent) + '%';
/** For sentences: "all", "nearly all", "62%". */
export const portion = percent => percent >= 99.95 ? 'all' : percent >= 99 ? 'nearly all' : percent < 1 ? 'under 1%' : Math.round(percent) + '%';

/** The sampling error, or how few samples there are when an error would say little. */
export function error(sampling, unit = 'bytes') {
  if (!sampling || !sampling.estimated) return 'counted';
  if (sampling.low_confidence) return `only ${plural(sampling.samples, 'sample')}`;
  const e = unit === 'packets' ? sampling.packets_error_percent : sampling.bytes_error_percent;
  if (e == null) return '';
  if (e > 60) return 'a rough guess';
  if (sampling.lower_bound) return e >= 1 ? `at least ±${Math.round(e)}%` : e > 0 ? `at least ±${e.toFixed(1)}%` : 'sampled';
  return e < 1 ? '±1%' : `±${Math.round(e)}%`;
}

export function list(names) {
  return names.length < 3 ? names.join(' and ') : `${names[0]}, ${names[1]} and ${names.length - 2} more`;
}
export const capital = text => text.replace(/^(the|all|about|anything|everything|port|client|no|only|at) /, w => w[0].toUpperCase() + w.slice(1)).replace(/^(anything|everything|sampled)$/, w => w[0].toUpperCase() + w.slice(1)).replace(/^a rough /, 'A rough ');
