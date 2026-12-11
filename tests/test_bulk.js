const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

async function setup(savedDays = Array(7).fill(null), enabled = false, inherited = undefined) {
  const elements = new Map();
  function element(selector) {
    if (!elements.has(selector)) elements.set(selector, {value: '', checked: false, textContent: '', setAttribute() {}, style: {setProperty() {}}});
    return elements.get(selector);
  }
  const days = {children: [], append(row) { this.children.push(row); }};
  elements.set('#days', days);
  const document = {
    querySelector: element,
    createElement() {
      const children = new Map();
      return {querySelector(selector) {
        if (!children.has(selector)) children.set(selector, {value: '', textContent: '', setAttribute() {}, style: {setProperty() {}}});
        return children.get(selector);
      }, set innerHTML(value) { this.html = value; }};
    },
  };
  const requests = [];
  const fetch = async (path, options) => {
    requests.push({path, options});
    return {ok: true, json: async () => path === '/api/schedule' && !options?.method
      ? {schedule: {enabled, timezone: 'Europe/Berlin', days: savedDays, inherited}}
      : path === '/api/system-time' ? {system_time: '10 Dec 2026, 12:00:00 GMT (UTC+0000)'}
      : path === '/api/next-start' ? {date: '2026-12-12', time: '06:00'}
      : path === '/api/scheduler-status' ? {message: 'Automatic shutdown paused'} : {ok: true}};
  };
  const html = fs.readFileSync('app/index.html', 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script, {document, fetch, location: {}, confirm: () => true, setInterval: () => 0});
  await new Promise(resolve => setImmediate(resolve));
  return {element, days: days.children, requests, html};
}
function part(ui, day, selector) { return ui.days[day].querySelector(selector); }
function change(ui, day, selector, value) { const input = part(ui, day, selector); input.value = String(value); input.oninput(); }
function lastSchedule(ui) { return JSON.parse(ui.requests.filter(r => r.path === '/api/schedule' && r.options).at(-1).options.body); }

test('sliders inherit untouched days, support copy actions and save in 15 minute steps', async () => {
  const ui = await setup();
  assert.doesNotMatch(ui.html, /id="apply-times"|id="bulk-start"/);
  assert.match(ui.days[0].html, /type="range" min="0" max="1440" step="15"/);
  change(ui, 0, '.end-slider', 1380);
  change(ui, 0, '.start-slider', 360);
  assert.equal(part(ui, 6, '.start-time').textContent, '06:00');
  assert.equal(part(ui, 6, '.end-time').textContent, '23:00');
  change(ui, 2, '.end-slider', 1320);
  change(ui, 0, '.start-slider', 375);
  assert.equal(part(ui, 1, '.start-time').textContent, '06:15');
  assert.equal(part(ui, 2, '.start-time').textContent, '06:00');
  assert.equal(part(ui, 3, '.end-time').textContent, '22:00');
  part(ui, 1, '.copy-next').onclick();
  assert.equal(part(ui, 1, '.end-time').textContent, '22:00');
  part(ui, 4, '.copy-previous').onclick();
  part(ui, 0, '.copy-all').onclick();
  assert.equal(part(ui, 6, '.start-time').textContent, '06:15');
  assert.equal(part(ui, 6, '.end-time').textContent, '23:00');
  assert.equal(ui.requests.filter(r => r.options?.method === 'POST').length, 0);
  ui.element('#enabled').checked = true;
  await ui.element('#save').onclick();
  assert.deepEqual(lastSchedule(ui).days, Array(7).fill({start: '06:15', end: '23:00'}));
  await ui.element('#shutdown-until-next-start').onclick();
  assert.equal(ui.requests.find(r => r.path === '/api/shutdown-until-next-start').options.method, 'POST');
  assert.equal(ui.element('#wake-date').value, '2026-12-12');
  assert.equal(ui.element('#wake-time').value, '06:00');
  await ui.element('#shutdown').onclick();
  const manual = ui.requests.find(r => r.path === '/api/shutdown-until');
  assert.deepEqual(JSON.parse(manual.options.body), {date: '2026-12-12', time: '06:00'});
});

test('inheritance persists after saving and reloading', async () => {
  const first = await setup();
  change(first, 0, '.end-slider', 1380);
  change(first, 0, '.start-slider', 360);
  change(first, 2, '.end-slider', 1320);
  await first.element('#save').onclick();
  const saved = lastSchedule(first);
  assert.deepEqual(saved.inherited, [false, true, false, true, true, true, true]);
  const reloaded = await setup(saved.days, false, saved.inherited);
  change(reloaded, 0, '.start-slider', 375);
  assert.equal(part(reloaded, 1, '.start-time').textContent, '06:15');
  assert.equal(part(reloaded, 2, '.start-time').textContent, '06:00');
  assert.equal(part(reloaded, 3, '.end-time').textContent, '22:00');
});

test('saved inactive days and non-grid times survive, clear waits for save', async () => {
  const initial = [{start: '06:07', end: '23:00'}, null, {start: '08:00', end: '22:00'}, null, null, null, null];
  const ui = await setup(initial, true);
  assert.equal(part(ui, 0, '.start-time').textContent, '06:07');
  assert.match(ui.element('#schedule-note').textContent, /outside 15-minute steps/);
  assert.match(part(ui, 1, '.end-time').textContent, /inactive/);
  await ui.element('#save').onclick();
  assert.deepEqual(lastSchedule(ui).days, initial);
  const previousPosts = ui.requests.filter(r => r.options?.method === 'POST').length;
  ui.element('#clear-schedule').onclick();
  assert.equal(ui.element('#enabled').checked, false);
  assert.equal(ui.requests.filter(r => r.options?.method === 'POST').length, previousPosts);
  await ui.element('#save').onclick();
  assert.deepEqual(lastSchedule(ui).days, Array(7).fill(null));
  assert.equal(lastSchedule(ui).enabled, false);
});
