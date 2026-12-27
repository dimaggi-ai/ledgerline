/* No DOM or npm dependency. Run the actual scripts and inspect formatted rows. */
'use strict';
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { createHash } = require('node:crypto');
const { runInNewContext } = require('node:vm');

const read = path => readFileSync(join(__dirname, '..', 'web', path), 'utf8');
const window = {};
for (const script of ['data/scenario.js', 'data/attribution.js', 'attribution.js']) {
  runInNewContext(read(script), { window });
}
const hash = text => createHash('sha256').update(text).digest('hex');
const pin = read('index.html').match(/data-attribution-sha256="([a-f0-9]{64})"/)[1];
const data = window.LEDGERLINE_ATTRIBUTION;
const ids = window.LEDGERLINE_SCENARIO.shocks.map(s => s.id);
const flags = mask => Object.fromEntries(ids.map((id, i) => [id, !!(mask & (1 << i))]));
const mount = {
  dataset: {},
  set innerHTML(value) { this.content = value; },
  set textContent(value) { this.content = value; }
};
function render(switches, study, expected = pin) {
  mount.dataset.attributionSha256 = expected;
  window.renderLedgerlineAttribution(mount, switches, study, hash);
  return mount.content;
}
function parseCents(text) {
  return Number(text.replaceAll(/[,$.]/g, '').replace('−', '-'));
}

assert.equal(ids.length, 6);
assert.equal(Object.keys(data.cases).length, 64);
for (let mask = 0; mask < 64; mask++) {
  const switches = flags(mask);
  const key = ids.filter(id => switches[id]).sort().join(',') || 'baseline';
  const row = data.cases[key];
  const html = render(switches, data);
  assert.match(html, /<p class="card-desc">Python engine · USD · Balanced · 104 weeks · Seed 42 · Parameters /);
  const amounts = [...html.matchAll(/data-cause="(\w+)" data-cents="(-?\d+)"[^]*?<span>([^<]+)<\/span>/g)];
  assert.equal(amounts.length, 7);
  let sum = 0;
  for (const [, cause, cents, text] of amounts) {
    assert.equal(Number(cents), row.causes[cause]);
    assert.equal(parseCents(text), Number(cents));
    sum += Number(cents);
  }
  assert.equal(sum, row.total_cents);
  for (const [name, value] of [['total', sum], ['cfe', row.cfe_cents]]) {
    const parts = html.match(new RegExp(`data-${name}-cents="(-?[0-9]+)">([^<]+)`));
    assert.equal(Number(parts[1]), value);
    assert.equal(parseCents(parts[2]), value);
  }
}

// Re-pin synthetic fixtures to exercise the accounting checks independently of the hash.
const fresh = () => JSON.parse(JSON.stringify(data));
const probe = d => render(flags(0), d, hash(JSON.stringify(d)));
const unavailable = /^Attribution unavailable/;
for (const change of [
  d => { delete d.cases.baseline; },
  d => { d.cases.baseline = d.cases.vendor_slip; },
  d => { d.seed++; }, d => { d.horizon_weeks--; }, d => { d.strategy = 'other'; },
  d => { d.parameter_date = 'other'; }, d => { d.model_sha256 = null; },
  d => { d.evidence = 'MEASURED'; }, d => { d.parameters = 'custom'; },
  d => { d.cases.baseline.total_cents++; },
  d => { d.cases.baseline.cfe_cents = -1; },
  d => { d.cases.baseline.causes.vendor_delivery_slip = 0.1; },
  d => { delete d.cases.baseline.causes.vendor_delivery_slip; }
]) {
  const d = fresh();
  change(d);
  assert.match(probe(d), unavailable);
}
assert.match(render(flags(0), undefined), unavailable);
const cyclic = fresh();
cyclic.reference = cyclic;
assert.match(render(flags(0), cyclic), unavailable);
assert.match(render({ ...flags(0), unknown: true }, data), unavailable);
assert.match(render(flags(0), data, 'bad-pin'), unavailable);
const offset = fresh();
const row = offset.cases.baseline;
Object.keys(row.causes).forEach(c => { row.causes[c] = 0; });
row.total_cents = 0;
row.causes.vendor_delivery_slip = 1;
row.causes.unexplained_residual = -1;
assert.match(probe(offset), /−\$0\.01/);
assert.match(probe(offset), /data-total-cents="0">\$0\.00/);
row.total_cents = -1;
row.causes.vendor_delivery_slip = 0;
assert.match(probe(offset), /data-total-cents="-1">−\$0\.01/);
assert.match(render(flags(0), offset), unavailable);
assert.match(render(flags(0), data), /data-total-cents/);
console.log('64 displays reconcile to cents. Signed offsets, refusal and recovery passed.');
