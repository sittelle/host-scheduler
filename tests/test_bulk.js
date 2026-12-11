const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('bulk times affect only selected days and are saved explicitly', async () => {
  const elements = new Map();
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, {value: '', checked: false, textContent: ''});
    return elements.get(selector);
  }
  const days = {children: [], append(row) { this.children.push(row); }};
  elements.set('#days', days);
  element('#bulk-start').value = '07:15';
  element('#bulk-end').value = '21:30';
  const document = {
    querySelector: element,
    createElement() {
      const inputs = [{checked: false}, {value: '06:00'}, {value: '23:00'}];
      return {querySelectorAll() { return inputs; }, set innerHTML(value) { this.html = value; }};
    },
  };
  const requests = [];
  const fetch = async (path, options) => {
    requests.push({path, options});
    return {ok: true, json: async () => path === '/api/schedule' && !options
      ? {schedule: {enabled: false, timezone: 'Europe/Berlin', days: Array(7).fill(null)}}
      : path === '/api/system-time' ? {system_time: '10 Dec 2026, 12:00:00 GMT (UTC+0000)'}
      : path === '/api/scheduler-status' ? {message: 'Automatic shutdown paused'} : {ok: true}};
  };
  const html = fs.readFileSync('app/index.html', 'utf8');
  assert.doesNotMatch(html, /id="timezone"|Server management|Outside active hours/);
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script, {document, fetch, location: {}, confirm: () => true, setInterval: () => 0});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(element('#system-time').textContent, /GMT \(UTC\+0000\)/);
  assert.equal(element('#scheduler-status').textContent, 'Automatic shutdown paused');
  const inputs = i => days.children[i].querySelectorAll('input');
  element('#apply-times').onclick();
  assert.match(element('#bulk-status').textContent, /Select at least one day/);
  inputs(0)[0].checked = true;
  inputs(2)[0].checked = true;
  element('#bulk-end').value = '05:00';
  element('#apply-times').onclick();
  assert.equal(inputs(0)[1].value, '06:00');
  assert.match(element('#bulk-status').textContent, /start time before/);
  element('#bulk-end').value = '21:30';
  element('#apply-times').onclick();
  assert.deepEqual([inputs(0)[1].value, inputs(0)[2].value], ['07:15', '21:30']);
  assert.deepEqual([inputs(2)[1].value, inputs(2)[2].value], ['07:15', '21:30']);
  assert.deepEqual([inputs(1)[1].value, inputs(1)[2].value], ['06:00', '23:00']);
  assert.equal(requests.filter(r => r.options?.method === 'POST').length, 0);
  await element('#save').onclick();
  const payload = JSON.parse(requests.find(r => r.options?.method === 'POST').options.body);
  assert.deepEqual(payload.days[0], {start: '07:15', end: '21:30'});
  assert.equal(payload.days[1], null);
  assert.deepEqual(payload.days[2], {start: '07:15', end: '21:30'});
  await element('#shutdown-until-next-start').onclick();
  const shutdown = requests.find(r => r.path === '/api/shutdown-until-next-start');
  assert.equal(shutdown.options.method, 'POST');
  assert.deepEqual(JSON.parse(shutdown.options.body), {});
});
