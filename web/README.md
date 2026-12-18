# Ledgerline Interactive Web Product (`dimaggi.ai/ledgerline`)

**Evidence label:** the header badge on every view reads `SIMULATED · Synthetic data, not production`. The audit-log JSON export carries the full label, `SIMULATED · Synthetic 24-Month Frontier AI Org Model (Not Production Telemetry)`.

Ledgerline is a zero-dependency static web product for coherent-cluster AI infrastructure capacity planning, fabric qualification, governed reclamation, slippage/termination tracking, and counterfactual regret replay.

## Highlights

- **No external dependencies:** Plain HTML, CSS and vanilla JavaScript with inline SVG charts and no inline scripts. Fonts (Inter, IBM Plex Mono) are bundled under `assets/fonts/` with their OFL licenses (see `assets/fonts/README.md`); nothing loads from a CDN.
- **Runs offline and from `file://`:** Open `index.html` from disk or any static web server. There is no build step and no `npm install`.
- **One scenario file:** The scenario inputs (demand curve, accelerator families, teams, proposals, tranches, cost drivers and shocks) are in `data/scenario.js`, loaded as a plain script. Model coefficients stay in `app.js`. At startup `app.js` checks the type of each scenario field, the links between records and the quarter arrays; if a check fails, the page shows the error instead of the dashboard.
- **Coherent-cluster accounting:** Separates installed raw accelerators from fabric-qualified placeable and productive capacity across NVIDIA, TPU, Trainium and AMD families, and flags unqualified fabrics.
- **Accessible, in DIMAGGI style:** Light and dark themes (the first visit follows the system setting; the choice is saved), a skip-to-main-content link, tabs that work with the arrow keys, Home and End, and DIMAGGI logos in `assets/dimaggi-*.svg`.

## Views

1. **Overview:** what needs a decision (pending proposals, contracts past their cure window, team alerts), a 6-KPI strip, the 104-week P10/P50/P90 demand chart against installed, placeable and productive capacity, capacity by accelerator family, and other monthly costs.
2. **Decisions:** Approve / Reject for agent proposals (each decision goes to the audit log), stale-hold and side-trade alerts, team use with a monthly heatmap, and reclamation credits.
3. **Deliveries:** contracts at risk (slip against cure windows, recoverable `$M`), delivery readiness by quarter (power, cooling, fabric, standby), and a signed breakdown of costs against plan from the Python engine.
4. **Evidence:** a clickable calculation graph with the formula and inputs of each step, and the SHA-256 hash-chained audit log with JSON export.
5. **Scenarios:** 6 shock switches, the fixed-versus-spot commitment slider with regret replay, and a scenario test in words with 3 presets. It runs in the browser.

## Data

`data/scenario.js` sets `window.LEDGERLINE_SCENARIO`. Edit that file to change the scenario. The Python CLI can still write `data/ledgerline_bundle.json` with `export-web-data`; the web page does not read it, so a deployment can leave it out.

### Reading the two cost views

**Overview** estimates the absolute error in the interactive browser scenario. It values the absolute difference between actual and forecast accelerator counts at $3.55 per accelerator-hour for 168 hours each week. This illustrative rate stays fixed.

**Deliveries → Cost variance against plan** shows the separate, simulated Python study. The six switches select one of 64 precomputed runs. Each uses the default inputs, a balanced strategy, seed 42 and a 104-week horizon. Changing the browser scenario, accelerator filter or commitment slider does not rerun the engine. The six supported causes and the unexplained residual sum to the signed cost variance in integer cents. Bars diverge from zero and scale to the largest absolute contribution in that run. The asymmetric forecast error cost shown below weights underestimates and overestimates differently. It is excluded from that sum.

`data/attribution.js` holds the versioned engine results, loaded locally as `window.LEDGERLINE_ATTRIBUTION`. The model ID hashes the top-level Python modules in `src/ledgerline`, including the defaults. The pin in `index.html` covers the compact JSON of the entire study. The viewer checks this digest, run settings, exact preset list, cause set and cent reconciliation before displaying a case. A missing or mismatched study shows “Attribution unavailable” while the browser scenario remains usable. The digest detects deployment mismatches. It cannot authenticate a publisher.

Regenerate the CLI study and the browser study together from the repository root whenever the engine changes. Commit the two files under `web/data/` and the updated pin in `web/index.html` together.

```bash
PYTHONPATH=src python3 -m ledgerline.cli export-web-data --out web/data/ledgerline_bundle.json
PYTHONPATH=src python3 web/export_attribution.py
```

## Local Preview

Open `index.html` directly in any modern browser, or serve locally over HTTP:

```bash
python3 -m http.server 8080 --directory web
# Open http://localhost:8080/
```

## Deploying to `dimaggi.ai/ledgerline`

### Option A: Static Hosting (Recommended)
Copy the contents of `web/` into the `/ledgerline/` path of your static hosting root (e.g., Firebase Hosting `public/ledgerline/`, Cloudflare Pages, or S3/CloudFront). Because all asset references (`styles.css`, `theme-init.js`, `app.js`, `data/scenario.js`, `attribution.js`, `data/attribution.js`, `assets/dimaggi-*.svg`, `assets/fonts/*`) are relative, it works under any subpath without configuration changes.

### Option B: Next.js / Angular Static Route or Iframe Embed
1. Place the `web/` folder inside your framework's static public directory (e.g., `public/ledgerline/` for Next.js or `src/assets/ledgerline/` for Angular).
2. Either serve `/ledgerline/index.html` directly via a rewrite rule, or embed it in a dedicated route shell:

```html
<iframe
  src="/ledgerline/index.html"
  title="Ledgerline · DIMAGGI AI"
  style="width: 100%; height: 100vh; border: 0;"
  loading="eager"
></iframe>
```

## Verification

Check JavaScript syntax without installing packages:

```bash
node --check web/app.js
node --check web/data/scenario.js
node --check web/attribution.js
node --check web/data/attribution.js
```

From the repository root, reproduce all 64 runs without writing and check the displayed amounts, missing data, negative values and zero totals. The Python test suite also compares the CLI study and checks Figure 3 label extents when Matplotlib is installed.

```bash
PYTHONPATH=src python3 web/export_attribution.py --check
node tests/test_web_attribution.cjs
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_web_attribution.py' -v
```
