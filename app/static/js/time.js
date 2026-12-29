// Every time on the page is US Eastern, or in the zone that a managed install has set (app/ui.py). The API speaks UTC.

const SET = document.documentElement.dataset.zone, ZONE = SET || 'America/New_York';
export const HOUR = 3600e3, DAY = 24 * HOUR;
/** Start of the current hour. Reads the clock once: twice can be a millisecond apart, which is no whole hour. */
export const thisHour = () => { const now = Date.now(); return now - now % HOUR; };

const clock = new Intl.DateTimeFormat('en-US', {
  timeZone: ZONE, year: 'numeric', month: 'short', day: 'numeric', weekday: 'short', hour: 'numeric', minute: '2-digit', hourCycle: 'h23',
});
/** What the zone is called: next to a time, and in a sentence. */
export const zoneShort = SET ? new Intl.DateTimeFormat('en-US', { timeZone: SET, timeZoneName: 'short' }).formatToParts().find(x => x.type === 'timeZoneName').value : 'ET', zoneWord = SET ? 'local' : 'Eastern';
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const LONG = { Sun: 'Sunday', Mon: 'Monday', Tue: 'Tuesday', Wed: 'Wednesday', Thu: 'Thursday', Fri: 'Friday', Sat: 'Saturday' };

const seen = new Map();
/** Year, month, day, hour, minute and weekday of a moment, on an Eastern clock. */
export function parts(ms) {
  let p = seen.get(ms);
  if (!p) {
    const f = Object.fromEntries(clock.formatToParts(ms).map(x => [x.type, x.value]));
    p = { year: +f.year, month: MONTHS.indexOf(f.month), monthName: f.month, day: +f.day, hour: +f.hour % 24, minute: f.minute, weekday: f.weekday };
    if (seen.size > 5000) seen.clear();
    seen.set(ms, p);
  }
  return p;
}

export const ms = iso => iso == null ? null : Date.parse(iso);
export const iso = moment => new Date(moment).toISOString().slice(0, 19) + 'Z';

/** "4 AM", "4:20 AM". */
export const clockText = (hour, minute) => `${hour % 12 || 12}${minute === '00' ? '' : `:${minute}`} ${hour < 12 ? 'AM' : 'PM'}`;
export const clockName = moment => { const p = parts(moment); return clockText(p.hour, p.minute); };
/** The start of a full UTC hour. In some zones, such as India, that is not a full hour on the clock. */
export const hourName = clockName;
/** While the first hour of a recording runs: when its total can be there. Else null. */
export const firstTotal = began => began != null && began >= thisHour() ? hourName(thisHour() + HOUR) : null;
export const monthDay = moment => { const p = parts(moment); return `${p.monthName} ${p.day}`; };
export const longDate = moment => `${monthDay(moment)}, ${parts(moment).year}`;
export const weekday = moment => LONG[parts(moment).weekday];
export const dayName = (moment, year) => `${parts(moment).weekday}, ${year ? longDate(moment) : monthDay(moment)}`;
const midnight = moment => { const p = parts(moment); return p.hour === 0 && p.minute === '00'; };
/** The year only matters once it could be mistaken. */
const dated = moment => Math.abs(Date.now() - moment) > 330 * DAY ? longDate(moment) : monthDay(moment);

/** "8 to 9 AM", "11 AM to 12 PM". */
export function hourSpan(moment) {
  const a = hourName(moment), b = hourName(moment + HOUR);
  if (a === b) return `${a}, repeated hour`;
  return `${a.slice(-2) === b.slice(-2) ? a.slice(0, -3) : a} to ${b}`;
}

/** A period in words, as short as it can be. */
export function spanName(from, to) {
  if (to - from === HOUR) return `${dated(from)}, ${hourSpan(from)}`;
  if (midnight(from) && midnight(to)) {
    const last = to - HOUR;
    return monthDay(from) === monthDay(last) && to - from <= 25 * HOUR ? dated(from) : `${dated(from)} to ${dated(last)}`;
  }
  const same = monthDay(from) === monthDay(to) && to - from < DAY;
  return same ? `${dated(from)}, ${clockName(from)} to ${clockName(to)}` : `${dated(from)}, ${clockName(from)} to ${dated(to)}, ${clockName(to)}`;
}

export function ago(seconds) {
  if (seconds < 90) return seconds === 1 ? '1 second ago' : `${Math.round(seconds)} seconds ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} minutes ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} hours ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

/** The full UTC hour in which an Eastern wall clock shows this time, or null if clocks skipped it. */
function fromLocal(year, month, day, hour, minute) {
  const wanted = Date.UTC(year, month, day, hour, minute), shown = moment => { const p = parts(moment); return Date.UTC(p.year, p.month, p.day, p.hour, +p.minute); };
  let guess = wanted;
  for (let i = 0; i < 2; i++) guess += wanted - shown(guess);
  return shown(guess) === wanted ? guess - guess % HOUR : null;
}
/** For <input type="datetime-local">. */
export const toField = moment => { const p = parts(moment), z = n => String(n).padStart(2, '0'); return `${p.year}-${z(p.month + 1)}-${z(p.day)}T${z(p.hour)}:${p.minute}`; };
export const fromField = text => { const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(text); return m ? fromLocal(+m[1], m[2] - 1, +m[3], +m[4], +m[5]) : null; };
