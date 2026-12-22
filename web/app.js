/* Ledgerline — Coherent-Cluster Capacity Ledger
 * Pure vanilla ES2022 JS, zero external dependencies, offline & file:// safe.
 */
(() => {
  'use strict';

  const EVIDENCE_LABEL = 'SIMULATED · Synthetic 24-Month Frontier AI Org Model (Not Production Telemetry)';
  const FABRIC_DATE = '2026-12-10';

  /* =========================================================================
   * 1. Pure-JS Synchronous SHA-256 (works offline and under file://)
   * ========================================================================= */
  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ]);

  function sha256Hex(message) {
    const encoder = new TextEncoder();
    const bytes = encoder.encode(String(message));
    const bitLen = bytes.length * 8;
    const paddedLen = (((bytes.length + 9) + 63) >> 6) << 6;
    const padded = new Uint8Array(paddedLen);
    padded.set(bytes);
    padded[bytes.length] = 0x80;
    const view = new DataView(padded.buffer);
    view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
    view.setUint32(paddedLen - 4, bitLen >>> 0, false);

    let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    const w = new Uint32Array(64);

    for (let i = 0; i < paddedLen; i += 64) {
      for (let j = 0; j < 16; j++) w[j] = view.getUint32(i + j * 4, false);
      for (let j = 16; j < 64; j++) {
        const s0 = ((w[j - 15] >>> 7) | (w[j - 15] << 25)) ^ ((w[j - 15] >>> 18) | (w[j - 15] << 14)) ^ (w[j - 15] >>> 3);
        const s1 = ((w[j - 2] >>> 17) | (w[j - 2] << 15)) ^ ((w[j - 2] >>> 19) | (w[j - 2] << 13)) ^ (w[j - 2] >>> 10);
        w[j] = (w[j - 16] + s0 + w[j - 7] + s1) >>> 0;
      }
      let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (let j = 0; j < 64; j++) {
        const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        const ch = (e & f) ^ (~e & g);
        const temp1 = (h + S1 + ch + SHA256_K[j] + w[j]) >>> 0;
        const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }

    return [h0, h1, h2, h3, h4, h5, h6, h7]
      .map((x) => x.toString(16).padStart(8, '0'))
      .join('');
  }

  /* =========================================================================
   * 2. Scenario Inputs and Validation (data/scenario.js)
   * ========================================================================= */
  const SCENARIO = window.LEDGERLINE_SCENARIO;
  const EFFECTS = ['reclaim', 'cure_notice', 'formalize_side_trade', 'quarantine', 'checkpoint_compaction'];
  const SHOCK_IDS = ['inference_surge', 'vendor_slip', 'standby_power', 'quota_hoarding', 'checkpoint_expansion', 'safety_pause'];
  const FAMILY_IDS = ['NVIDIA', 'TPU', 'Trainium', 'AMD'];
  const TEAM_IDS = ['pretrain', 'posttrain', 'inference', 'agentic', 'multimodal', 'safety'];

  // Check the scenario before rendering. On failure, show the error in place of the dashboard.
  function showScenarioError(message) {
    const show = () => {
      const main = document.getElementById('main-content');
      if (!main) return;
      main.innerHTML = '<div class="card" role="alert"><h2 class="card-title">Demo data could not load</h2><p class="card-desc"></p></div>';
      main.querySelector('p').textContent = message;
      const tabs = document.querySelector('.tab-nav-wrap');
      if (tabs) tabs.hidden = true;
      const toggle = document.getElementById('theme-toggle');
      if (toggle) toggle.hidden = true;
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', show);
    else show();
  }

  function validateScenario(sc) {
    if (!sc) return ['data/scenario.js did not load (window.LEDGERLINE_SCENARIO missing)'];
    const errs = [];
    const num = (v) => typeof v === 'number' && Number.isFinite(v);
    const str = (v) => typeof v === 'string' && v.length > 0;
    const bool = (v) => typeof v === 'boolean';
    const need = (obj, where, fields, test, kind) => fields.forEach((k) => {
      if (!obj || !test(obj[k])) errs.push(`${where}.${k} must be ${kind}`);
    });
    const optNum = (obj, where, fields) => fields.forEach((k) => {
      if (obj && obj[k] !== undefined && !num(obj[k])) errs.push(`${where}.${k} must be a number`);
    });
    const list = (arr) => (Array.isArray(arr) ? arr : []);
    const ids = (arr) => list(arr).map((x) => x && x.id).sort().join(',');
    const quarters = (arr) => Array.isArray(arr) && arr.length === 8 && arr.every((q) => q === 0 || q === 1 || q === 2);

    if (!str(sc.redTeamPreset)) errs.push('redTeamPreset must be text');

    const d = sc.demand;
    need(d, 'demand', ['startP50', 'endP50', 'growthExponent', 'seasonalAmp', 'baseInstalled'], num, 'a number');
    if (!d || !Array.isArray(d.supplySteps)) errs.push('demand.supplySteps must be a list');
    else d.supplySteps.forEach((st, i) => {
      need(st, `demand.supplySteps[${i}]`, ['week', 'gpus'], num, 'a number');
      optNum(st, `demand.supplySteps[${i}]`, ['weekVendorShock']);
    });

    if (ids(sc.families) !== [...FAMILY_IDS].sort().join(',')) errs.push(`families ids must be ${FAMILY_IDS.join(', ')}`);
    list(sc.families).forEach((f) => {
      need(f, `family ${f && f.id}`, ['raw', 'placeableRatio', 'productiveRatio', 'costPerUsefulHr', 'weight'], num, 'a number');
      need(f, `family ${f && f.id}`, ['label', 'fabricSpec'], str, 'text');
      need(f, `family ${f && f.id}`, ['qualified'], bool, 'true or false');
    });

    if (ids(sc.teams) !== [...TEAM_IDS].sort().join(',')) errs.push(`teams ids must be ${TEAM_IDS.join(', ')}`);
    list(sc.teams).forEach((t) => {
      need(t, `team ${t && t.id}`, ['quota', 'util', 'staleHrs', 'creditsEarned', 'creditsRedeemed'], num, 'a number');
      need(t, `team ${t && t.id}`, ['name'], str, 'text');
      need(t, `team ${t && t.id}`, ['sideTrade'], bool, 'true or false');
    });

    const trIds = new Set(list(sc.tranches).map((t) => t && t.id));
    if (!Array.isArray(sc.tranches) || sc.tranches.length < 1) errs.push('tranches must be a non-empty list');
    else if (trIds.size !== sc.tranches.length) errs.push('tranche ids must be unique');
    list(sc.tranches).forEach((t) => {
      const w = `tranche ${t && t.id}`;
      need(t, w, ['id'], str, 'text');
      need(t, w, ['mw', 'gpus', 'slipDays', 'cureDays', 'recoverableBaseM'], num, 'a number');
      optNum(t, w, ['slipDaysVendorShock', 'slipDaysStandbyShock']);
      need(t, w, ['name', 'site', 'contractDate'], str, 'text');
      need(t, w, ['fabricQualified'], bool, 'true or false');
      if (t && t.standbySite !== undefined && !bool(t.standbySite)) errs.push(`${w}.standbySite must be true or false`);
      ['powerQ', 'coolingQ', 'fabricQ', 'standbyQ'].forEach((k) => {
        if (!t || !quarters(t[k])) errs.push(`${w}.${k} must be 8 values of 0, 1 or 2`);
      });
      ['powerQStandbyShock', 'standbyQStandbyShock'].forEach((k) => {
        if (t && t[k] !== undefined && !quarters(t[k])) errs.push(`${w}.${k} must be 8 values of 0, 1 or 2`);
      });
    });

    const props = Array.isArray(sc.proposals) ? sc.proposals : [];
    if (props.map((x) => x && x.effect).sort().join(',') !== [...EFFECTS].sort().join(',')) errs.push(`proposals must have one each of ${EFFECTS.join(', ')}`);
    if (new Set(props.map((x) => x && x.id)).size !== props.length) errs.push('proposal ids must be unique');
    props.forEach((p) => {
      const w = `proposal ${p && p.id}`;
      need(p, w, ['gpus', 'impactUsdM', 'creditsAwarded'], num, 'a number');
      need(p, w, ['id', 'title', 'team', 'rationale', 'policyGate', 'lineageNode'], str, 'text');
      if (!p) return;
      ['fromTeam', 'toTeam'].forEach((k) => {
        if (p[k] !== null && !TEAM_IDS.includes(p[k])) errs.push(`${w}.${k} must be null or a known team id`);
      });
      if (p.effect === 'reclaim' && (p.fromTeam === null || p.toTeam === null)) errs.push(`${w} must name fromTeam and toTeam`);
      if (p.trancheId !== undefined && !trIds.has(p.trancheId)) errs.push(`${w}.trancheId must be a known tranche id`);
      if (p.effect === 'cure_notice' && p.trancheId === undefined) errs.push(`${w} must name a trancheId`);
    });

    if (!Array.isArray(sc.nonAccel) || sc.nonAccel.length < 1) errs.push('nonAccel must be a non-empty list');
    else if (new Set(sc.nonAccel.map((n) => n && n.id)).size !== sc.nonAccel.length) errs.push('nonAccel ids must be unique');
    list(sc.nonAccel).forEach((n) => {
      need(n, `nonAccel ${n && n.id}`, ['monthlyUsdM'], num, 'a number');
      need(n, `nonAccel ${n && n.id}`, ['id', 'name'], str, 'text');
    });

    if (ids(sc.shocks) !== [...SHOCK_IDS].sort().join(',')) errs.push(`shocks ids must be ${SHOCK_IDS.join(', ')}`);
    list(sc.shocks).forEach((s) => need(s, `shock ${s && s.id}`, ['name', 'short', 'desc'], str, 'text'));
    return errs;
  }
  let scenarioErrors;
  try {
    scenarioErrors = validateScenario(SCENARIO);
  } catch (e) {
    scenarioErrors = [`check failed (${e && e.message})`];
  }
  if (scenarioErrors.length) {
    const message = 'Ledgerline: data/scenario.js is invalid: ' + scenarioErrors.join('; ');
    showScenarioError(message);
    throw new Error(message);
  }

  const SHOCK_DEFS = SCENARIO.shocks;
  const FAMILY_BASE = SCENARIO.families;
  const TEAM_BASE = SCENARIO.teams;
  const BASE_PROPOSALS = SCENARIO.proposals;
  const proposalByEffect = (effect) => BASE_PROPOSALS.find((x) => x.effect === effect);
  const isApproved = (effect) => state.proposalDecisions[proposalByEffect(effect).id] === 'APPROVED';

  const LINEAGE_NODES = [
    {
      id: 'node_assumption',
      stage: '1. Assumption',
      label: 'Fabric & Demand Assumptions',
      x: 30, y: 78, w: 165, h: 80,
      upstream: [],
      formulaLang: 'Python · FabricQualificationSpec',
      formula:
`# Dated Fabric Qualification Gate (${FABRIC_DATE})
placeable_gpus = sum(
    cluster.raw_gpus
    for cluster in site_clusters
    if cluster.scale_up_ok
       and cluster.scale_out_oversub <= 1.25
       and cluster.ckpt_bw_gbps >= 200
       and cluster.power_cooling_ready
)`,
      params: `Scale-Up: NVLink5 / ICI / NeuronLink · Scale-Out <= 1.25:1 · Checkpoint >= 200 GB/s · Multi-site never merged`
    },
    {
      id: 'node_forecast',
      stage: '2. Forecast',
      label: 'Probabilistic Demand (P10/50/90)',
      x: 235, y: 78, w: 175, h: 80,
      upstream: ['node_assumption'],
      formulaLang: 'SQL · ledgerline.weekly_demand_envelope',
      formula:
`SELECT week_idx,
  PERCENTILE_CONT(0.10) WITHIN GROUP (ORDER BY gpu_req) AS p10,
  PERCENTILE_CONT(0.50) WITHIN GROUP (ORDER BY gpu_req) AS p50,
  PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY gpu_req) AS p90,
  SUM(ABS(actual - p50)) / NULLIF(SUM(actual), 0) AS wape
FROM sim_demand_draws
WHERE fabric_qualified = TRUE
GROUP BY week_idx;`,
      params: `Horizon: 104 weeks (24 months) · Draws: 500 deterministic seeded paths · Non-accel drivers coupled`
    },
    {
      id: 'node_commitment',
      stage: '3. Commitment',
      label: 'Supply Stack & Contract Clauses',
      x: 450, y: 78, w: 175, h: 80,
      upstream: ['node_assumption', 'node_forecast'],
      formulaLang: 'Python · CounterfactualRegretEngine',
      formula:
`overbuild_m = sum(max(0, fixed_supply[w] - demand[w]) * unit_hr_cost * 168 for w in weeks)
shortage_m  = sum(max(0, demand[w] - placeable[w]) * spot_or_opp_cost * 168 for w in weeks)
terminable  = [t for t in tranches if t.slip_days > t.cure_window_days]
recoverable_m = sum(t.penalty_m + t.deposit_m for t in terminable)`,
      params: `Fixed/Spot Mix: User-controlled slider · Cure Windows: 45–60 days · Standby Power Tracked Separately`
    },
    {
      id: 'node_allocation',
      stage: '4. Allocation',
      label: 'Multi-Team Quota & Credit Ledger',
      x: 235, y: 205, w: 175, h: 80,
      upstream: ['node_commitment'],
      formulaLang: 'SQL · ledgerline.team_reclamation_credits',
      formula:
`SELECT team_id,
  SUM(reclaimed_gpu_hrs * 0.25) AS credits_earned,
  SUM(burst_redeemed_credits)   AS credits_redeemed,
  SUM(CASE WHEN idle_days > 14 THEN gpu_hrs ELSE 0 END) AS stale_hold_hrs
FROM coherent_slice_allocations
GROUP BY team_id;`,
      params: `6 Frontier Teams · Stale-Hold Threshold: 14 consecutive days <5% SM occupancy`
    },
    {
      id: 'node_occupancy',
      stage: '5. Occupancy',
      label: 'Live Productive Goodput & CFE',
      x: 450, y: 205, w: 175, h: 80,
      upstream: ['node_forecast', 'node_allocation'],
      formulaLang: 'Python · GoodputAndTrackingSignal',
      formula:
`productive_gpus[w] = min(placeable[w], demand_p50[w]) * goodput_efficiency[w]
signed_bias = sum(actual[w] - p50[w]) / sum(actual[w])  # > 0: forecast is low; undefined if sum(actual) == 0
tracking_signal = sum(actual[w] - p50[w]) / mad_error
cfe_usd_m = sum(abs(actual[w] - p50[w]) * blended_useful_hr_cost * 168) / 1e6`,
      params: `Goodput excludes checkpoint stalls, stale holds, and unqualified RoCEv2 fabric`
    },
    {
      id: 'node_proposal',
      stage: '6. Agent Proposal',
      label: 'Tool-Guarded Governed Action',
      x: 665, y: 142, w: 175, h: 80,
      upstream: ['node_commitment', 'node_allocation', 'node_occupancy'],
      formulaLang: 'Python · ToolGuardProposalAudit',
      formula:
`entry_payload = f"{seq}|{utc_iso}|{actor}|{action}|{target}|{impact_m:.2f}"
entry_hash = sha256(f"{prev_hash}||{entry_payload}")
assert actor == "human-reviewer"  # Agents propose; humans approve/reject`,
      params: `Append-Only SHA-256 Chain · Zero Agent Self-Approval · Exportable JSON`
    }
  ];

  const LINEAGE_EDGES = [
    ['node_assumption', 'node_forecast'],
    ['node_assumption', 'node_commitment'],
    ['node_forecast', 'node_commitment'],
    ['node_commitment', 'node_allocation'],
    ['node_forecast', 'node_occupancy'],
    ['node_allocation', 'node_occupancy'],
    ['node_commitment', 'node_proposal'],
    ['node_allocation', 'node_proposal'],
    ['node_occupancy', 'node_proposal']
  ];

  /* =========================================================================
   * 3. Application State
   * ========================================================================= */
  const state = {
    theme: document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light',
    activeTab: 'demand',
    selectedFamily: 'ALL',
    fixedMixPct: 72,
    selectedLineageId: 'node_proposal',
    shocks: {
      inference_surge: false,
      vendor_slip: false,
      standby_power: false,
      quota_hoarding: false,
      checkpoint_expansion: false,
      safety_pause: false
    },
    proposalDecisions: {}, // id -> 'APPROVED' | 'REJECTED' | 'PENDING'
    auditLog: [],
    lastRedTeam: null
  };

  /* =========================================================================
   * 4. Audit Log (Append-Only SHA-256 Chain)
   * ========================================================================= */
  function appendAuditEntry(actor, action, target, impactUsdM, note = '') {
    const seq = state.auditLog.length + 1;
    const timestamp = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
    const prevHash = state.auditLog.length
      ? state.auditLog[state.auditLog.length - 1].entryHash
      : '0000000000000000000000000000000000000000000000000000000000000000';
    const payload = `${seq}|${timestamp}|${actor}|${action}|${target}|${Number(impactUsdM).toFixed(2)}|${note}`;
    const entryHash = sha256Hex(`${prevHash}||${payload}`);
    const entry = { seq, timestamp, actor, action, target, impactUsdM: Number(impactUsdM), note, prevHash, entryHash };
    state.auditLog.push(entry);
    return entry;
  }

  function seedInitialAuditLog() {
    state.auditLog = [];
    appendAuditEntry('ledgerline-engine', 'INIT_MODEL', 'node_assumption', 0.0, 'Seeded 104-week synthetic coherent-cluster ledger');
    const reclaim = proposalByEffect('reclaim');
    const cure = proposalByEffect('cure_notice');
    appendAuditEntry('ledgerline-agent', 'PROPOSE_RECLAIM', reclaim.id, reclaim.impactUsdM, reclaim.title);
    appendAuditEntry('ledgerline-agent', 'PROPOSE_CURE_NOTICE', cure.id, cure.impactUsdM, cure.title);
  }

  /* =========================================================================
   * 5. Deterministic 104-Week Coherent-Cluster Simulation Engine
   * ========================================================================= */
  function seededNoise(i, salt = 17) {
    const x = Math.sin(i * 12.9898 + salt * 78.233) * 43758.5453;
    return (x - Math.floor(x)) * 2 - 1; // [-1, 1]
  }

  function computeSimulation(shocksOverride = null, fixedMixOverride = null) {
    const s = shocksOverride || state.shocks;
    const fixedMix = (fixedMixOverride !== null ? fixedMixOverride : state.fixedMixPct) / 100;

    // Count approved proposals for live reclamation feedback
    const reclaimProp = proposalByEffect('reclaim');
    const sideTradeProp = proposalByEffect('formalize_side_trade');
    const approvedReclaim = isApproved('reclaim') ? reclaimProp.gpus : 0;
    const approvedCkptOpt = isApproved('checkpoint_compaction') ? 0.35 : 0;
    const approvedQuarantine = isApproved('quarantine');
    const D = SCENARIO.demand;

    // 104-week series
    const weeks = [];
    const famSel = FAMILY_BASE.find((f) => f.id === state.selectedFamily);
    const familyWeight = famSel ? famSel.weight : 1.0;

    let absErrSum = 0;
    let actualSum = 0;
    let signedErrSum = 0;
    let cfeUsdM = 0;

    for (let w = 0; w < 104; w++) {
      const progress = w / 103;
      const year = w < 52 ? 2026 : 2027;
      const wkNum = (w % 52) + 1;
      const label = `${year}-W${String(wkNum).padStart(2, '0')}`;

      // Baseline organic demand growth from the scenario
      let p50 = (D.startP50 + (D.endP50 - D.startP50) * Math.pow(progress, D.growthExponent)) * (1 + D.seasonalAmp * Math.sin(w / 5.5));
      if (s.inference_surge && w >= 36) {
        const ramp = Math.min(1, (w - 36) / 14);
        p50 *= 1 + 0.58 * ramp; // 3x inference portion (~29% of total) -> +58% org-wide
      }
      if (s.safety_pause && w >= 48 && w <= 57) {
        p50 *= 0.84; // 60-day (~9 weeks) rollout pause
      }

      const spread = 0.12 + 0.09 * progress + (s.inference_surge ? 0.05 : 0);
      const p10 = p50 * (1 - spread);
      const p90 = p50 * (1 + spread * 1.12);

      // Step-function tranche supply (Installed Raw)
      let installedRaw = D.baseInstalled;
      D.supplySteps.forEach((st) => {
        const landWeek = s.vendor_slip && st.weekVendorShock != null ? st.weekVendorShock : st.week;
        if (w >= landWeek) installedRaw += st.gpus;
      });

      // Fabric-qualified placeable capacity
      let qualRatio = 0.905;
      if (s.standby_power && w >= 28 && w < 46) qualRatio -= 0.14;
      if (s.vendor_slip && w >= 32 && w < 58) qualRatio -= 0.04;
      if (approvedQuarantine) qualRatio -= 0.025; // honestly removes unqualified RoCEv2
      const placeable = Math.round(installedRaw * Math.max(0.62, qualRatio));

      // Actual realized demand (with deterministic noise + shock surprise)
      const surprise =
        seededNoise(w, 29) * 0.06 +
        (s.inference_surge && w >= 36 ? 0.11 : 0) +
        (s.safety_pause && w >= 48 && w <= 57 ? -0.14 : 0);
      const actualDemand = Math.max(12000, p50 * (1 + surprise));

      // Goodput efficiency (productive occupancy)
      let goodput = 0.875;
      if (s.quota_hoarding) goodput -= 0.11;
      if (s.checkpoint_expansion) goodput -= (0.055 * (1 - approvedCkptOpt));
      if (s.safety_pause && w >= 48 && w <= 57) goodput -= 0.07;
      if (approvedReclaim > 0) goodput += 0.02;

      const productive = Math.round(Math.min(placeable, actualDemand) * Math.min(0.95, Math.max(0.55, goodput)));

      // Forecast accuracy metrics
      const err = actualDemand - p50;
      absErrSum += Math.abs(err);
      actualSum += actualDemand;
      signedErrSum += err;
      cfeUsdM += (Math.abs(err) * 3.55 * 168) / 1e6;

      weeks.push({
        w,
        label,
        p10: Math.round(p10 * familyWeight),
        p50: Math.round(p50 * familyWeight),
        p90: Math.round(p90 * familyWeight),
        installedRaw: Math.round(installedRaw * familyWeight),
        placeable: Math.round(placeable * familyWeight),
        productive: Math.round(productive * familyWeight)
      });
    }

    const latest = weeks[weeks.length - 1];
    const wapePct = actualSum > 0 ? (absErrSum / actualSum) * 100 : null;
    const signedBiasPct = actualSum > 0 ? (signedErrSum / actualSum) * 100 : null;
    const mad = absErrSum / 104;
    const trackingSignal = mad > 0 ? signedErrSum / mad : 0;

    // Non-accelerator cost drivers ($M/mo)
    const ckptMult = s.checkpoint_expansion ? (2.5 - approvedCkptOpt * 0.85) : 1.0;
    const egressMult = s.inference_surge ? 1.85 : 1.0;
    const naMult = {
      tier1: ckptMult,
      tier2: s.checkpoint_expansion ? 1.3 : 1,
      egress: egressMult,
      host: 1
    };
    const naColor = { tier1: 'var(--series-demand)', tier2: 'var(--series-placeable)', egress: 'var(--series-supply)', host: 'var(--series-occupancy)' };
    const nonAccel = SCENARIO.nonAccel.map((n) => ({
      id: n.id, name: n.name, monthlyUsdM: +(n.monthlyUsdM * (naMult[n.id] || 1)).toFixed(1), color: naColor[n.id] || 'var(--series-demand)'
    }));
    const nonAccelTotalM = nonAccel.reduce((a, b) => a + b.monthlyUsdM, 0);
    const accelMonthlyM = (latest.installedRaw * 3.45 * 730) / 1e6 / Math.max(0.1, familyWeight);
    const nonAccelSharePct = (nonAccelTotalM / (nonAccelTotalM + accelMonthlyM)) * 100;

    // 4-Family breakdown
    const families = FAMILY_BASE.map((f) => {
      let raw = f.raw;
      let pRatio = f.placeableRatio;
      let prodRatio = f.productiveRatio;
      let qualified = f.qualified;

      if (s.vendor_slip && f.id === 'NVIDIA') raw = Math.round(raw * 0.84);
      if (s.standby_power && (f.id === 'NVIDIA' || f.id === 'AMD')) pRatio -= 0.11;
      if (s.quota_hoarding) prodRatio -= 0.09;
      if (s.checkpoint_expansion) prodRatio -= 0.04 * (1 - approvedCkptOpt);
      if (approvedQuarantine && f.id === 'AMD') {
        pRatio = 0.62;
        qualified = false;
      }

      const placeable = Math.round(raw * Math.max(0.5, pRatio));
      const productive = Math.round(placeable * Math.max(0.45, prodRatio));
      const goodputPct = placeable > 0 ? (productive / placeable) * 100 : 0;
      const costUseful = +(f.costPerUsefulHr / Math.max(0.55, goodputPct / 100)).toFixed(2);
      return { ...f, raw, placeable, productive, goodputPct, costUseful, qualified };
    });

    // 6-Team Allocation & 12-Month Heatmap
    const teams = TEAM_BASE.map((t, idx) => {
      let quota = t.quota;
      let util = t.util;
      let staleHrs = t.staleHrs;
      let sideTrade = t.sideTrade;
      let creditsEarned = t.creditsEarned;

      if (t.id === reclaimProp.fromTeam && approvedReclaim > 0) {
        quota -= approvedReclaim;
        staleHrs = Math.max(400, staleHrs - 3200);
        util = Math.min(0.92, util + 0.14);
        creditsEarned += reclaimProp.creditsAwarded;
      }
      if (t.id === reclaimProp.toTeam && approvedReclaim > 0) {
        quota += approvedReclaim;
      }
      if (t.id === sideTradeProp.fromTeam && isApproved('formalize_side_trade')) {
        sideTrade = false;
        creditsEarned += sideTradeProp.creditsAwarded;
      }
      if (s.quota_hoarding && (t.id === 'multimodal' || t.id === 'agentic' || t.id === 'posttrain')) {
        util -= 0.15;
        staleHrs = Math.round(staleHrs * 1.9);
        sideTrade = true;
      }
      if (s.inference_surge && (t.id === 'inference' || t.id === 'agentic')) {
        util = Math.min(0.98, util + 0.08);
      }
      if (s.safety_pause && t.id === 'safety') util = Math.min(0.97, util + 0.11);
      if (s.safety_pause && t.id === 'inference') util = Math.max(0.54, util - 0.18);

      const liveUsed = Math.round(quota * util);
      const months = [];
      for (let m = 0; m < 12; m++) {
        const wave = Math.sin((m + idx * 1.3) * 0.7) * 0.06;
        const val = Math.round(Math.min(99, Math.max(38, (util + wave) * 100)));
        months.push(val);
      }
      const balance = creditsEarned - t.creditsRedeemed;
      const tier = balance >= 1400 ? 'Tier-1 Priority' : balance >= 700 ? 'Tier-2 Burst' : 'Standard';
      return { ...t, quota, util, liveUsed, staleHrs, sideTrade, creditsEarned, balance, tier, months };
    });

    // Physical Readiness Tranches & Contract Radar
    const tranches = SCENARIO.tranches.map((t) => {
      const pick = (base, shocked, on) => (on && shocked != null ? shocked : base);
      return {
        ...t,
        slipDays: s.standby_power && t.slipDaysStandbyShock != null ? t.slipDaysStandbyShock : pick(t.slipDays, t.slipDaysVendorShock, s.vendor_slip),
        powerQ: pick(t.powerQ, t.powerQStandbyShock, s.standby_power),
        standbyQ: pick(t.standbyQ, t.standbyQStandbyShock, s.standby_power),
        fabricQualified: t.standbySite && s.standby_power ? false : t.fabricQualified
      };
    }).map((tr) => {
      const terminable = tr.slipDays > tr.cureDays;
      const recoverableM = terminable ? +(tr.recoverableBaseM * (1 + (tr.slipDays - tr.cureDays) / 180)).toFixed(1) : 0;
      return { ...tr, terminable, recoverableM };
    });

    // Forecast-Error Attribution Tree ($M decomposition summing to cfeUsdM)
    const rawWeights = {
      demandVol: 0.24 + (s.inference_surge ? 0.28 : 0),
      mixShift: 0.14 + (s.safety_pause ? 0.16 : 0),
      vendorSlip: 0.20 + (s.vendor_slip ? 0.26 : 0),
      powerFabric: 0.18 + (s.standby_power ? 0.24 : 0),
      hoarding: 0.13 + (s.quota_hoarding ? 0.22 : 0),
      nonAccel: 0.11 + (s.checkpoint_expansion ? 0.18 : 0)
    };
    const wSum = Object.values(rawWeights).reduce((a, b) => a + b, 0);
    const errorTree = {
      totalM: +cfeUsdM.toFixed(1),
      branches: [
        {
          name: 'Demand-Side Variance',
          usdM: +(cfeUsdM * (rawWeights.demandVol + rawWeights.mixShift) / wSum).toFixed(1),
          leaves: [
            { name: 'Inference & Volume Error', usdM: +(cfeUsdM * rawWeights.demandVol / wSum).toFixed(1) },
            { name: 'Model Mix & Release Timing', usdM: +(cfeUsdM * rawWeights.mixShift / wSum).toFixed(1) }
          ]
        },
        {
          name: 'Supply & Fabric Variance',
          usdM: +(cfeUsdM * (rawWeights.vendorSlip + rawWeights.powerFabric) / wSum).toFixed(1),
          leaves: [
            { name: 'Vendor Delivery Slippage', usdM: +(cfeUsdM * rawWeights.vendorSlip / wSum).toFixed(1) },
            { name: 'Power & Fabric Stranding', usdM: +(cfeUsdM * rawWeights.powerFabric / wSum).toFixed(1) }
          ]
        },
        {
          name: 'Operations & Storage Variance',
          usdM: +(cfeUsdM * (rawWeights.hoarding + rawWeights.nonAccel) / wSum).toFixed(1),
          leaves: [
            { name: 'Stale-Hold Quota Hoarding', usdM: +(cfeUsdM * rawWeights.hoarding / wSum).toFixed(1) },
            { name: 'Checkpoint & Egress Drift', usdM: +(cfeUsdM * rawWeights.nonAccel / wSum).toFixed(1) }
          ]
        }
      ]
    };

    // Counterfactual Regret Replay across strategies
    function evalStrategy(label, pct) {
      const f = pct / 100;
      const surgeFactor = s.inference_surge ? 1.75 : 1.0;
      const slipFactor = s.vendor_slip ? 1.45 : 1.0;
      const pauseFactor = s.safety_pause ? 1.55 : 1.0;
      const powerFactor = s.standby_power ? 1.35 : 1.0;

      // Higher fixed % raises overbuild regret (especially on pause/power stranding), lowers shortage regret (especially on surge)
      const overbuildM = +(18.5 * Math.pow(f / 0.70, 2.3) * pauseFactor * powerFactor * (s.quota_hoarding ? 1.2 : 1.0)).toFixed(1);
      const shortageM = +(21.0 * Math.pow((1 - f) / 0.30, 1.85) * surgeFactor * slipFactor).toFixed(1);
      const totalRegretM = +(overbuildM + shortageM).toFixed(1);
      const goodputPct = +(Math.min(94.5, Math.max(66.0, 88.2 - (Math.abs(pct - 72) * 0.22) - (s.quota_hoarding ? 6.5 : 0) - (s.standby_power ? 4.2 : 0)))).toFixed(1);
      return { label, fixedPct: pct, overbuildM, shortageM, totalRegretM, goodputPct };
    }

    const regretStrategies = [
      evalStrategy('Conservative (85% Fixed)', 85),
      evalStrategy('Balanced (70% Fixed)', 70),
      evalStrategy('Aggressive (55% Fixed)', 55),
      evalStrategy(`Your Mix (${Math.round(fixedMix * 100)}% Fixed)`, Math.round(fixedMix * 100))
    ];

    return {
      weeks,
      latest,
      kpis: {
        installedRaw: latest.installedRaw,
        placeable: latest.placeable,
        productive: latest.productive,
        wapePct: wapePct === null ? null : +wapePct.toFixed(1),
        signedBiasPct: signedBiasPct === null ? null : +signedBiasPct.toFixed(1),
        trackingSignal: +trackingSignal.toFixed(2),
        cfeUsdM: +cfeUsdM.toFixed(1),
        nonAccelSharePct: +nonAccelSharePct.toFixed(1)
      },
      families,
      nonAccel,
      nonAccelTotalM: +nonAccelTotalM.toFixed(1),
      teams,
      tranches,
      errorTree,
      regretStrategies
    };
  }

  /* =========================================================================
   * 6. SVG Rendering Helpers
   * ========================================================================= */
  // A percentage error has no value when actual hours are zero.
  const fmtErrPct = (v) => (v === null ? 'Undefined' : `${v.toFixed(1)}%`);
  function fmtInt(n) {
    return Math.round(n).toLocaleString('en-US');
  }

  // SVG text does not wrap. Split a label at spaces into at most maxLines lines of
  // about maxChars characters; the last line ends with an ellipsis if text remains.
  function wrapWords(text, maxChars, maxLines) {
    const lines = [];
    let line = '';
    for (const word of String(text).split(/\s+/).filter(Boolean)) {
      if (line && (line + ' ' + word).length > maxChars) {
        lines.push(line);
        line = word;
      } else {
        line = line ? line + ' ' + word : word;
      }
    }
    if (line) lines.push(line);
    if (lines.length > maxLines) {
      const kept = lines.slice(0, maxLines);
      kept[maxLines - 1] = kept[maxLines - 1].slice(0, maxChars - 1) + '…';
      return kept;
    }
    return lines.map((l) => (l.length > maxChars ? l.slice(0, maxChars - 1) + '…' : l));
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function renderDemandChart(sim) {
    const mount = document.getElementById('demand-chart-mount');
    const tooltip = document.getElementById('demand-tooltip');
    const W = 980, H = 330;
    const pad = { top: 20, right: 24, bottom: 38, left: 68 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxY = Math.max(
      ...sim.weeks.map((d) => Math.max(d.p90, d.installedRaw, d.placeable, d.productive))
    ) * 1.08;

    const xOf = (i) => pad.left + (i / (sim.weeks.length - 1)) * plotW;
    const yOf = (v) => pad.top + plotH - (v / Math.max(1, maxY)) * plotH;

    const pathOf = (key) =>
      sim.weeks.map((d, i) => `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(d[key]).toFixed(1)}`).join(' ');

    // P10-P90 polygon
    const upper = sim.weeks.map((d, i) => `${xOf(i).toFixed(1)},${yOf(d.p90).toFixed(1)}`).join(' ');
    const lower = [...sim.weeks].reverse().map((d, revI) => {
      const i = sim.weeks.length - 1 - revI;
      return `${xOf(i).toFixed(1)},${yOf(d.p10).toFixed(1)}`;
    }).join(' ');

    // Y gridlines
    const yTicks = 5;
    let gridSvg = '';
    for (let t = 0; t <= yTicks; t++) {
      const val = (maxY / yTicks) * t;
      const y = yOf(val);
      gridSvg += `
        <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3,4" />
        <text x="${pad.left - 10}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="11" font-family="var(--font-mono)">${(val / 1000).toFixed(0)}k</text>
      `;
    }

    // X quarter ticks (every 13 weeks)
    let xSvg = '';
    const qLabels = ['2026 Q1', '2026 Q2', '2026 Q3', '2026 Q4', '2027 Q1', '2027 Q2', '2027 Q3', '2027 Q4', 'End'];
    for (let q = 0; q <= 8; q++) {
      const idx = Math.min(103, q * 13);
      const x = xOf(idx);
      xSvg += `
        <line x1="${x.toFixed(1)}" y1="${pad.top}" x2="${x.toFixed(1)}" y2="${H - pad.bottom}" stroke="var(--border)" stroke-opacity="0.45" />
        <text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="var(--text-muted)" font-size="11" font-family="var(--font-mono)">${qLabels[q]}</text>
      `;
    }

    mount.innerHTML = `
      <svg id="demand-svg" class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="24-month demand versus supply and occupancy chart">
        ${gridSvg}
        ${xSvg}
        <polygon points="${upper} ${lower}" fill="var(--series-demand-band)" />
        <path d="${pathOf('installedRaw')}" fill="none" stroke="var(--series-supply)" stroke-width="2" stroke-dasharray="6,4" />
        <path d="${pathOf('placeable')}" fill="none" stroke="var(--series-placeable)" stroke-width="2.5" stroke-dasharray="2,3" stroke-linecap="round" />
        <path d="${pathOf('p50')}" fill="none" stroke="var(--series-demand)" stroke-width="2.5" />
        <path d="${pathOf('productive')}" fill="none" stroke="var(--series-occupancy)" stroke-width="2.5" stroke-dasharray="10,4" />
        <line id="demand-crosshair" x1="0" y1="${pad.top}" x2="0" y2="${H - pad.bottom}" stroke="var(--text-muted)" stroke-width="1" stroke-dasharray="3,3" opacity="0" />
        <rect id="demand-hover-layer" x="${pad.left}" y="${pad.top}" width="${plotW}" height="${plotH}" fill="transparent" />
      </svg>
    `;

    const svg = document.getElementById('demand-svg');
    const hoverLayer = document.getElementById('demand-hover-layer');
    const crosshair = document.getElementById('demand-crosshair');

    hoverLayer.addEventListener('mousemove', (ev) => {
      const rect = svg.getBoundingClientRect();
      const relX = ((ev.clientX - rect.left) / rect.width) * W;
      const clamped = Math.max(pad.left, Math.min(W - pad.right, relX));
      const idx = Math.round(((clamped - pad.left) / plotW) * (sim.weeks.length - 1));
      const d = sim.weeks[idx];
      if (!d) return;

      const cx = xOf(idx);
      crosshair.setAttribute('x1', cx.toFixed(1));
      crosshair.setAttribute('x2', cx.toFixed(1));
      crosshair.setAttribute('opacity', '1');

      tooltip.innerHTML = `
        <div class="tooltip-title">${d.label} (${state.selectedFamily})</div>
        <div class="tooltip-row"><span>P90 / P50 / P10:</span><span>${fmtInt(d.p90)} / ${fmtInt(d.p50)} / ${fmtInt(d.p10)}</span></div>
        <div class="tooltip-row"><span style="color:var(--series-supply)">Installed Raw:</span><span>${fmtInt(d.installedRaw)}</span></div>
        <div class="tooltip-row"><span style="color:var(--series-placeable)">Placeable (Qual):</span><span>${fmtInt(d.placeable)}</span></div>
        <div class="tooltip-row"><span style="color:var(--series-occupancy)">Productive Live:</span><span>${fmtInt(d.productive)}</span></div>
      `;
      const leftPx = Math.min(rect.width - 230, Math.max(10, ev.clientX - rect.left + 14));
      tooltip.style.left = `${leftPx}px`;
      tooltip.style.top = '12px';
      tooltip.classList.add('visible');
      tooltip.setAttribute('aria-hidden', 'false');
    });

    hoverLayer.addEventListener('mouseleave', () => {
      crosshair.setAttribute('opacity', '0');
      tooltip.classList.remove('visible');
      tooltip.setAttribute('aria-hidden', 'true');
    });
  }

  function renderNonAccelChart(sim) {
    const mount = document.getElementById('non-accel-chart-mount');
    const maxVal = Math.max(...sim.nonAccel.map((d) => d.monthlyUsdM)) * 1.15;
    const W = 380, rowH = 54, H = sim.nonAccel.length * rowH + 12;

    const rows = sim.nonAccel.map((d, i) => {
      const y = i * rowH + 8;
      const barW = Math.max(8, (d.monthlyUsdM / maxVal) * (W - 24));
      const share = ((d.monthlyUsdM / sim.nonAccelTotalM) * 100).toFixed(0);
      return `
        <text x="4" y="${y + 13}" fill="var(--text)" font-size="12" font-weight="600">${escapeHtml(d.name)}</text>
        <text x="${W - 4}" y="${y + 13}" text-anchor="end" fill="var(--text-secondary)" font-size="12" font-family="var(--font-mono)">$${d.monthlyUsdM.toFixed(1)}M/mo (${share}%)</text>
        <rect x="4" y="${y + 22}" width="${W - 8}" height="14" rx="4" fill="var(--surface-elevated)" />
        <rect x="4" y="${y + 22}" width="${barW.toFixed(1)}" height="14" rx="4" fill="${d.color}" />
      `;
    }).join('');

    mount.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Non-accelerator monthly cost drivers">${rows}</svg>`;
    document.getElementById('non-accel-summary').textContent =
      `Total other spend: $${sim.nonAccelTotalM.toFixed(1)}M/mo · ${sim.kpis.nonAccelSharePct}% of total cluster cost`;
  }

  function renderHeatmap(sim) {
    const mount = document.getElementById('heatmap-mount');
    const cols = 12;
    const rows = sim.teams.length;
    const labelW = 132, cellW = 30, cellH = 30, gap = 3;
    const W = labelW + cols * (cellW + gap) + 10;
    const H = 26 + rows * (cellH + gap) + 12;

    const monthLabels = ['M1','M2','M3','M4','M5','M6','M7','M8','M9','M10','M11','M12'];
    let svg = monthLabels.map((m, c) =>
      `<text x="${labelW + c * (cellW + gap) + cellW / 2}" y="16" text-anchor="middle" fill="var(--text-muted)" font-size="10" font-family="var(--font-mono)">${m}</text>`
    ).join('');

    sim.teams.forEach((t, r) => {
      const y = 26 + r * (cellH + gap);
      const shortName = t.name.length > 18 ? t.name.slice(0, 17) + '…' : t.name;
      svg += `<text x="${labelW - 8}" y="${y + 19}" text-anchor="end" fill="var(--text-secondary)" font-size="11">${escapeHtml(shortName)}</text>`;
      t.months.forEach((pct, c) => {
        const x = labelW + c * (cellW + gap);
        const isLow = pct < 60;
        const step = isLow ? 0 : pct < 75 ? 1 : pct < 86 ? 2 : 3;
        const fill = cssVar(`--heat-${step}`);
        const txt = isLow ? cssVar('--heat-low-text') : cssVar(`--heat-${step}-text`);
        const stroke = isLow ? cssVar('--error-ink') : 'none';
        const strokeW = isLow ? 1.5 : 0;

        svg += `
          <rect x="${x}" y="${y}" width="${cellW}" height="${cellH}" rx="4" fill="${fill}" stroke="${stroke}" stroke-width="${strokeW}">
            <title>${escapeHtml(t.name)} · ${monthLabels[c]}: ${pct}% productive${isLow ? ' (low)' : ''}</title>
          </rect>
          <text x="${x + cellW / 2}" y="${y + 19}" text-anchor="middle" fill="${txt}" font-size="10" font-weight="700" font-family="var(--font-mono)">${pct}</text>
        `;
      });
    });

    mount.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="12-month team utilization heatmap">${svg}</svg>`;
  }

  function renderReadinessGantt(sim) {
    const mount = document.getElementById('readiness-gantt-mount');
    const quarters = ['26-Q1', '26-Q2', '26-Q3', '26-Q4', '27-Q1', '27-Q2', '27-Q3', '27-Q4'];
    const tracks = ['Power', 'Cooling', 'Fabric', 'Standby'];
    // labelW holds two columns: the tranche title and site (x 8 to about 335) and the
    // track names, right-aligned at labelW - 8.
    const W = 980, labelW = 400, qW = (W - labelW - 20) / 8;
    const blockH = 56, H = 34 + sim.tranches.length * blockH + 16;

    const statusColor = (v) => v === 2 ? 'var(--status-ok)' : v === 1 ? 'var(--status-warn)' : 'var(--status-bad)';
    const statusText = (v) => v === 2 ? 'READY' : v === 1 ? 'IN PROG' : 'BLOCKED';

    let svg = quarters.map((q, idx) =>
      `<text x="${labelW + idx * qW + qW / 2}" y="20" text-anchor="middle" fill="var(--text-muted)" font-size="11" font-family="var(--font-mono)">${q}</text>`
    ).join('');

    sim.tranches.forEach((tr, r) => {
      const y0 = 34 + r * blockH;
      const fullTitle = `${tr.id} · ${tr.name}`;
      const titleLines = wrapWords(fullTitle, 40, 2);
      const titleY = titleLines.length > 1 ? [y0 + 13, y0 + 27] : [y0 + 16];
      const siteY = titleLines.length > 1 ? y0 + 43 : y0 + 34;
      svg += `
        <line x1="0" y1="${y0 - 4}" x2="${W}" y2="${y0 - 4}" stroke="var(--border)" />
        <text fill="var(--text)" font-size="12" font-weight="700"><title>${escapeHtml(fullTitle)}</title>${titleLines.map((l, i) =>
          `<tspan x="8" y="${titleY[i]}">${escapeHtml(l)}</tspan>`).join('')}</text>
        <text x="8" y="${siteY}" fill="${tr.fabricQualified ? 'var(--text-muted)' : 'var(--status-bad)'}" font-size="10.5" font-family="var(--font-mono)">
          ${escapeHtml(tr.site)} · ${tr.fabricQualified ? 'Fabric Qualified' : 'UNQUALIFIED FABRIC'}
        </text>
      `;
      const series = [tr.powerQ, tr.coolingQ, tr.fabricQ, tr.standbyQ];
      series.forEach((arr, tIdx) => {
        const ty = y0 + 2 + tIdx * 12;
        svg += `<text x="${labelW - 8}" y="${ty + 9}" text-anchor="end" fill="var(--text-muted)" font-size="9.5" font-family="var(--font-mono)">${tracks[tIdx]}</text>`;
        arr.forEach((val, qIdx) => {
          const x = labelW + qIdx * qW + 3;
          svg += `
            <rect x="${x.toFixed(1)}" y="${ty}" width="${(qW - 6).toFixed(1)}" height="9" rx="2" fill="${statusColor(val)}" opacity="0.88">
              <title>${escapeHtml(tr.id)} ${tracks[tIdx]} (${quarters[qIdx]}): ${statusText(val)}</title>
            </rect>
          `;
        });
      });
    });

    mount.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Physical readiness calendar matrix">${svg}</svg>`;
  }

  function renderErrorTree(sim) {
    const mount = document.getElementById('error-tree-mount');
    const W = 940, H = 290;
    const tree = sim.errorTree;

    let svg = '';
    // Root node
    const rootX = 20, rootY = 112, rootW = 195, rootH = 66;
    svg += `
      <rect x="${rootX}" y="${rootY}" width="${rootW}" height="${rootH}" rx="8" fill="var(--surface-elevated)" stroke="var(--brand-teal)" stroke-width="2" />
      <text x="${rootX + 12}" y="${rootY + 24}" fill="var(--text-muted)" font-size="11" font-weight="700">TOTAL 24-MO CFE VARIANCE</text>
      <text x="${rootX + 12}" y="${rootY + 48}" fill="var(--text)" font-size="18" font-weight="700" font-family="var(--font-mono)">$${tree.totalM.toFixed(1)}M</text>
    `;

    const branchY = [24, 118, 212];
    const leafY = [8, 52, 102, 146, 196, 240];
    const branchColors = ['var(--series-demand)', 'var(--series-placeable)', 'var(--series-occupancy)'];

    tree.branches.forEach((b, bi) => {
      const bx = 295, by = branchY[bi], bw = 225, bh = 54;
      const pct = ((b.usdM / Math.max(0.1, tree.totalM)) * 100).toFixed(0);
      svg += `
        <path d="M ${rootX + rootW} ${rootY + rootH / 2} C ${rootX + rootW + 40} ${rootY + rootH / 2}, ${bx - 40} ${by + bh / 2}, ${bx} ${by + bh / 2}" fill="none" stroke="${branchColors[bi]}" stroke-width="2" />
        <rect x="${bx}" y="${by}" width="${bw}" height="${bh}" rx="8" fill="var(--surface-elevated)" stroke="${branchColors[bi]}" stroke-width="1.6" />
        <text x="${bx + 12}" y="${by + 21}" fill="var(--text)" font-size="12" font-weight="700">${b.name}</text>
        <text x="${bx + 12}" y="${by + 41}" fill="${branchColors[bi]}" font-size="13" font-weight="700" font-family="var(--font-mono)">$${b.usdM.toFixed(1)}M (${pct}%)</text>
      `;

      b.leaves.forEach((lf, li) => {
        const lx = 610, ly = leafY[bi * 2 + li], lw = 310, lh = 36;
        const lPct = ((lf.usdM / Math.max(0.1, tree.totalM)) * 100).toFixed(0);
        svg += `
          <path d="M ${bx + bw} ${by + bh / 2} C ${bx + bw + 35} ${by + bh / 2}, ${lx - 35} ${ly + lh / 2}, ${lx} ${ly + lh / 2}" fill="none" stroke="var(--border-strong)" stroke-width="1.5" />
          <rect x="${lx}" y="${ly}" width="${lw}" height="${lh}" rx="6" fill="var(--surface)" stroke="var(--border-strong)" />
          <text x="${lx + 10}" y="${ly + 22}" fill="var(--text-secondary)" font-size="11.5">${lf.name}</text>
          <text x="${lx + lw - 10}" y="${ly + 22}" text-anchor="end" fill="var(--text)" font-size="12" font-weight="700" font-family="var(--font-mono)">$${lf.usdM.toFixed(1)}M (${lPct}%)</text>
        `;
      });
    });

    mount.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Forecast-error attribution tree">${svg}</svg>`;
  }

  function renderLineageDAG() {
    const mount = document.getElementById('lineage-dag-mount');
    const W = 870, H = 300;
    const nodeMap = Object.fromEntries(LINEAGE_NODES.map((n) => [n.id, n]));
    const selected = nodeMap[state.selectedLineageId] || LINEAGE_NODES[0];

    let edgesSvg = LINEAGE_EDGES.map(([fromId, toId]) => {
      const a = nodeMap[fromId], b = nodeMap[toId];
      const x1 = a.x + a.w, y1 = a.y + a.h / 2;
      const x2 = b.x, y2 = b.y + b.h / 2;
      const active = toId === selected.id || fromId === selected.id;
      return `
        <path d="M ${x1} ${y1} C ${(x1 + x2) / 2} ${y1}, ${(x1 + x2) / 2} ${y2}, ${x2} ${y2}"
          fill="none"
          stroke="${active ? 'var(--brand-teal)' : 'var(--border-strong)'}"
          stroke-width="${active ? 2.6 : 1.5}"
          marker-end="url(#dag-arrow)" />
      `;
    }).join('');

    let nodesSvg = LINEAGE_NODES.map((n) => {
      const isSel = n.id === selected.id;
      const isUp = selected.upstream.includes(n.id);
      const stroke = isSel ? 'var(--brand-teal)' : isUp ? 'var(--series-demand)' : 'var(--border-strong)';
      return `
        <g class="dag-node ${isSel ? 'selected' : ''}" data-node-id="${n.id}" tabindex="0" role="button" aria-label="Inspect ${n.stage}: ${n.label}">
          <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="10" fill="var(--surface-elevated)" stroke="${stroke}" stroke-width="${isSel ? 2.8 : 1.5}" />
          <text x="${n.x + 12}" y="${n.y + 20}" fill="var(--brand-teal-strong)" font-size="10.5" font-weight="700" font-family="var(--font-mono)">${n.stage}</text>
          <text fill="var(--text)" font-size="11.5" font-weight="700">${wrapWords(n.label, 20, 2).map((l, i) =>
            `<tspan x="${n.x + 12}" y="${n.y + 38 + i * 14}">${escapeHtml(l)}</tspan>`).join('')}</text>
          <text x="${n.x + 12}" y="${n.y + 70}" fill="var(--text-muted)" font-size="9.5" font-family="var(--font-mono)">${n.id}</text>
        </g>
      `;
    }).join('');

    mount.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Interactive computation lineage DAG">
        <defs>
          <marker id="dag-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--brand-teal)" />
          </marker>
        </defs>
        ${edgesSvg}
        ${nodesSvg}
      </svg>
    `;

    mount.querySelectorAll('.dag-node').forEach((el) => {
      const selectNode = () => {
        state.selectedLineageId = el.getAttribute('data-node-id');
        renderLineageDAG();
        renderLineageInspector();
      };
      el.addEventListener('click', selectNode);
      el.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          selectNode();
        }
      });
    });
  }

  function renderLineageInspector() {
    const panel = document.getElementById('lineage-detail-panel');
    const node = LINEAGE_NODES.find((n) => n.id === state.selectedLineageId) || LINEAGE_NODES[0];
    const upstreamHtml = node.upstream.length
      ? node.upstream.map((id) => `<span class="status-pill status-info mono">${id}</span>`).join(' ')
      : `<span class="status-pill status-ok">Root Source</span>`;

    panel.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.45rem;">
        <strong style="font-size:0.95rem;">${node.stage} — ${node.label}</strong>
        <span class="mono" style="font-size:0.74rem; color:var(--brand-teal-strong);">${node.id}</span>
      </div>
      <div style="font-size:0.78rem; color:var(--text-secondary); margin-bottom:0.5rem;">
        <strong>Upstream Node IDs:</strong> ${upstreamHtml}
      </div>
      <div style="font-size:0.76rem; color:var(--text-muted); margin-bottom:0.25rem;">
        <strong>Formula (${node.formulaLang}):</strong>
      </div>
      <pre class="formula-box">${escapeHtml(node.formula)}</pre>
      <div style="font-size:0.76rem; color:var(--text-secondary); margin-top:0.5rem;">
        <strong>Dated Parameters (${FABRIC_DATE}):</strong> ${escapeHtml(node.params)}
      </div>
    `;
  }

  function renderRegretChart(sim) {
    const mount = document.getElementById('regret-chart-mount');
    const W = 540, H = 205;
    const pad = { top: 20, right: 16, bottom: 38, left: 48 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxY = Math.max(...sim.regretStrategies.map((r) => r.totalRegretM)) * 1.18;
    const groupW = plotW / sim.regretStrategies.length;
    const barW = Math.min(34, groupW * 0.28);

    let svg = '';
    for (let t = 0; t <= 4; t++) {
      const val = (maxY / 4) * t;
      const y = pad.top + plotH - (val / maxY) * plotH;
      svg += `
        <line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3,4" />
        <text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="10.5" font-family="var(--font-mono)">$${val.toFixed(0)}M</text>
      `;
    }

    sim.regretStrategies.forEach((st, i) => {
      const cx = pad.left + i * groupW + groupW / 2;
      const hOver = (st.overbuildM / maxY) * plotH;
      const hShort = (st.shortageM / maxY) * plotH;
      const hTot = (st.totalRegretM / maxY) * plotH;

      const yOver = pad.top + plotH - hOver;
      const yShort = pad.top + plotH - hShort;
      const yTot = pad.top + plotH - hTot;

      svg += `
        <rect x="${(cx - barW * 1.15).toFixed(1)}" y="${yOver.toFixed(1)}" width="${barW.toFixed(1)}" height="${hOver.toFixed(1)}" rx="3" fill="var(--series-supply)">
          <title>${st.label} Overbuild Regret: $${st.overbuildM}M</title>
        </rect>
        <rect x="${(cx + barW * 0.15).toFixed(1)}" y="${yShort.toFixed(1)}" width="${barW.toFixed(1)}" height="${hShort.toFixed(1)}" rx="3" fill="var(--series-danger)">
          <title>${st.label} Shortage Regret: $${st.shortageM}M</title>
        </rect>
        <circle cx="${cx.toFixed(1)}" cy="${yTot.toFixed(1)}" r="4.5" fill="var(--brand-teal-strong)" />
        <text x="${cx.toFixed(1)}" y="${(yTot - 8).toFixed(1)}" text-anchor="middle" fill="var(--text)" font-size="10.5" font-weight="700" font-family="var(--font-mono)">$${st.totalRegretM}M</text>
        <text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="var(--text-secondary)" font-size="10.5">${st.label.split(' ')[0]} ${st.fixedPct}%</text>
      `;
    });

    mount.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Counterfactual regret replay bar chart">${svg}</svg>
      <div class="chart-legend" style="margin-top:0.35rem;">
        <span class="legend-item"><span class="legend-swatch band" style="background:var(--series-supply)"></span>Overbuild Regret ($M)</span>
        <span class="legend-item"><span class="legend-swatch band" style="background:var(--series-danger)"></span>Shortage Regret ($M)</span>
        <span class="legend-item"><span class="legend-swatch" style="background:var(--brand-teal-strong)"></span>Total Regret Marker ($M)</span>
      </div>
    `;
  }

  /* =========================================================================
   * 7. Natural-Language Scenario Red-Teamer (Deterministic Parser)
   * ========================================================================= */
  function parseAndRunRedTeam(promptText) {
    const text = (promptText || '').trim();
    if (!text) return null;
    const lower = text.toLowerCase();

    const parsedShocks = {
      inference_surge: /infer|agentic|traffic|token|surge|40%|2x|3x/.test(lower),
      vendor_slip: /slip|delay|quarter|nvidia|gb200|tranche|100mw/.test(lower),
      standby_power: /power|standby|substation|energiz|120\s*d/.test(lower),
      quota_hoarding: /hoard|stale|idle|side-?trade/.test(lower),
      checkpoint_expansion: /checkpoint|storage|retention|nvme|2\.5x/.test(lower),
      safety_pause: /safety|pause|release\s*gate|freeze/.test(lower)
    };

    // Extract numeric hints for explanation
    const daysMatch = lower.match(/(\d+)\s*(?:day|days|d\b)/);
    const mwMatch = lower.match(/(\d+)\s*mw/);
    const pctMatches = [...lower.matchAll(/(\d+)\s*%/g)].map((m) => Number(m[1]));
    const slipDays = daysMatch ? Number(daysMatch[1]) : (parsedShocks.vendor_slip ? 90 : 0);
    const mwAffected = mwMatch ? Number(mwMatch[1]) : (parsedShocks.standby_power || parsedShocks.vendor_slip ? 100 : 0);

    const compareMixes = pctMatches.length >= 2 && /fixed|compare|mix/.test(lower)
      ? [Math.min(95, Math.max(40, pctMatches[0])), Math.min(95, Math.max(40, pctMatches[1]))]
      : null;

    const stressed = computeSimulation(parsedShocks, compareMixes ? compareMixes[0] : state.fixedMixPct);
    const baseline = computeSimulation({
      inference_surge: false, vendor_slip: false, standby_power: false,
      quota_hoarding: false, checkpoint_expansion: false, safety_pause: false
    }, state.fixedMixPct);

    const cfeDeltaM = +(stressed.kpis.cfeUsdM - baseline.kpis.cfeUsdM).toFixed(1);
    const placeableDelta = stressed.kpis.placeable - baseline.kpis.placeable;
    const terminableList = stressed.tranches.filter((t) => t.terminable);
    const recoverableM = +terminableList.reduce((a, b) => a + b.recoverableM, 0).toFixed(1);

    let mixComparisonNote = '';
    if (compareMixes) {
      const m1 = computeSimulation(parsedShocks, compareMixes[0]).regretStrategies[3];
      const m2 = computeSimulation(parsedShocks, compareMixes[1]).regretStrategies[3];
      const winner = m1.totalRegretM <= m2.totalRegretM ? `${compareMixes[0]}% Fixed` : `${compareMixes[1]}% Fixed`;
      mixComparisonNote = `Mix Comparison: ${compareMixes[0]}% Fixed yields $${m1.totalRegretM}M regret vs. ${compareMixes[1]}% Fixed at $${m2.totalRegretM}M regret → ${winner} dominates by $${Math.abs(m1.totalRegretM - m2.totalRegretM).toFixed(1)}M.`;
    }

    const activeNames = SHOCK_DEFS.filter((d) => parsedShocks[d.id]).map((d) => d.short);
    const cureTranche = SCENARIO.tranches.find((t) => t.id === proposalByEffect('cure_notice').trancheId) || SCENARIO.tranches[0];
    const recommendations = [];
    if (slipDays > cureTranche.cureDays) {
      recommendations.push(`Trigger cure-period default notice (${slipDays}d slip > ${cureTranche.cureDays}d cure window); $${recoverableM.toFixed(1)}M legally recoverable.`);
    } else if (parsedShocks.vendor_slip) {
      const pastWindow = terminableList.length;
      recommendations.push(`The stated ${slipDays}d vendor slip is under the ${cureTranche.cureDays}d cure window` + (pastWindow
        ? `, but ${pastWindow} tranche${pastWindow === 1 ? ' is' : 's are'} past the cure window in the stressed scenario; $${recoverableM.toFixed(1)}M legally recoverable.`
        : '; track delivery against the window.'));
    }
    if (parsedShocks.inference_surge) {
      recommendations.push('Reclaim stale-hold research slices and shift non-critical batch evals to spot/short-term reserve.');
    }
    if (parsedShocks.standby_power) {
      recommendations.push('Halt raw GPU drop-ship to unpowered standby site; re-route racks only to fabric-qualified power bays.');
    }
    if (parsedShocks.checkpoint_expansion) {
      recommendations.push('Enable async FP8 delta-checkpoint compaction to prevent Tier-1 NVMe training stalls.');
    }
    if (parsedShocks.quota_hoarding) {
      recommendations.push('Enforce 14-day automatic stale-hold reclamation with Internal Compute Credit awards.');
    }
    if (parsedShocks.safety_pause) {
      recommendations.push('Re-allocate paused production inference slices to Safety & Red-Teaming evaluation bursts.');
    }
    if (!recommendations.length) {
      recommendations.push('No severe shock keywords detected; baseline coherent-cluster margins remain within WAPE target.');
    }

    return {
      prompt: text,
      parsedShocks,
      activeNames,
      slipDays,
      mwAffected,
      cfeDeltaM,
      placeableDelta,
      stressedWape: stressed.kpis.wapePct,
      recoverableM,
      terminableCount: terminableList.length,
      mixComparisonNote,
      recommendations
    };
  }

  function renderRedTeamOutput() {
    const out = document.getElementById('redteam-output');
    const r = state.lastRedTeam;
    if (!r) {
      out.innerHTML = `<p style="margin:0; font-size:0.82rem; color:var(--text-muted);">Select a preset prompt above or enter your own stress-test question to run a deterministic coherent-cluster audit.</p>`;
      return;
    }

    const chips = r.activeNames.length
      ? r.activeNames.map((n) => `<span class="shock-chip">${escapeHtml(n)}</span>`).join(' ')
      : `<span class="shock-chip baseline">Baseline Only</span>`;

    out.innerHTML = `
      <div style="display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.5rem;">
        <strong style="font-size:0.88rem;">Stress-Test Verdict</strong>
        <button id="apply-redteam-shocks-btn" type="button" class="btn btn-sm btn-primary">Apply Parsed Shocks to Live Dashboard</button>
      </div>
      <div style="margin:0.45rem 0; font-size:0.78rem; color:var(--text-secondary);">
        <strong>Parsed Shocks:</strong> ${chips}
        ${r.mwAffected ? ` · <span class="mono">${r.mwAffected}MW scope</span>` : ''}
        ${r.slipDays ? ` · <span class="mono">${r.slipDays}d slip</span>` : ''}
      </div>
      <div class="redteam-grid">
        <div class="mini-stat">
          <div class="mini-stat-label">CFE Variance Delta</div>
          <div class="mini-stat-val" style="color:${r.cfeDeltaM > 0 ? 'var(--status-bad)' : 'var(--status-ok)'};">${r.cfeDeltaM >= 0 ? '+' : ''}$${r.cfeDeltaM.toFixed(1)}M</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">Placeable GPU Delta</div>
          <div class="mini-stat-val" style="color:${r.placeableDelta < 0 ? 'var(--status-bad)' : 'var(--status-ok)'};">${r.placeableDelta >= 0 ? '+' : ''}${fmtInt(r.placeableDelta)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">Stressed WAPE</div>
          <div class="mini-stat-val">${fmtErrPct(r.stressedWape)}</div>
        </div>
        <div class="mini-stat">
          <div class="mini-stat-label">Terminable Recovery</div>
          <div class="mini-stat-val" style="color:var(--brand-teal-strong);">$${r.recoverableM.toFixed(1)}M (${r.terminableCount})</div>
        </div>
      </div>
      ${r.mixComparisonNote ? `<div style="padding:0.55rem 0.7rem; border-radius:6px; background:var(--brand-teal-bg); color:var(--brand-teal-strong); font-size:0.78rem; margin-bottom:0.6rem; font-family:var(--font-mono);">${escapeHtml(r.mixComparisonNote)}</div>` : ''}
      <div style="font-size:0.8rem;">
        <strong>Recommended Governed Actions (Tool Guard):</strong>
        <ul style="margin:0.35rem 0 0 1.15rem; padding:0;">
          ${r.recommendations.map((rec) => `<li style="margin-bottom:0.25rem;">${escapeHtml(rec)}</li>`).join('')}
        </ul>
      </div>
    `;

    const applyBtn = document.getElementById('apply-redteam-shocks-btn');
    if (applyBtn) {
      applyBtn.addEventListener('click', () => {
        Object.keys(state.shocks).forEach((k) => {
          state.shocks[k] = Boolean(r.parsedShocks[k]);
        });
        appendAuditEntry('human-reviewer', 'APPLY_REDTEAM_SHOCKS', 'node_commitment', r.cfeDeltaM, r.activeNames.join(', ') || 'Baseline');
        renderAll();
      });
    }
  }

  /* =========================================================================
   * 8. Full View Renderers
   * ========================================================================= */
  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderAll() {
    const sim = computeSimulation();

    // Update header & tab badges
    const activeShockDefs = SHOCK_DEFS.filter((d) => state.shocks[d.id]);
    const shocksBar = document.getElementById('active-shocks-bar');
    if (activeShockDefs.length === 0) {
      shocksBar.innerHTML = `<span class="shock-chip baseline">Baseline · 0 shocks active</span>`;
    } else {
      shocksBar.innerHTML = activeShockDefs
        .map((d) => `<span class="shock-chip">${escapeHtml(d.short)}</span>`)
        .join('');
    }

    const pendingCount = BASE_PROPOSALS.filter((p) => (state.proposalDecisions[p.id] || 'PENDING') === 'PENDING').length;
    const terminableCount = sim.tranches.filter((t) => t.terminable).length;
    document.getElementById('badge-proposals').textContent = String(pendingCount);
    document.getElementById('badge-terminable').textContent = String(terminableCount);
    document.getElementById('badge-audit').textContent = String(state.auditLog.length);
    document.getElementById('badge-shocks').textContent = String(activeShockDefs.length);
    document.getElementById('badge-shocks').classList.toggle('alert', activeShockDefs.length > 0);

    // --- Overview tab: KPI strip ---
    const placeablePct = ((sim.kpis.placeable / Math.max(1, sim.kpis.installedRaw)) * 100).toFixed(1);
    const productivePct = ((sim.kpis.productive / Math.max(1, sim.kpis.placeable)) * 100).toFixed(1);
    document.getElementById('kpi-strip').innerHTML = `
      <div class="kpi-card">
        <span class="kpi-label">Productive in use</span>
        <span class="kpi-value">${fmtInt(sim.kpis.productive)}</span>
        <span class="kpi-sub ${Number(placeablePct) < 82 ? 'warn' : 'good'}">of ${fmtInt(sim.kpis.placeable)} placeable, of ${fmtInt(sim.kpis.installedRaw)} installed · ${placeablePct}% qualified · ${productivePct}% goodput</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Forecast error (WAPE)</span>
        <span class="kpi-value">${fmtErrPct(sim.kpis.wapePct)}</span>
        <span class="kpi-sub ${sim.kpis.wapePct === null ? 'warn' : sim.kpis.wapePct > 11 ? 'bad' : sim.kpis.wapePct > 8 ? 'warn' : 'good'}">Target 8.0% or less · 104 weeks</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Signed bias</span>
        <span class="kpi-value">${sim.kpis.signedBiasPct > 0 ? '+' : ''}${fmtErrPct(sim.kpis.signedBiasPct)}</span>
        <span class="kpi-sub ${sim.kpis.signedBiasPct === null || Math.abs(sim.kpis.signedBiasPct) > 5 ? 'warn' : 'good'}">${sim.kpis.signedBiasPct === null ? 'No actual hours to compare' : sim.kpis.signedBiasPct >= 0 ? 'Forecast is low' : 'Forecast is high'}</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Tracking signal</span>
        <span class="kpi-value">${sim.kpis.trackingSignal >= 0 ? '+' : ''}${sim.kpis.trackingSignal.toFixed(2)}</span>
        <span class="kpi-sub ${Math.abs(sim.kpis.trackingSignal) > 4 ? 'bad' : 'good'}">Safe range: -4.0 to +4.0</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Forecast error cost</span>
        <span class="kpi-value">$${sim.kpis.cfeUsdM.toFixed(1)}M</span>
        <span class="kpi-sub ${sim.kpis.cfeUsdM > 140 ? 'bad' : 'warn'}">24-month dollar variance</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Other costs share</span>
        <span class="kpi-value">${sim.kpis.nonAccelSharePct.toFixed(1)}%</span>
        <span class="kpi-sub">Storage, egress and host ($${sim.nonAccelTotalM.toFixed(1)}M/mo)</span>
      </div>
    `;
    const alertCount = sim.teams.reduce((n, tm) => n + (tm.staleHrs >= 2500 ? 1 : 0) + (tm.sideTrade ? 1 : 0), 0);
    const recoverableTotal = sim.tranches.reduce((a, b) => a + b.recoverableM, 0);
    const setText = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = val; };
    setText('decision-pending-count', String(pendingCount));
    setText('decision-terminable-count', String(terminableCount));
    setText('decision-alert-count', String(alertCount));
    setText('decision-recoverable', `$${recoverableTotal.toFixed(1)}M recoverable`);

    renderDemandChart(sim);
    renderNonAccelChart(sim);

    // 4-Family Table
    document.getElementById('family-table-body').innerHTML = sim.families.map((f) => `
      <tr>
        <td><strong>${escapeHtml(f.label)}</strong></td>
        <td class="num">${fmtInt(f.raw)}</td>
        <td class="num">${fmtInt(f.placeable)}</td>
        <td class="num">${fmtInt(f.productive)}</td>
        <td style="font-size:0.76rem; color:var(--text-secondary);">${escapeHtml(f.fabricSpec)}</td>
        <td class="num">${f.goodputPct.toFixed(1)}%</td>
        <td class="num">$${f.costUseful.toFixed(2)}</td>
        <td>
          <span class="status-pill ${f.qualified ? 'status-ok' : 'status-bad'}">
            ${f.qualified ? 'Qualified Fabric' : 'Unqualified Fabric'}
          </span>
        </td>
      </tr>
    `).join('');

    // --- Decisions tab: team allocation and reclamation ---
    document.getElementById('teams-table-body').innerHTML = sim.teams.map((t) => {
      const pct = (t.util * 100).toFixed(1);
      const healthCls = t.util < 0.72 || t.sideTrade ? 'status-bad' : t.util < 0.82 ? 'status-warn' : 'status-ok';
      const healthLbl = t.util < 0.72 ? 'Reclaimable' : t.sideTrade ? 'Audit Flag' : 'Healthy';
      return `
        <tr>
          <td><strong>${escapeHtml(t.name)}</strong></td>
          <td class="num">${fmtInt(t.quota)}</td>
          <td class="num">${fmtInt(t.liveUsed)}</td>
          <td class="num">${pct}%</td>
          <td class="num">${fmtInt(t.staleHrs)} h</td>
          <td>${t.sideTrade ? '<span class="status-pill status-bad">Off-Ledger</span>' : '<span class="status-pill status-ok">Clean</span>'}</td>
          <td><span class="status-pill ${healthCls}">${healthLbl}</span></td>
        </tr>
      `;
    }).join('');

    renderHeatmap(sim);

    // Alerts
    const alerts = [];
    sim.teams.forEach((t) => {
      if (t.staleHrs >= 2500) {
        alerts.push({
          severe: true,
          title: `Stale hold · ${t.name}`,
          metric: `${fmtInt(t.staleHrs)} idle GPU-hrs`,
          body: `Slices held over 14 days below 5% use. Eligible for reclamation credit.`
        });
      }
      if (t.sideTrade) {
        alerts.push({
          severe: false,
          title: `Off-ledger use · ${t.name}`,
          metric: 'Off-Ledger Transfer',
          body: `Jobs from another team are running in this team's slice, with no ledger update.`
        });
      }
    });
    document.getElementById('reclamation-alerts').innerHTML = alerts.length
      ? alerts.map((a) => `
          <div class="alert-item ${a.severe ? 'severe' : ''}">
            <div class="alert-title">
              <span>${escapeHtml(a.title)}</span>
              <span class="mono" style="color:${a.severe ? 'var(--status-bad)' : 'var(--status-warn)'};">${escapeHtml(a.metric)}</span>
            </div>
            <div style="color:var(--text-secondary);">${escapeHtml(a.body)}</div>
          </div>
        `).join('')
      : `<div class="alert-item" style="border-left-color:var(--status-ok);">All 6 teams are within stale-hold and ledger bounds.</div>`;

    // Credit Ledger
    document.getElementById('credit-ledger-body').innerHTML = sim.teams.map((t) => `
      <tr>
        <td>${escapeHtml(t.name)}</td>
        <td class="num">${fmtInt(t.creditsEarned)}</td>
        <td class="num">${fmtInt(t.creditsRedeemed)}</td>
        <td class="num"><strong>${fmtInt(t.balance)}</strong></td>
        <td><span class="status-pill ${t.tier.startsWith('Tier-1') ? 'status-ok' : 'status-info'}">${t.tier}</span></td>
      </tr>
    `).join('');

    // Governed Proposals
    document.getElementById('proposals-list').innerHTML = BASE_PROPOSALS.map((p) => {
      const dec = state.proposalDecisions[p.id] || 'PENDING';
      const pillCls = dec === 'APPROVED' ? 'status-ok' : dec === 'REJECTED' ? 'status-bad' : 'status-warn';
      return `
        <div class="proposal-card">
          <div class="proposal-top">
            <span class="proposal-title">${escapeHtml(p.id)} · ${escapeHtml(p.title)}</span>
            <span class="status-pill ${pillCls}">${dec}</span>
          </div>
          <div style="font-size:0.8rem; color:var(--text-secondary);">${escapeHtml(p.rationale)}</div>
          <div class="proposal-meta">
            <span>Scope: ${escapeHtml(p.team)}</span>
            <span>Est. Impact: $${p.impactUsdM.toFixed(1)}M</span>
            ${p.creditsAwarded ? `<span>Credits: +${p.creditsAwarded}</span>` : ''}
            <span>Lineage: ${escapeHtml(p.lineageNode)}</span>
          </div>
          <div class="proposal-actions">
            <span style="font-size:0.72rem; color:var(--text-muted);">${escapeHtml(p.policyGate)}</span>
            <div style="display:flex; gap:0.45rem;">
              <button type="button" class="btn btn-sm btn-approve" data-prop-action="APPROVED" data-prop-id="${escapeHtml(p.id)}" ${dec === 'APPROVED' ? 'disabled' : ''}>Approve</button>
              <button type="button" class="btn btn-sm btn-reject" data-prop-action="REJECTED" data-prop-id="${escapeHtml(p.id)}" ${dec === 'REJECTED' ? 'disabled' : ''}>Reject</button>
            </div>
          </div>
        </div>
      `;
    }).join('');

    document.querySelectorAll('[data-prop-action]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-prop-id');
        const action = btn.getAttribute('data-prop-action');
        const prop = BASE_PROPOSALS.find((x) => x.id === id);
        if (!prop) return;
        state.proposalDecisions[id] = action;
        appendAuditEntry('human-reviewer', `PROPOSAL_${action}`, id, action === 'APPROVED' ? prop.impactUsdM : 0, prop.title);
        renderAll();
      });
    });

    // --- Deliveries tab: tranche readiness and contract radar ---
    renderReadinessGantt(sim);

    const totalRecoverable = sim.tranches.reduce((a, b) => a + b.recoverableM, 0);
    document.getElementById('recoverable-total-pill').textContent = `Recoverable: $${totalRecoverable.toFixed(1)}M`;
    document.getElementById('contract-radar-body').innerHTML = sim.tranches.map((tr) => `
      <tr>
        <td><strong>${escapeHtml(tr.name)}</strong></td>
        <td>
          ${escapeHtml(tr.site)}
          ${tr.fabricQualified ? '' : ' <span class="status-pill status-bad">Unqualified Fabric</span>'}
        </td>
        <td class="num">${tr.mw} MW / ${fmtInt(tr.gpus)}</td>
        <td class="mono">${escapeHtml(tr.contractDate)}</td>
        <td class="num" style="color:${tr.slipDays > tr.cureDays ? 'var(--status-bad)' : 'var(--text)'};">${tr.slipDays} d</td>
        <td class="num">${tr.cureDays} d</td>
        <td>
          <span class="status-pill ${tr.terminable ? 'status-bad' : tr.slipDays > 30 ? 'status-warn' : 'status-ok'}">
            ${tr.terminable ? 'Legally Terminable' : tr.slipDays > 30 ? 'At Risk' : 'Within Cure'}
          </span>
        </td>
        <td class="num"><strong>${tr.recoverableM > 0 ? '$' + tr.recoverableM.toFixed(1) + 'M' : '—'}</strong></td>
      </tr>
    `).join('');

    renderErrorTree(sim);

    // --- Evidence tab: lineage and audit log ---
    renderLineageDAG();
    renderLineageInspector();

    document.getElementById('audit-log-body').innerHTML = [...state.auditLog].reverse().map((e) => `
      <tr>
        <td class="num">${e.seq}</td>
        <td class="mono">${e.timestamp}</td>
        <td class="mono">${escapeHtml(e.actor)}</td>
        <td><span class="status-pill ${e.action.includes('APPROVED') ? 'status-ok' : e.action.includes('REJECTED') ? 'status-bad' : 'status-info'}">${escapeHtml(e.action)}</span></td>
        <td class="mono">${escapeHtml(e.target)}</td>
        <td class="num">${e.impactUsdM ? '$' + e.impactUsdM.toFixed(1) + 'M' : '—'}</td>
        <td class="hash-cell" title="${e.prevHash}">${e.prevHash.slice(0, 12)}…</td>
        <td class="hash-cell" title="${e.entryHash}">${e.entryHash.slice(0, 16)}…</td>
      </tr>
    `).join('');

    // --- Scenarios tab: shocks, commitment slider and scenario test ---
    const shockGrid = document.getElementById('shock-switches-grid');
    if (shockGrid.children.length === SHOCK_DEFS.length) {
      SHOCK_DEFS.forEach((sh) => {
        const inp = shockGrid.querySelector(`[data-shock-id="${sh.id}"]`);
        if (inp) {
          inp.checked = Boolean(state.shocks[sh.id]);
          const card = inp.closest('.shock-card');
          if (card) card.classList.toggle('active', Boolean(state.shocks[sh.id]));
        }
      });
    } else {
    shockGrid.innerHTML = SHOCK_DEFS.map((sh) => {
      const checked = state.shocks[sh.id];
      return `
        <div class="shock-card ${checked ? 'active' : ''}">
          <div>
            <div class="shock-name">${escapeHtml(sh.name)}</div>
            <div class="shock-desc">${escapeHtml(sh.desc)}</div>
          </div>
          <label class="switch">
            <input type="checkbox" data-shock-id="${sh.id}" aria-label="${escapeHtml(sh.name)}" ${checked ? 'checked' : ''} />
            <span class="switch-slider"></span>
          </label>
        </div>
      `;
    }).join('');
    }

    document.querySelectorAll('[data-shock-id]').forEach((inp) => {
      if (inp.dataset.wired) return;
      inp.dataset.wired = '1';
      inp.addEventListener('change', () => {
        const id = inp.getAttribute('data-shock-id');
        state.shocks[id] = inp.checked;
        renderAll();
      });
    });

    document.getElementById('fixed-mix-value').textContent = `${state.fixedMixPct}% Fixed / ${100 - state.fixedMixPct}% Spot`;
    renderRegretChart(sim);

    const minRegret = Math.min(...sim.regretStrategies.map((r) => r.totalRegretM));
    document.getElementById('regret-table-body').innerHTML = sim.regretStrategies.map((r) => `
      <tr>
        <td>
          <strong>${escapeHtml(r.label)}</strong>
          ${r.totalRegretM === minRegret ? ' <span class="status-pill status-ok">Lowest Regret</span>' : ''}
        </td>
        <td class="num">${r.fixedPct}%</td>
        <td class="num">$${r.overbuildM.toFixed(1)}M</td>
        <td class="num">$${r.shortageM.toFixed(1)}M</td>
        <td class="num"><strong>$${r.totalRegretM.toFixed(1)}M</strong></td>
        <td class="num">${r.goodputPct.toFixed(1)}%</td>
      </tr>
    `).join('');

    renderRedTeamOutput();
  }

  /* =========================================================================
   * 9. Event Wiring, Theme Toggle & Tabs
   * ========================================================================= */
  function setActiveTab(tabId) {
    state.activeTab = tabId;
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      const isMatch = btn.getAttribute('data-tab') === tabId;
      btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
      btn.tabIndex = isMatch ? 0 : -1;
    });
    document.querySelectorAll('.tab-panel').forEach((panel) => {
      panel.hidden = panel.id !== `panel-${tabId}`;
    });
  }

  function syncThemeToggle() {
    const themeBtn = document.getElementById('theme-toggle');
    if (!themeBtn) return;
    themeBtn.setAttribute('aria-label', state.theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
    document.getElementById('theme-toggle-icon').textContent = state.theme === 'dark' ? '☀' : '☾';
    document.getElementById('theme-toggle-label').textContent = state.theme === 'dark' ? 'Light' : 'Dark';
  }

  function wireEvents() {
    // Theme toggle
    const themeBtn = document.getElementById('theme-toggle');
    syncThemeToggle();
    themeBtn.addEventListener('click', () => {
      state.theme = state.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', state.theme);
      try { localStorage.setItem('ledgerline-theme', state.theme); } catch (e) { /* storage unavailable */ }
      syncThemeToggle();
      renderAll();
    });

    // Tab navigation: arrow keys, Home and End; only the selected tab is in the Tab order
    setActiveTab(state.activeTab);
    const tabBtns = Array.from(document.querySelectorAll('.tab-btn'));
    tabBtns.forEach((btn, idx) => {
      btn.addEventListener('click', () => setActiveTab(btn.getAttribute('data-tab')));
      btn.addEventListener('keydown', (e) => {
        const moves = { ArrowRight: idx + 1, ArrowLeft: idx - 1, Home: 0, End: tabBtns.length - 1 };
        if (e.key in moves) {
          e.preventDefault();
          const next = tabBtns[(moves[e.key] + tabBtns.length) % tabBtns.length];
          next.focus();
          setActiveTab(next.getAttribute('data-tab'));
        }
      });
    });

    document.querySelectorAll('[data-goto-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const tabId = btn.getAttribute('data-goto-tab');
        setActiveTab(tabId);
        const tabBtn = document.getElementById(`tab-${tabId}`);
        if (tabBtn) tabBtn.focus();
        window.scrollTo(0, 0);
      });
    });

    // Family filter pills
    document.querySelectorAll('#family-filter-group .pill-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedFamily = btn.getAttribute('data-family');
        document.querySelectorAll('#family-filter-group .pill-btn').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        renderAll();
      });
    });

    // Reset proposals
    document.getElementById('reset-proposals-btn').addEventListener('click', () => {
      state.proposalDecisions = {};
      appendAuditEntry('human-reviewer', 'RESET_DECISIONS', 'all-proposals', 0, 'Reset proposal queue to pending');
      renderAll();
    });

    // Export audit log JSON
    document.getElementById('export-audit-btn').addEventListener('click', () => {
      const payload = {
        product: 'Ledgerline',
        organization: 'DIMAGGI AI',
        evidence_label: EVIDENCE_LABEL,
        fabric_assumptions_date: FABRIC_DATE,
        exported_utc: new Date().toISOString(),
        chain_algorithm: 'SHA-256(prev_hash || payload)',
        entries: state.auditLog
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `ledgerline-audit-log-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    });

    // Reset shocks
    document.getElementById('reset-shocks-btn').addEventListener('click', () => {
      Object.keys(state.shocks).forEach((k) => { state.shocks[k] = false; });
      state.fixedMixPct = 72;
      document.getElementById('fixed-mix-slider').value = '72';
      renderAll();
    });

    // Fixed-vs-Spot slider
    document.getElementById('fixed-mix-slider').addEventListener('input', (e) => {
      state.fixedMixPct = Number(e.target.value);
      renderAll();
    });

    // Red-Teamer form & presets
    const redteamForm = document.getElementById('redteam-form');
    const redteamInput = document.getElementById('redteam-input');

    const runPrompt = (promptStr) => {
      const res = parseAndRunRedTeam(promptStr);
      if (!res) return;
      state.lastRedTeam = res;
      appendAuditEntry('human-reviewer', 'REDTEAM_RUN', 'node_commitment', res.cfeDeltaM, promptStr.slice(0, 80));
      renderAll();
    };

    redteamForm.addEventListener('submit', (e) => {
      e.preventDefault();
      runPrompt(redteamInput.value);
    });

    document.querySelectorAll('[data-preset]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const prompt = btn.getAttribute('data-preset');
        redteamInput.value = prompt;
        runPrompt(prompt);
      });
    });
  }

  function init() {
    seedInitialAuditLog();
    wireEvents();
    // Run preset 1 in the scenario test so the Scenarios tab has a result on first open
    const defaultPreset = SCENARIO.redTeamPreset;
    document.getElementById('redteam-input').value = defaultPreset;
    state.lastRedTeam = parseAndRunRedTeam(defaultPreset);
    renderAll();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
