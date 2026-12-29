// Alerts, limits, and what runs here.

import { h, button } from '../dom.js';
import { code, field, line, lockedField, note, pad, paste } from '../forms.js';
import { bytes, plural } from '../format.js';
import { draft, dirty, locked, set, value } from './draft.js';
import { onOff, plain } from './fields.js';
import { known } from './words.js';
import { job, look } from './worker.js';

let told = '';
const start = async (at, kind, text) => { try { await job(kind); told = text; } catch (problem) { told = `That did not start: ${problem.message}`; } await look(); at.redraw(); };

const KINDS = [['silent', 'A device goes silent', 'No flows from it for 15 minutes.'], ['empty', 'Nothing arrives at all', 'No flows from any device for 15 minutes.'], ['disk', 'The disk fills up', ''], ['backup', 'A backup fails', ''], ['new_device', 'A new device shows up', ''], ['rate', 'A sampling rate looks wrong', 'Check the rate reported by a NetFlow v5 device.']];
export const alerts = { draw(at) {
  const kinds = value('alerts.kinds'), last = (at.jobs || []).filter(x => x.kind === 'test_alert').sort((a, b) => b.id - a.id)[0];
  return ['Tell me when', 'Heavy Flow sends one message when something breaks and one when it is fine again.',
    h('div', { class: 'two' }, h('section', { class: 'box pad' }, KINDS.map(([key, title, text]) => onOff('alerts.kinds', title, text, at, { get: () => kinds.includes(key), put: yes => set('alerts.kinds', KINDS.map(x => x[0]).filter(k => k === key ? yes : kinds.includes(k))) }))),
      h('div', { class: 'stack' }, h('section', { class: 'box pad fm' }, h('h2', null, 'Where to'), plain('alerts.url', 'Web address that takes the message', { placeholder: 'https://notify.example.net/heavy-flow' }, { secret: true, hint: 'HTTPS only. Works with ntfy, Gotify, Home Assistant and others that take a webhook. It can hold a password, so it is not shown again.' }),
        line(button('Send a test', () => start(at, 'test_alert', 'The test is on its way.'), { disabled: !value('alerts.url') || dirty() }), h('span', { class: 'note', role: 'status' }, last?.state === 'done' ? 'The last test arrived.' : last?.state === 'failed' ? `The last test failed: ${last.error || 'unknown why'}` : told || (dirty() ? 'Save first.' : '')))),
      pad('Metrics for Prometheus', h('p', null, 'Off until ', code('HEAVY_FLOW_METRICS_PORT'), ' names a port. In this install only programs inside the same container can read it. It has no names or addresses in it.'))))];
} };

const zones = () => Intl.supportedValuesOf?.('timeZone') || [];
export const limits = { draw(at) {
  const fader = (path, title, min, max, step, show, hint) => locked(path) ? pad(null, lockedField(title, show(value(path)), locked(path))) : h('section', { class: 'box pad', 'data-path': path }, h('div', { class: 'fader' }, h('label', { for: path }, title), h('input', { class: 'fd', id: path, type: 'range', min, max, step, value: value(path), 'aria-valuetext': show(value(path)), oninput: event => { set(path, Number(event.target.value)); at.redraw(); } }), h('output', { class: 'v', for: path }, show(value(path))), h('small', null, hint)));
  const zone = locked('timezone') ? lockedField('Time zone', value('timezone'), locked('timezone')) : field('Time zone', h('select', { id: 'timezone', onchange: event => { set('timezone', event.target.value); at.redraw(); } }, [...new Set(['UTC', value('timezone'), ...zones()])].map(z => h('option', { value: z, selected: z === value('timezone') }, z))), 'Days begin at midnight here. The page shows it after the next reload.', 'timezone');
  return ['How hard may one question work?', 'Big questions slow the others down. These values suit most machines.', fader('max_seconds', 'Longest question', 1, 60, 1, n => `${n} s`, 'After that it is stopped, and the page says so.'), fader('max_memory_bytes', 'Memory for one question', 50e6, 1500e6, 50e6, bytes, 'More helps with long periods of single flows.'), fader('max_queries', 'Questions at the same time', 2, 6, 1, String, 'The rest wait in line.'),
    h('div', { class: 'two' }, h('section', { class: 'box pad' }, zone), pad('At these values', h('p', null, 'Questions can take up to ', h('b', null, bytes(value('max_memory_bytes') * value('max_queries'))), ' of memory together.')))];
} };

const PARTS = [['Heavy Flow', 'this site', 'MIT'], ['Akvorado', 'takes the flows in, not modified', 'AGPL-3.0'], ['Apache Kafka', 'holds flows for a moment', 'Apache-2.0'], ['ClickHouse', 'the database', 'Apache-2.0'], ['FastAPI, Starlette, Uvicorn', 'answer the page', 'MIT, BSD-3-Clause'], ['Heavy Flow Text and Mono', 'the letters, made from Red Hat Text and Mono', 'OFL-1.1'], ['DB-IP Lite', 'names of internet providers', 'CC BY 4.0']];
const update = () => paste('Wait for a verified backup. Put the new install archive and checksum beside compose.yaml and run there:',
  `sha256sum -c heavy-flow-install.tar.gz.sha256 &&
tar xzf heavy-flow-install.tar.gz --strip-components=1 &&
sudo docker compose pull &&
sudo docker compose up -d --force-recreate --wait`, h('p', null, 'Recording stops for about a minute. That shows as a gap.'));
export const about = { draw(at) {
  const { running, latest } = at.state.version || {}, news = running && latest && latest !== running, providers = at.state.providers || {};
  return [news ? `Version ${latest} is out` : running ? `You run version ${running}` : 'Which version is this? Unknown', news ? `You run ${running}. Heavy Flow makes a backup before an update changes the database.` : latest ? 'That is the newest one.' : value('updates.check') ? 'Heavy Flow has not heard yet whether there is a newer one.' : 'Heavy Flow does not look for newer ones until you switch that on.',
    h('div', { class: 'two' }, update(),
      h('section', { class: 'box pad' }, onOff('updates.check', 'Look for updates', 'Asks github.com once a day which version is the newest. Nothing about you or your network goes out.', at), onOff('names.providers', 'Refresh provider names', `Checks every day. DB-IP publishes a new list each month. ${providers.error ? `The last try failed: ${providers.error}` : `Age of the list: ${known(providers.age_days, n => plural(n, 'day'))}.`}`, at),
        line(button('Look now', () => start(at, 'check_update', 'Looking.'), { disabled: !draft.now['updates.check']?.value }), told && note(told)))),
    h('section', { class: 'box pad' }, h('h2', null, 'Made with'), h('table', { class: 'lic' }, h('thead', null, h('tr', null, ['Part', 'What it does', 'License'].map(x => h('th', { scope: 'col' }, x)))), h('tbody', null, PARTS.map(([a, b, c]) => h('tr', null, h('td', null, h('b', null, a)), h('td', null, b), h('td', null, c))))), h('div', { class: 'line' }, h('a', { class: 'btn', href: 'https://github.com/akvorado/akvorado', target: '_blank', rel: 'noopener noreferrer' }, 'Akvorado source code')))];
} };
