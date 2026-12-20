// Exercise the dashboard's actual handlers with a small DOM and canvas test double.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const elements = {};
function element() {
  const context = {
    draws: 0, paths: [],
    setTransform() { this.draws++; this.paths = []; this.labels = []; },
    beginPath() { this.points = []; },
    moveTo(x, y) { this.points.push([x, y]); },
    lineTo(x, y) { this.points.push([x, y]); },
    stroke() { if (this.lineWidth === 2) this.paths.push(this.points); },
    save() {}, restore() {}, rect() {}, clip() {}, fillText(text) { this.labels.push(text); }
  };
  return {
    dataset: {}, style: {setProperty(key, value) { this[key] = value; }}, children: [], events: {}, clientWidth: 235,
    getAttribute(key) { return this[key]; },
    setAttribute(key, value) { this[key] = value; },
    classList: {toggle() {}, contains() { return false; }},
    replaceChildren(...children) { this.children = children; },
    get lastElementChild() { return this.children.at(-1); },
    getContext: () => context,
    append(...children) { this.children.push(...children); },
    appendChild(child) { this.children.push(child); },
    prepend(child) { this.children.unshift(child); },
    addEventListener(name, fn, options) {
      if (name === 'wheel') assert.equal(options.passive, false);
      this.events[name] = fn;
    },
    getBoundingClientRect: () => ({left: 100}),
    setPointerCapture(id) { this.captured = id; }
  };
}
const document = {
  createElement: element,
  getElementById: id => elements[id] ??= element()
};
const html = fs.readFileSync(path.join(__dirname, '../src/ac_telemetry/dashboard.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const dashboard = {document, window: {devicePixelRatio: 2}, setInterval() {}, fetch: () => new Promise(() => {})};
vm.runInNewContext(script, dashboard);

const charts = tab => elements[tab + 'Charts'].children.map(card => card.children[1].children[0]);
const live = charts('live'), analysis = charts('analysis');
function testStandings() {
  const row = {
    player: true, position: 2, driver: '<piloto>', car: 'GT', laps: 0, age: null,
    tyre: {code: 'S', label: 'Blando', color: '#ff5265'},
    times: [{text: '34.210', tone: 'personal'}, {text: '—', tone: 'missing'},
            {text: '01:05.001', tone: 'slower'}, {text: '01:04.900', tone: 'fastest'}],
    gap: '+0.400', interval: '+0.400', state: 'En pista'
  };
  const columns = ['POS','PILOTO','COCHE','NEUMÁTICO','EDAD','VUELTAS','S1','S2','ÚLTIMA','MEJOR','GAP','INT','ESTADO'];
  dashboard.renderStandings({title: 'Clasificación', rows: [row], columns});
  const tr = elements.standingsRows.children[0];
  assert.equal(tr.children.length, columns.length);
  assert.equal(tr.className, 'player');
  assert.equal(tr.children[1].textContent, row.driver);
  assert.equal(tr.children[3].children[0].textContent, 'S');
  assert.equal(tr.children[4].textContent, '—');
  assert.equal(tr.children[5].textContent, 0);
  assert.deepEqual(tr.children.slice(6,10).map(td=>td.className), row.times.map(t=>t.tone));
  const cells = [...tr.children];
  dashboard.renderStandings({title: 'Clasificación', rows: [{...row, gap: '+0.520'}], columns});
  assert.equal(elements.standingsRows.children[0], tr);
  assert.ok(cells.every((cell,i) => cell === tr.children[i]));
  assert.equal(tr.children.at(-3).textContent, '+0.520');
  dashboard.renderStandings(null);
  assert.equal(elements.standingsRows.children.length, 0);
}
testStandings();
const dense = {name: 'Dense', samples: Array.from({length:6000}, (_,i)=>({
  normalized_car_position:i/6000,brake:i===3002?1:i===3003?0:.33123
}))};
const raw = dashboard.lapSeries(dense,'brake').values;
const reduced = dashboard.plotValues(raw,0,1,300,false);
assert.ok(reduced.length<=1204);
assert.ok(reduced.includes(raw[3002]) && reduced.includes(raw[3003]));
const magnified = dashboard.plotValues(raw,.5,.01,300,false);
assert.ok(raw.slice(3000,3061).every(point=>magnified.includes(point)));
dense.samples.push({normalized_car_position:1,brake:.123456789});
assert.equal(dashboard.lapSeries(dense,'brake').values,raw);
assert.equal(raw.length,6001);
assert.equal(dashboard.plotValues(raw,0,1,300,false).at(-1)[1],.123456789*100);
assert.equal(dense.samples[6000].brake,.123456789);
const originalDraws=live[0].getContext().draws;
document.hidden=true;
dashboard.drawLive();
document.hidden=false;
assert.equal(live[0].getContext().draws,originalDraws);
const values = [[0, 1], [.25, 2], [1, 3]];
const series = ['A', 'B'].map(name => ({name, values, maximum: 100}));
const original = JSON.stringify(series);
for (const tab of [live, analysis]) {
  assert.deepEqual(tab.map(c => c.dataset.key), ['speed', 'steering', 'throttle', 'brake', 'rpm', 'gear']);
  for (const canvas of tab) dashboard.drawChart(canvas, series);
}
function wheel(canvas, deltaY) {
  let prevented = false;
  // Canvas starts at 100px, the left margin is 27px and the plot is 200px wide.
  canvas.events.wheel({clientX: 177, deltaY, preventDefault() { prevented = true; }});
  assert(prevented);
}
const gear = analysis[5], view = gear.viewport;
wheel(gear, -100);
assert.equal(view.span, .8);
assert.equal(live[0].viewport.span, 1);
for (const chart of analysis) {
  assert.equal(chart.viewport, view);
  const ctx = chart.getContext();
  assert.equal(ctx.draws, 2);
  assert.equal(ctx.paths.length, 2);
  for (const points of ctx.paths) {
    assert.equal(points[1][0], 77); // The sample under the cursor did not move.
    assert.equal(points.length, chart === gear ? 5 : 3);
  }
}
gear.events.pointerdown({button: 0, pointerId: 7, clientX: 177});
assert.equal(gear.captured, 7);
gear.events.pointermove({pointerId: 7, clientX: -500});
assert.equal(view.start + view.span, 1);
gear.events.pointermove({pointerId: 7, clientX: 500});
assert.equal(view.start, 0);
gear.events.pointerup({pointerId: 7});
gear.events.pointermove({pointerId: 7, clientX: -500});
assert.equal(view.start, 0);
analysis[1].events.dblclick();
assert.equal(view.span, 1);
for (let i = 0; i < 50; i++) wheel(live[2], -100);
assert.equal(live[3].viewport.span, .01);
dashboard.drawChart(live[3], series);
assert.equal(live[3].viewport.span, .01);
wheel(live[3], 100);
assert(live[0].viewport.span > .01);
elements.liveResetZoom.onclick();
assert(live.every(c => c.viewport.start === 0 && c.viewport.span === 1));
assert.equal(JSON.stringify(series), original);

const pedals = [0, .00251, .69873, .69832, .40564, 1];
const lap = {name: 'Pedals', samples: pedals.map((brake, i) => ({
  normalized_car_position: i < 3 ? 0 : .4, brake, throttle: 1 - brake
}))};
for (const tab of [live, analysis]) {
  for (const canvas of tab.slice(2, 4)) {
    const key = canvas.dataset.key;
    const data = dashboard.lapSeries(lap, key);
    dashboard.drawChart(canvas, [data]);
    const ctx = canvas.getContext();
    assert.deepEqual(ctx.labels.slice(0, 11), Array.from({length: 11}, (_, i) => i * 10 + '%'));
    assert.equal(ctx.paths[0].length, pedals.length);
    for (const [i, sample] of lap.samples.entries()) {
      assert.equal(data.values[i][1], sample[key] * 100);
      assert.ok(Math.abs(ctx.paths[0][i][1] - (8 + 204 * (1 - sample[key]))) < 1e-10);
    }
  }
}

async function testLapPanel() {
  elements.analysisCharts.querySelector = selector =>
    analysis.find(c => selector.includes('"' + c.dataset.key + '"'));
  const laps = [3, 2, 1].map(id => ({
    id, lap_number: id + 5, name: 'Vuelta ' + (id + 5), completed: true,
    time: '01:02.30' + id, color: ['#aa1122', '#22bb33', '#11ccdd'][id - 1]
  }));
  dashboard.fetch = async () => ({ok: true, json: async () => lap});
  await dashboard.renderLapList(laps);
  const panel = elements.comparePanel;
  assert.equal(panel.children.length, 3);
  assert.equal(panel.children[0].children[2].textContent, '08');
  assert.match(elements.bestLap.textContent, /V06/);
  assert.equal(panel.children[0].lastElementChild.textContent, laps[0].time);
  wheel(analysis[2], -100);
  const toggle = async index => {
    const box = panel.children[index].children[0];
    box.checked = !box.checked;
    await box.onchange();
  };
  await toggle(0);
  await toggle(2);
  const checks = panel.children.map(row => row.children[0]);
  await dashboard.renderLapList(laps.map(lap => lap.id === 3 ? {...lap, time: '01:00.001'} : lap));
  assert.equal(panel.children[0].lastElementChild.textContent, '01:00.001');
  assert.deepEqual(panel.children.map(row => row.children[0]), checks);
  assert.deepEqual(checks.map(input => input.checked), [false, true, true]);
  for (const chart of analysis) {
    assert.equal(chart.viewport.span, .8);
    assert.deepEqual(Array.from(chart.series, s => s.color), panel.children.slice(1).map(row => row.style.color));
  }
  panel.scrollTop = 42;
  await dashboard.renderLapList([{...laps[0], id: 4, color: '#bada55'}, ...laps]);
  assert.equal(panel.scrollTop, 42);
  assert.deepEqual(panel.children.map(row => row.children[0].checked), [false, false, true, true]);
  await toggle(2);
  await toggle(3);
  assert.ok(analysis.every(chart => chart.series.length === 0 && chart.viewport.span === .8));

  // A slow response from before the crossing must not replace the new result.
  let release;
  dashboard.fetch = () => new Promise(resolve => { release = resolve; });
  const stale = dashboard.refreshLaps();
  dashboard.fetch = async () => ({ok: true, json: async () => laps});
  await dashboard.refreshLaps();
  release({ok: true, json: async () => []});
  await stale;
  assert.equal(panel.children.length, laps.length);
  assert.equal(panel.children[0].lastElementChild.textContent, laps[0].time);
  assert.ok(panel.children.every(row => !row.children[0].checked));
}
async function testHistoricalReload() {
  const sessionStorage = new Map();
  const history = [{id: 4, lap_number: 8, name: 'Vuelta 8', completed: true, time: '01:29.543'},
                   {id: 3, lap_number: 7, name: 'Vuelta 7', completed: true, time: '01:20.345', time_source: 'elapsed'}];
  const open = () => {
    const nodes = {};
    const page = {
      document: {createElement: element, getElementById: id => nodes[id] ??= element()},
      window: {devicePixelRatio: 1, sessionStorage: {
        getItem: key => sessionStorage.get(key) ?? null,
        setItem: (key, value) => sessionStorage.set(key, value)
      }},
      Option: function(text,value){this.value=value;}, setInterval() {},
      fetch: async url => {
        if(url.startsWith('/api/telemetry'))return new Promise(()=>{});
        const result = url === '/api/sessions' ? [{id:'old',name:'Race',created_at:'2026-01-01'}] : history;
        return {ok:true,json:async()=>result};
      }
    };
    vm.runInNewContext(script,page);
    page.document.getElementById('analysisScreen').classList.contains = () => true;
    nodes.analysisSession.add = item => nodes.analysisSession.appendChild(item);
    return {page,nodes};
  };
  const first = open();
  await first.page.refreshSessions();
  first.nodes.analysisSession.value = 'old';
  await first.page.selectSession();
  const checkbox = first.nodes.comparePanel.children[0].children[0];
  checkbox.checked = false;
  await checkbox.onchange();
  const {page,nodes} = open();
  await page.refreshSessions();
  const rows = nodes.comparePanel.children;
  assert.equal(nodes.analysisSession.value, 'old');
  assert.equal(rows[0].children[2].textContent, '08');
  assert.equal(rows[0].lastElementChild.textContent, '01:29.543');
  assert.equal(rows[1].lastElementChild.textContent, '≈01:20.345');
  assert.match(nodes.bestLap.textContent, /V08/);
  assert.deepEqual(rows.map(row=>row.children[0].checked), [false,true]);
}
async function testPause() {
  elements.liveCharts.querySelector = selector =>
    live.find(c => selector.includes('"' + c.dataset.key + '"'));
  vm.runInContext('updating=false', dashboard); // Replace the initial pending fetch.
  const sample = {packet_id: 7, speed_kmh: 170, rpm: 5200, gear: 4, fuel: 20, throttle: .4,
    brake: 0, lateral_g: .2, steering: 0, normalized_car_position: .6, track: 'monza',
    tyre_compound: 'SOFT', tyre_core_temperature: [92, 80, 85, 88]};
  let batch = {lap_id: 1, session_id: 'a', samples: [sample], session_state: 'active',
    indicator: ['CONECTADO', '#45e596'], timing: {current: '00:32.000'},
    map: {x: .4, y: .2, aspect: .8}};
  dashboard.fetch = async url => ({ok: true, json: async () => url === '/api/laps' ? [] : batch});
  await dashboard.update();
  const draws = live[0].getContext().draws;
  batch = {...batch, samples: [], timing: null, map: null, session_state: 'paused',
    indicator: ['SESIÓN EN PAUSA', '#ffdb54']};
  await dashboard.update();
  assert.equal(elements.sessionStatus.textContent, '● SESIÓN EN PAUSA');
  assert.equal(elements.sessionStatus.style.color, '#ffdb54');
  assert.equal(live[0].getContext().draws, draws);
  assert.equal(elements['live-current'].textContent, '00:32.000');
  assert.equal(elements.tyreCompound.textContent, 'SOFT');
  assert.equal(elements.tempFL.textContent, '92.0°C');
  assert.equal(elements.trackMap.hidden, false);
  assert.equal(elements.carMarker.style.left, '40%');
  batch = {...batch, samples: [{...sample, packet_id: 8}], session_state: 'active',
    indicator: ['CONECTADO', '#45e596']};
  await dashboard.update();
  assert.equal(elements.sessionStatus.style.color, '#45e596');
  assert.equal(live[0].series[0].values.length, 2);
}
testLapPanel().then(testHistoricalReload).then(testPause).catch(error => { console.error(error); process.exitCode = 1; });
