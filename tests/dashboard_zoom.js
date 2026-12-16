// Exercise the dashboard's actual handlers with a small DOM and canvas test double.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const elements = {};
function element() {
  const context = {
    draws: 0, paths: [],
    setTransform() { this.draws++; this.paths = []; },
    beginPath() { this.points = []; },
    moveTo(x, y) { this.points.push([x, y]); },
    lineTo(x, y) { this.points.push([x, y]); },
    stroke() { if (this.lineWidth === 2) this.paths.push(this.points); },
    save() {}, restore() {}, rect() {}, clip() {}, fillText() {}
  };
  return {
    dataset: {}, children: [], events: {}, clientWidth: 235, classList: {toggle() {}},
    getContext: () => context,
    append(...children) { this.children.push(...children); },
    appendChild(child) { this.children.push(child); },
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
