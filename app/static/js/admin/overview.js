// Overview: is it recording, and what needs a look.

import { h } from '../dom.js';
import { box } from '../forms.js';
import { bytes, count, plural } from '../format.js';
import { DAY, ago, longDate, monthDay } from '../time.js';
import { before } from './draft.js';
import { awaited, doubt, hintOf, lastFlow, pastRates, quiet, rebuildRates, shortRow, strangers, takeHint } from './devices.js';
import { disk, firstBackup, nightList } from './data.js';
import { known, low, many, moment, ruler, when } from './words.js';

const years = days => days % 365 === 0 ? plural(days / 365, 'year') : plural(days, 'day');
const short = ms => ms < 90 * 60e3 ? `${Math.round(ms / 60e3)} min` : ms < 2 * DAY ? `${Math.round(ms / 36e5)} h` : `${Math.round(ms / DAY)} days`;
export const overview = {
  draw(at) {
    const { state, flows } = at, all = before('devices'), silent = quiet(at), fresh = strangers(at), now = Date.now(), from = now - DAY, watched = all.filter(d => d.enabled);
    const sending = watched.filter(d => lastFlow(at, d) != null && !silent.includes(d)), down = state.collector === 'down', backup = state.backup, d = state.disk || {}, days = ['raw', 'endpoint', 'zone'].map(x => before(`keep.${x}_days`)), blind = !flows && !state.devices;
    const newest = Math.max(...watched.map(x => lastFlow(at, x) ?? 0), moment(flows?.newest_flow) ?? 0), last = watched.find(x => lastFlow(at, x) === newest);
    const pace = state.devices?.every(x => x.flows_per_s != null) && state.devices.length ? state.devices.reduce((sum, x) => sum + x.flows_per_s, 0) : null;
    const [head, text, warning] = down ? ['Nothing is taken in', `The collector is down${state.since ? ` since ${when(state.since)}` : ''}. What your devices send now is lost.`, 'A gap, not a quiet time']
      : blind ? ['Is it recording? Nobody can tell', 'Neither the database nor the worker answers right now.']
        : !all.length ? [fresh.length ? `${many(fresh.length, 'device waits', 'devices wait')} for you` : 'No device yet', fresh.length ? 'Say what it is, and its flows count.' : 'Turn on the export on your switch or router, and it shows up here.']
          : silent.length ? [`${sending.length ? 'Recording, but ' : ''}${sending.length ? many(silent.length, 'device').toLowerCase() : many(silent.length, 'device')} ${silent.length === 1 ? 'is' : 'are'} silent`, `${silent[0].name} sent its last flow at ${when(lastFlow(at, silent[0]) / 1000)}. Traffic that only it can see is missing since then.`, `Reads low since ${when(lastFlow(at, silent[0]) / 1000)}`]
            : sending.length ? ['Recording', `${many(sending.length, 'device sends', 'devices send')}, and nothing is silent.`] : ['Waiting for the first flow', 'The devices are set up, but none of them has sent anything yet.'];
    const link = (name, sub, warn) => h('li', { class: warn ? 'warn' : null }, h('b', null, name), h('small', null, sub));
    const need = (title, sub, to, act) => h('li', null, h('i'), h('span', null, h('b', null, title), h('small', null, sub)), h('a', { class: 'tog a', href: `#/admin/${to}`, 'aria-label': `${act}: ${title}` }, act));
    const stuck = (at.jobs || []).filter(x => x.state === 'attention');
    const needs = [...stuck.map(x => need(x.kind === 'restore' ? 'Going back to a backup is stuck' : 'The rebuild is stuck', 'it needs you to go on', x.kind === 'restore' ? 'backup' : 'networks', 'Look')), ...all.filter(x => hintOf(at, x)).map(x => h('li', null, h('i'), h('span', null, h('b', null, `${x.name} says a strange rate`), h('small', null, doubt(hintOf(at, x)))), takeHint(at, x))), ...silent.map(x => need(`${x.name} is silent`, `since ${when(lastFlow(at, x) / 1000)}`, 'devices', 'Look')), ...fresh.map(x => need('A new device', x.address, 'devices', 'Add')), state.error && need('The collector refused the settings', state.error, 'devices', 'Look'),
      backup?.last_error && need('A backup failed', backup.last_error, 'backup', 'Look'), state.providers?.error && need('Provider names are old', state.providers.error, 'about', 'Look'), d.days_left != null && d.days_left < 14 && need('The disk fills up', `${plural(Math.max(0, Math.floor(d.days_left)), 'day')} left`, 'storage', 'Look')].filter(Boolean);
    const mark = silent[0] && lastFlow(at, silent[0]) > from ? [lastFlow(at, silent[0]), `${silent[0].name} stops`] : null, began = moment(flows?.recording_started), most = Math.max(...days);
    return [head, [h('p', null, text), warning && low(warning)],
      h('ol', { class: 'chain', 'aria-label': 'From your devices to this page' }, link(watched.length ? blind ? `${plural(watched.length, 'device')}` : `${sending.length} of ${plural(watched.length, 'device')} send${watched.length === 1 ? 's' : ''}` : 'No device', blind ? 'unknown whether they send' : silent.length ? `${silent.length} silent` : watched.length ? sending.length < watched.length ? 'some never sent' : 'all of them' : 'nothing to count', silent.length > 0),
        link('Collector', { ok: 'takes everything in', restarting: 'restarts right now', down: 'is down' }[state.collector] || (state.updated ? `unknown, last news ${when(state.updated)}` : 'unknown'), down), link('Database', flows ? newest ? `newest flow ${ago(Math.max(0, (now - newest) / 1000))}` : 'answers, still empty' : 'does not answer', !flows), link('This site', at.took != null ? `answers in ${at.took.toFixed(1)} s` : 'unknown')),
      h('div', { class: 'desk' }, h('div', { class: 'stack' }, h('div', { class: 'deck recd' }, ruler('Who was sending', from, now, mark), all.map(x => shortRow(at, x, from, !x.enabled ? 'ignored' : silent.includes(x) ? `silent for ${short(now - lastFlow(at, x))}` : awaited(at, x) ? 'waiting' : lastFlow(at, x) == null ? blind ? 'unknown' : 'never sent' : 'recording')), fresh.map(x => shortRow(at, x, from, 'not added')), !all.length && !fresh.length && h('p', { class: 'edit' }, state.unknown ? 'Nothing sends yet.' : 'Unknown whether something sends.')),
        h('div', { class: 'two' }, h('section', { class: 'box' }, h('div', { class: 'boxh' }, h('h2', null, 'Disk'), h('b', null, d.used == null || d.total == null ? 'unknown' : `${bytes(d.used)} of ${bytes(d.total)}`)), disk(d.used, 0, d.total), h('p', null, d.used == null ? 'Heavy Flow cannot tell how full it is.' : d.days_left > 5 * 365 ? 'At this pace there are years of room.' : d.days_left != null ? `At this pace it is full in ${plural(Math.floor(d.days_left), 'day')}.` : 'It is unknown when it would be full.')),
          h('section', { class: 'box' }, h('div', { class: 'boxh' }, h('h2', null, 'Backup'), h('b', null, backup?.list?.length === 0 ? 'none yet' : known(backup?.last_ok, when))), nightList(backup?.list), h('p', null, backup?.last_error ? `The last try failed: ${backup.last_error}` : before('backup.enabled') === false ? 'The nightly backup is off.' : backup?.last_ok ? 'The last one went well.' : firstBackup(at) ? `None yet. ${firstBackup(at)}` : 'Unknown whether there is one.')))),
      h('div', { class: 'ins' }, h('div', { class: 'lcdwrap' }, h('div', { class: 'lcd' }, h('div', { class: 'tc' }, 'Newest flow'), h('div', { class: 'big' }, newest ? ago(Math.max(0, (now - newest) / 1000)).replace(' seconds', ' s').replace(' minutes', ' min') : blind ? 'unknown' : 'none yet'), h('p', null, last ? `From ${last.name}. ` : '', pace != null && `${count(pace * 60)} flows a minute.`))),
        needs.length > 0 && h('section', { class: 'box needs' }, h('h2', null, 'Needs a look'), h('ul', { class: 'unk' }, needs)),
        box('Days kept', h('ul', { class: 'reach' }, days.map((n, i) => h('li', { class: 'on' }, h('i', { style: { width: `${Math.max(4, Math.sqrt(n / most) * 100)}%` } }), h('span', null, years(n)), ' ', h('small', null, ['every flow', 'hourly history', 'totals per network'][i])))), h('p', null, began ? `Recording since ${Date.now() - began > 300 * DAY ? longDate(began) : monthDay(began)}.` : flows ? 'Nothing is recorded yet.' : 'Unknown since when it records.')))), pastRates(at)];
  },
  extra: rebuildRates,
};
