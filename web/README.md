# Ledgerline Interactive Web Product (`dimaggi.ai/ledgerline`)

**Evidence Label:** `SIMULATED · Synthetic 24-Month Frontier AI Org Model (Not Production Telemetry)`

Ledgerline is a zero-dependency static web product for coherent-cluster AI infrastructure capacity planning, fabric qualification, governed reclamation, slippage/termination tracking, and counterfactual regret replay.

## Highlights

- **Zero External CDN Dependencies:** Pure HTML5, CSS3, and vanilla ES2022 JavaScript with inline SVG charts, heatmaps, Gantt matrices, attribution trees, and clickable lineage DAGs.
- **Instant Offline & `file://` Execution:** Opens directly from disk (`index.html`) or any static web server with no build step or `npm install` required. When served over HTTP(S), it automatically checks `data/ledgerline_bundle.json` and falls back cleanly to its deterministic 104-week embedded simulation engine if the bundle is absent.
- **Coherent-Cluster Accounting:** Distinguishes installed raw accelerators from fabric-qualified placeable and productive cluster capacity across NVIDIA, TPU, Trainium, and AMD families, flagging unqualified fabrics explicitly.
- **Accessible & Brand-Compliant:** WCAG AA dark/light themes (`[data-theme="dark"]` default), skip-to-main-content link, keyboard-navigable tabs, colorblind-safe Okabe-Ito-inspired palette, and approved DIMAGGI star mark SVGs (`assets/shared-mark-dark.svg` / `assets/shared-mark-light.svg`).

## Views Included

1. **Demand-to-Delivery Command View:** 6-KPI strip (Installed / Placeable / Productive GPUs, WAPE, Signed Bias, Tracking Signal, CFE `$M`, Non-Accel Cost Attribution %), interactive 104-week P10/P50/P90 Demand vs. Supply Stack vs. Live Occupancy SVG chart, 4-family coherent-cluster table, and non-accelerator cost drivers.
2. **Multi-Team Allocation & Reclamation Board:** 6-team quota & utilization table, 12-month utilization SVG heatmap, stale-hold & side-trade alerts, Internal Compute Reclamation Credit Ledger, and one-click Approve / Reject workflow for Tool-Guarded agent proposals.
3. **Overbuild, Stranded-Asset & Slippage Radar:** 8-quarter Physical Readiness Calendar Matrix (Power, Cooling, Fabric, Standby Site), Contract Clause & Termination Radar (`Legally Terminable` tranches & recoverable `$M`), and Forecast-Error Attribution Tree.
4. **Lineage & Audit Inspector:** Clickable computation DAG (`Assumption -> Forecast -> Commitment -> Allocation -> Occupancy -> Agent Proposal`) with exact Python/SQL formulas and an append-only SHA-256 hash-chained audit log with client-side JSON export.
5. **Scenario Sandbox & Red-Teamer:** 6 real-world shock toggles, Fixed-vs-Spot commitment slider with live Counterfactual Regret Replay, and a deterministic Natural-Language Scenario Red-Teamer with 3 one-click presets.

## Local Preview

Open `index.html` directly in any modern browser, or serve locally over HTTP:

```bash
python3 -m http.server 8080 --directory web
# Open http://localhost:8080/
```

## Deploying to `dimaggi.ai/ledgerline`

### Option A: Static Hosting (Recommended)
Copy the contents of `web/` into the `/ledgerline/` path of your static hosting root (e.g., Firebase Hosting `public/ledgerline/`, Cloudflare Pages, or S3/CloudFront). Because all asset references (`styles.css`, `app.js`, `assets/shared-mark-*.svg`, `data/ledgerline_bundle.json`) are relative, it works under any subpath without configuration changes.

### Option B: Next.js / Angular Static Route or Iframe Embed
1. Place the `web/` folder inside your framework's static public directory (e.g., `public/ledgerline/` for Next.js or `src/assets/ledgerline/` for Angular).
2. Either serve `/ledgerline/index.html` directly via a rewrite rule, or embed it in a dedicated route shell:

```html
<iframe
  src="/ledgerline/index.html"
  title="DIMAGGI AI Ledgerline — Coherent-Cluster Capacity Ledger"
  style="width: 100%; height: 100vh; border: 0;"
  loading="eager"
></iframe>
```

## Verification

Check JavaScript syntax without installing packages:

```bash
node --check web/app.js
```
