/* A read-only view of the Python study. The browser model supplies only switches. */
(() => {
  'use strict';

  const presets = {
    inference_surge: 'inference_3x_surge',
    vendor_slip: 'vendor_2q_slip',
    standby_power: 'standby_power_delay',
    quota_hoarding: 'silent_quota_hoarding',
    checkpoint_expansion: 'checkpoint_retention_expansion',
    safety_pause: 'safety_release_pause'
  };
  const labels = {
    vendor_delivery_slip: 'Vendor delivery slip',
    chip_efficiency_shift: 'Chip efficiency shift',
    sandbox_cpu_bloat: 'Sandbox CPU growth',
    unrecorded_side_trade: 'Unrecorded side trades',
    checkpoint_retention_expansion: 'Checkpoint retention expansion',
    roadmap_demand_shift: 'Roadmap demand shift',
    unexplained_residual: 'Unexplained residual'
  };
  const ids = Object.keys(presets);
  const causes = Object.keys(labels);

  function lookup(data, switches) {
    if (data?.schema !== 'ledgerline-attribution/v1' || data.evidence !== 'SIMULATED' ||
        data.seed !== 42 || data.horizon_weeks !== 104 || data.strategy !== 'balanced' ||
        data.parameters !== 'defaults' || data.parameter_date !== '2026-12-10' ||
        typeof data.model_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(data.model_sha256) ||
        !switches || Object.keys(switches).length !== ids.length ||
        !ids.every(id => typeof switches[id] === 'boolean')) return null;

    const active = ids.filter(id => switches[id]);
    const expected = active.map(id => presets[id]);
    const key = active.sort().join(',') || 'baseline';
    const row = data.cases?.[key];
    if (!Array.isArray(row?.shocks) || row.shocks.length !== expected.length ||
        !expected.every((name, i) => row.shocks[i] === name) ||
        !Number.isSafeInteger(row.total_cents) || !Number.isSafeInteger(row.cfe_cents) ||
        row.cfe_cents < 0 || !row.causes || Object.keys(row.causes).length !== causes.length ||
        !causes.every(c => Number.isSafeInteger(row.causes[c]))) return null;

    const sum = causes.reduce((n, c) => n + BigInt(row.causes[c]), 0n);
    return sum === BigInt(row.total_cents) ? row : null;
  }

  // Preserve cents even near the safe-integer limit. Never divide by net variance.
  function usd(cents, signed = true) {
    const value = BigInt(Math.abs(cents));
    const sign = cents < 0 ? '−' : signed && cents > 0 ? '+' : '';
    return `${sign}$${(value / 100n).toLocaleString('en-US')}.${String(value % 100n).padStart(2, '0')}`;
  }

  window.renderLedgerlineAttribution = function (mount, switches, data, hash) {
    const row = lookup(data, switches);
    let digest;
    try {
      if (row) digest = hash(JSON.stringify(data));
    } catch {
      // Unserializable data must not take down the interactive browser scenario.
    }
    if (!digest || digest !== mount.dataset.attributionSha256) {
      mount.textContent = 'Attribution unavailable. Load the matching engine export for these shocks.';
      return;
    }
    const limit = Math.max(1, ...Object.values(row.causes).map(Math.abs));
    const rows = causes.map(cause => {
      const cents = row.causes[cause];
      const width = 50 * Math.abs(cents) / limit;
      return `<div data-cause="${cause}" data-cents="${cents}">
        <dt>${labels[cause]}</dt>
        <dd><svg aria-hidden="true" viewBox="0 0 100 10" preserveAspectRatio="none">
          <rect x="${cents < 0 ? 50 - width : 50}" width="${width}" y="1" height="8" fill="currentColor"/>
          <path d="M50 0v10" stroke="var(--muted)" vector-effect="non-scaling-stroke"/>
        </svg><span>${usd(cents)}</span></dd>
      </div>`;
    }).join('');
    mount.innerHTML = `
      <p class="card-desc">SIMULATED · Python engine · USD · Balanced · 104 weeks · Seed 42 · Parameters ${data.parameter_date} · Model
        <code title="${data.model_sha256}">${data.model_sha256.slice(0, 12)}</code></p>
      <p class="card-desc"><strong>Engine scenario</strong> · ${row.shocks.map(id => id.replaceAll('_', ' ')).join(' · ') || 'Baseline'}</p>
      <p class="card-desc">Only the six shock switches select this fixed study. The commitment slider and other browser inputs do not change it.</p>
      <dl class="cost-study">
        <div class="cost-net"><dt>Signed cost variance against plan</dt>
          <dd data-total-cents="${row.total_cents}">${usd(row.total_cents)}</dd></div>
        ${rows}
      </dl>
      <p class="card-desc">Positive values increase cost. Negative values reduce it. The residual is the amount the model cannot explain.</p>
      <dl class="cost-study">
        <div><dt>Asymmetric forecast error cost</dt>
          <dd data-cfe-cents="${row.cfe_cents}">${usd(row.cfe_cents, false)}</dd></div>
      </dl>
      <p class="card-desc">This separate penalty weights underestimates and overestimates differently. Overview shows a browser estimate based on absolute error.</p>`;
  };
})();
