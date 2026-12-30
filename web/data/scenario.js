/* Ledgerline demo scenario (SIMULATED). Scenario inputs for the dashboard; model coefficients stay in app.js.
 * Loaded as a plain script so the app also works from file://.
 * Shape is checked at startup by validateScenario() in app.js. */
window.LEDGERLINE_SCENARIO = {
  redTeamPreset: 'What breaks if our Q3 100MW tranche slips 90 days while agentic inference grows 40%?',

  demand: {
    startP50: 32500,
    endP50: 77000,
    growthExponent: 1.12,
    seasonalAmp: 0.035,
    baseInstalled: 36864,
    // weekVendorShock: week the step lands when the vendor-slip shock is on.
    supplySteps: [
      { week: 16, gpus: 6144 },
      { week: 32, weekVendorShock: 58, gpus: 8192 },
      { week: 52, weekVendorShock: 76, gpus: 8192 },
      { week: 78, gpus: 10240 }
    ]
  },

  families: [
    { id: 'NVIDIA', label: 'NVIDIA GB200 / B200 NVL72', raw: 24576, placeableRatio: 0.92, productiveRatio: 0.84,
      fabricSpec: 'NVLink 5 (1.8 TB/s) · 800G IB NDR/XDR (1:1) · 320 GB/s NVMe-Lustre', costPerUsefulHr: 4.18, qualified: true, weight: 0.43 },
    { id: 'TPU', label: 'TPU v6e / v5p Slices', raw: 16384, placeableRatio: 0.94, productiveRatio: 0.87,
      fabricSpec: '3D Torus ICI + OCS Optical Slices · Regional NVMe-GCS', costPerUsefulHr: 3.12, qualified: true, weight: 0.285 },
    { id: 'Trainium', label: 'AWS Trainium2 UltraClusters', raw: 10240, placeableRatio: 0.89, productiveRatio: 0.81,
      fabricSpec: 'NeuronLink v2 · EFAv3 3.2 Tbps/node · FSx Lustre', costPerUsefulHr: 2.74, qualified: true, weight: 0.178 },
    { id: 'AMD', label: 'AMD MI325X / MI355X Pods', raw: 6144, placeableRatio: 0.71, productiveRatio: 0.62,
      fabricSpec: 'Infinity Fabric · 400G RoCEv2 (2:1 oversubscribed · Tranche-D ECN pending)', costPerUsefulHr: 3.65, qualified: false, weight: 0.107 }
  ],

  teams: [
    { id: 'pretrain', name: 'Frontier Pre-Training', quota: 18432, util: 0.89, staleHrs: 420, sideTrade: false, creditsEarned: 1420, creditsRedeemed: 890 },
    { id: 'posttrain', name: 'Post-Training & RL', quota: 9216, util: 0.82, staleHrs: 1840, sideTrade: false, creditsEarned: 2180, creditsRedeemed: 640 },
    { id: 'inference', name: 'Production Inference', quota: 11264, util: 0.91, staleHrs: 190, sideTrade: false, creditsEarned: 960, creditsRedeemed: 910 },
    { id: 'agentic', name: 'Agentic Coding & Tools', quota: 5120, util: 0.78, staleHrs: 2950, sideTrade: true, creditsEarned: 740, creditsRedeemed: 310 },
    { id: 'multimodal', name: 'Multimodal Research', quota: 4608, util: 0.66, staleHrs: 4820, sideTrade: true, creditsEarned: 1890, creditsRedeemed: 220 },
    { id: 'safety', name: 'Safety & Red-Teaming', quota: 2560, util: 0.84, staleHrs: 310, sideTrade: false, creditsEarned: 1310, creditsRedeemed: 400 }
  ],

  // effect: reclaim | cure_notice | formalize_side_trade | quarantine | checkpoint_compaction (one each).
  proposals: [
    { id: 'PROP-2026-104', effect: 'reclaim', gpus: 1024, fromTeam: 'multimodal', toTeam: 'inference',
      title: 'Reclaim 1,024 stale-hold GPUs from Multimodal Research (>19d idle)', team: 'Multimodal Research → Production Inference',
      impactUsdM: 4.8, creditsAwarded: 640, lineageNode: 'node_proposal',
      policyGate: 'Tool Guard · QuotaReclaimPolicy v2.1 (Human Sign-Off Required)',
      rationale: '1,024 GPUs in Slice MM-04 recorded <4.2% SM occupancy over 19 consecutive days with no active checkpoint writer.' },
    { id: 'PROP-2026-109', effect: 'cure_notice', gpus: 0, fromTeam: null, toTeam: null, trancheId: 'TR-A1',
      title: 'Issue Cure-Period Default Notice on Vendor-A Q3 100MW Tranche', team: 'Capacity Procurement · Legal & SRE',
      impactUsdM: 18.6, creditsAwarded: 0, lineageNode: 'node_commitment',
      policyGate: 'Tool Guard · ContractClauseRadar v1.4 (Human Sign-Off Required)',
      rationale: 'Liquid-cooled delivery slipped 74 days past contractual cure window (60d); triggers penalty & termination option.' },
    { id: 'PROP-2026-112', effect: 'formalize_side_trade', gpus: 512, fromTeam: 'agentic', toTeam: 'posttrain',
      title: 'Formalize Off-Ledger Side-Trade between Agentic Coding & Post-Training', team: 'Agentic Coding & Tools ↔ Post-Training & RL',
      impactUsdM: 2.3, creditsAwarded: 380, lineageNode: 'node_allocation',
      policyGate: 'Tool Guard · ShadowTransferDetector v1.2 (Human Sign-Off Required)',
      rationale: 'Detected 512 GPU-slice transfer executed outside Ledgerline quota table; re-recording restores WAPE attribution.' },
    { id: 'PROP-2026-118', effect: 'quarantine', gpus: 1782, fromTeam: null, toTeam: null,
      title: 'Quarantine 1,782 Unqualified AMD RoCEv2 GPUs from Frontier Training Pool', team: 'Fabric Qualification · NetOps',
      impactUsdM: 3.9, creditsAwarded: 210, lineageNode: 'node_assumption',
      policyGate: 'Tool Guard · CoherentClusterGate v3.0 (Human Sign-Off Required)',
      rationale: 'Tranche-D 2:1 RoCEv2 oversubscription fails AllReduce p99 tail-latency threshold; route only to single-node inference.' },
    { id: 'PROP-2026-121', effect: 'checkpoint_compaction', gpus: 0, fromTeam: null, toTeam: null,
      title: 'Activate Tiered Checkpoint Compaction to Cut Tier-1 NVMe Spillover', team: 'Storage SRE · Pre-Training',
      impactUsdM: 5.4, creditsAwarded: 490, lineageNode: 'node_occupancy',
      policyGate: 'Tool Guard · StorageGuard v1.8 (Human Sign-Off Required)',
      rationale: 'Async FP8 delta-checkpointing reduces Tier-1 NVMe occupancy by 38% without increasing recovery RPO.' }
  ],

  // Q arrays: 8 quarters, 0 = not ready, 1 = partial, 2 = ready. *Standby arrays apply under the standby-power shock.
  tranches: [
    { id: 'TR-A1', name: 'Vendor-A · Q3 100MW Liquid-Cooled (GB200 NVL72)', site: 'US-West-02 · 800G IB', mw: 100, gpus: 8192,
      contractDate: '2026-09-15', slipDays: 74, slipDaysVendorShock: 182, cureDays: 60, recoverableBaseM: 18.6,
      powerQ: [1, 1, 1, 2, 2, 2, 2, 2], coolingQ: [0, 1, 1, 1, 2, 2, 2, 2], fabricQ: [0, 0, 1, 1, 2, 2, 2, 2],
      standbyQ: [1, 1, 2, 2, 2, 2, 2, 2], standbyQStandbyShock: [0, 0, 0, 1, 1, 1, 2, 2], fabricQualified: true },
    { id: 'TR-B2', name: 'Vendor-B · TPU v6e Optical Slice Expansion', site: 'US-Central-01 · ICI+OCS', mw: 64, gpus: 8192,
      contractDate: '2026-11-01', slipDays: 12, slipDaysVendorShock: 48, cureDays: 45, recoverableBaseM: 9.4,
      powerQ: [2, 2, 2, 2, 2, 2, 2, 2], coolingQ: [1, 2, 2, 2, 2, 2, 2, 2], fabricQ: [1, 1, 2, 2, 2, 2, 2, 2],
      standbyQ: [1, 2, 2, 2, 2, 2, 2, 2], fabricQualified: true },
    { id: 'TR-C3', name: 'Standby-Site-East · 100MW Substation & Switchyard', site: 'US-East-04 · Dual-Feed', mw: 100, gpus: 6144,
      contractDate: '2026-10-01', slipDays: 38, slipDaysStandbyShock: 126, cureDays: 60, recoverableBaseM: 14.2, standbySite: true,
      powerQ: [1, 1, 2, 2, 2, 2, 2, 2], powerQStandbyShock: [0, 0, 1, 1, 1, 2, 2, 2], coolingQ: [1, 1, 1, 2, 2, 2, 2, 2],
      fabricQ: [0, 1, 1, 2, 2, 2, 2, 2], standbyQ: [1, 1, 1, 2, 2, 2, 2, 2], standbyQStandbyShock: [0, 0, 0, 0, 1, 1, 2, 2], fabricQualified: true },
    { id: 'TR-D4', name: 'Vendor-D · MI355X RoCEv2 Pod (2:1 Oversubscribed)', site: 'EU-North-01 · 400G RoCE', mw: 42, gpus: 4096,
      contractDate: '2027-01-15', slipDays: 68, slipDaysVendorShock: 92, cureDays: 45, recoverableBaseM: 11.8,
      powerQ: [1, 2, 2, 2, 2, 2, 2, 2], coolingQ: [1, 1, 2, 2, 2, 2, 2, 2], fabricQ: [0, 0, 0, 1, 1, 1, 1, 1],
      standbyQ: [1, 1, 2, 2, 2, 2, 2, 2], fabricQualified: false },
    { id: 'TR-E5', name: 'Vendor-C · Trainium2 UltraCluster Reserve', site: 'US-West-03 · EFAv3', mw: 55, gpus: 6144,
      contractDate: '2027-03-01', slipDays: 14, slipDaysVendorShock: 14, cureDays: 45, recoverableBaseM: 7.5,
      powerQ: [2, 2, 2, 2, 2, 2, 2, 2], coolingQ: [2, 2, 2, 2, 2, 2, 2, 2], fabricQ: [1, 2, 2, 2, 2, 2, 2, 2],
      standbyQ: [2, 2, 2, 2, 2, 2, 2, 2], fabricQualified: true }
  ],

  nonAccel: [
    { id: 'tier1', name: 'Tier-1 NVMe / Checkpoint', monthlyUsdM: 8.4 },
    { id: 'tier2', name: 'Tier-2 Object / Data Lake', monthlyUsdM: 4.2 },
    { id: 'egress', name: 'Cross-Region Egress', monthlyUsdM: 3.6 },
    { id: 'host', name: 'Host CPU, RAM & Control Plane', monthlyUsdM: 5.1 }
  ],

  shocks: [
    { id: 'inference_surge', name: '3x Inference Surge', short: '3x Inference',
      desc: 'Agentic reasoning & tool-use traffic triples inference demand from Week 38 onward, stressing KV-cache & egress.' },
    { id: 'vendor_slip', name: '2-Quarter Vendor Slip', short: '2Q Vendor Slip',
      desc: 'Primary GB200 NVL72 & liquid-cooled rack tranche slips 26 weeks, triggering contractual cure breaches.' },
    { id: 'standby_power', name: 'Delayed Standby Power', short: 'Standby Power Delay',
      desc: 'Substation interconnect & 100MW standby site energization slip 18 weeks, stranding delivered racks without fabric power.' },
    { id: 'quota_hoarding', name: 'Silent Quota Hoarding', short: 'Quota Hoarding',
      desc: 'Research groups park idle coherent slices (>14d stale holds) and run off-ledger side trades, cutting productive goodput.' },
    { id: 'checkpoint_expansion', name: 'Checkpoint Retention Expansion', short: 'Checkpoint Expansion',
      desc: 'Compliance & RLHF rollback policies expand Tier-1 NVMe checkpoint retention 2.5x, adding storage & stall overhead.' },
    { id: 'safety_pause', name: 'Safety Release Pause', short: 'Safety Pause',
      desc: '60-day frontier release gate pauses production rollout, shifting capacity to red-teaming while idling inference reservations.' }
  ]
};
