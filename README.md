# BachCore PPA Roofline Model & Calculator

TSMC 12nm calibrated **PPA (Power, Performance, Area) Roofline** framework, zero-dependency Python 3 CLI calculator, and anti-cheating benchmark guardrail verifier for **BachCore 85p** (`TS`, `DTE`, `RVCore`, `VU`, `MU`, plus `Cmem` validation reference).

![BachCore PPA Roofline](./bach_core_roofline.svg)

## Overview

`ppa_roofline.py` evaluates hardware modules from a parameterized JSON specification (`bach_core_85p.json`) across four dimensions:

1. **4-Tier Area Bounds & Efficiency**
   - Tier-0 Physical Floor $A_{\text{phys}}$, Tier-1 Locked Microarchitecture Floor $A_{\text{arch}}$, Synthesis Actual $A_{\text{DC}}$, and Floorplan Lower Bound $A_{\text{FP,bound}}$.
   - Decomposes efficiency into $\eta_{\text{arch}} = A_{\text{phys}} / A_{\text{arch}}$, $\eta_{\text{RTL}} = A_{\text{arch}} / A_{\text{DC}}$, and $\eta_{\text{total}} = A_{\text{phys}} / A_{\text{DC}}$.
2. **Throughput & Bandwidth Rooflines**
   - **TS (`scheduler`)**: 16-stream / 64-entry Task LUT control-plane scheduler & trigger latency.
   - **DTE (`dma`)**: Exact 6-ceiling bandwidth roofline (port peak, TaskQ pipeline, write outstanding, OutCh payload buffer, TX credit, RVCore dispatch) and Little's Law buffer floors.
   - **RVCore (`scalar_core`)**: Single-thread DSAW dispatch bandwidth ceiling with/without WB bypass.
   - **VU (`vector_dsa`)**: FP32/BF16 compute vs. Cmem bandwidth ridge point ($AI_{\text{ridge}}$).
   - **MU (`matrix_dsa`)**: Batch=1 LLM decode GEMV ridge match across `W16A16` / `W8A8` / `W4A8` against 8 TB/s Mmem, plus non-SRAM logic efficiency tracking.
   - **Cmem (`memory_subsys`, ref)**: Validation reference highlighting FF-array vs. SRAM medium mismatch.
   - **Generic (`generic`)**: JSON-driven fallback evaluator for arbitrary future modules.
3. **Timing & Frequency Ceilings**
   - Splits **R2R** internal paths (1000 ps default vs. 700 ps with 300 ps signoff margin comparison) from **IO / boundary** paths (`io_t_eff_ps`, `io_wns_ps`), resolves `vt_tiers` (`SVT` 30 ps / `LVT` 24 ps / `ULVT` 20 ps), and flags `R2R_vs_BOUNDARY_GAP`, `DEEP_LOGIC_LEVELS`, `SEVERE_WNS`, and `IO_BOUNDARY_CLIFF`.
4. **Anti-Cheating Guardrails**
   - Classifies implementations into `PASS`, `OPTIMIZE_HIGH`, `ARCH_MISMATCH`, or `CHEAT_ALERT` (e.g., breaking Tier-1 floor $\eta_{\text{RTL}} > 100\%$ or shrinking buffers below Little's Law / state invariants).

## Quickstart

Requires Python 3.8+ (standard library only, no external dependencies).

```bash
# Print full Markdown PPA Roofline report (with all regression scenarios)
python3 ppa_roofline.py --check-scenario all

# Generate Markdown report + standalone SVG chart
python3 ppa_roofline.py --check-scenario all \
  --format md --output bach_core_roofline_report.md \
  --svg bach_core_roofline.svg

# Generate structured JSON report
python3 ppa_roofline.py --check-scenario all \
  --format json --output bach_core_roofline_report.json

# Filter specific modules
python3 ppa_roofline.py --module TS --module DTE

# Evaluate a candidate DC synthesis run via override (module:area_um2[:wns_ps[:logic_levels]])
python3 ppa_roofline.py --module TS --dc-override TS:46520:-180:22

# Run unit tests
python3 -m unittest discover -v
```

## Web Dashboard

An interactive, zero-external-dependency Silicon EDA Web Dashboard (`web/index.html` + `web_server.py`) runs completely offline using Python 3 stdlib (`ThreadingHTTPServer`) and pure HTML5/CSS3/ES6+ SVG charts:

```bash
# Start local Python API server (http://127.0.0.1:8765) and open in browser
python3 web_server.py --open

# Custom bind address / port / config
python3 web_server.py --host 127.0.0.1 --port 8765 --config bach_core_85p.json

# Regenerate static bootstrap JSON (for static hosting / GitHub Pages without web_server.py)
python3 web_server.py --write-static-bootstrap
```

### 5 Interactive Views

1. **全核总览 (Overview)**: Core KPIs, interactive PPA efficiency SVG (`η_total` / `η_RTL` / `η_arch` with 100% anti-cheat wall), 4-Tier Area Ladder (`Log` / `Normalized` toggle), and clickable Module Scorecard.
2. **模块深剖 (Module Deep-Dive)**: Per-module telemetry cards + dedicated interactive visuals:
   - **DTE**: 6-ceiling bandwidth roofline curve (512B–32KB) with live sliders (`Cmem/Mmem`, `n_rv_writes`, `taskq_in`, `wostd`, `outch_pbuf`, `tx_credit d`, `InCh buf depth`) and real-time `CHEAT_ALERT` Little's Law guardrail banner.
   - **MU**: Log-log Compute-vs-Mmem Roofline (`W16A16 / W8A8 / W4A8` Batch=1 exact ridge @ 8 TB/s) + SRAM vs non-SRAM Logic (`37.9%`) breakdown.
   - **VU**: Log-log Compute-vs-Cmem Roofline (`128 GB/s`, `AI_ridge = 0.25–0.50`) with LLM kernel markers (`VecADD`, `RMSNorm`, `SwiGLU`, `Softmax`, `TopK`) + 6T SS vs 9T TT comparison.
   - **TS**: State FF (`15.3 kb`) + base comb (`26.1k`) + same-cycle contention (`16.5k`) vs. DC bloat (`60.3k`) + R2R (`-100 ps`) vs. boundary (`-310 ps`) timing gauge.
   - **Plain-Chinese Term Guide & Step-by-Step Derivations**: 4-Tier glossary cards, `?` tooltips, expandable `📐 点开看具体怎么算的` calculation drawer across all modules/sandbox/custom builder, and live VT / 300ps margin toggles.
   - **RVCore**: Interactive IO boundary timing cliff (`-65 ps -> -692 ps`) + live DSAW dispatch ceiling calculator.
   - **Cmem**: Visual comparison of `32 KiB` FF scale array (`1.055 mm²`, `18.3×` SRAM floor) vs `1 MiB` Data SRAM (`1.26 mm²`).
3. **防作弊体检台 (Guardrail & What-If Sandbox)**: One-click regression scenario cards (`dte_hack_1205`, `ts_opt_1205`, `dte_sram_upgrade`) and live DC candidate evaluator with invariant overrides.
4. **自定义模块 (Custom Module Builder)**: Pre-loaded JSON templates (`Generic Control/Buffer`, `Generic Compute Engine`, `Generic DMA`) with live JSON evaluation.
5. **12nm 工艺基元 (Tech Constants)**: Searchable TSMC 12nm calibrated parameter table and calibration sources.

### Local REST API Endpoints

| Method & Path | Description |
|---|---|
| `GET /api/health` | Server health & loaded module/scenario inventory |
| `GET /api/bootstrap` | Full config, `evaluate_all()` report, scenarios, and metadata |
| `POST /api/evaluate` | Baseline vs candidate evaluation with DC/spec/guardrail overrides & deltas |
| `POST /api/dte-sweep` | Exact 6-ceiling DTE bandwidth sweep (512B–32KB) & Little's Law `cheat_alert` check |
| `POST /api/custom-module` | Evaluate arbitrary user-supplied module JSON against `tech_lib` |
| `GET /api/export/md` | Live Markdown report (`text/markdown`) |
| `GET /api/export/svg` | Live SVG summary chart (`image/svg+xml`) |
| `GET /data/config.json`, `/data/report.json` | Raw config and evaluated JSON report |

## Repository Layout

| File | Description |
|---|---|
| `ppa_roofline.py` | Zero-dependency Python 3 library & CLI calculator (area, BW/throughput, timing, guardrails, MD/JSON/SVG renderers) |
| `web_server.py` | Zero-dependency Python 3 stdlib HTTP & JSON API server (`ThreadingHTTPServer`) + static bootstrap generator |
| `web/` | Pure HTML5/CSS3/ES6+ interactive dashboard (`index.html`, `styles.css`, `app.js`, `static_bootstrap.json`) |
| `bach_core_85p.json` | TSMC 12nm calibrated technology library, 6 module specs/actuals, and 3 benchmark/upgrade scenarios |
| `test_ppa_roofline.py` | Unit test suite covering calibration, exact DTE/MU rooflines, generic modules, and guardrail scenarios |
| `test_web_server.py` | HTTP API & static asset unit test suite for `web_server.py` |
| `BachCore_PPA_Roofline理论模型.md` | Full theoretical derivation, physics calibration notes, and methodology documentation |
| `bach_core_roofline_report.md` | Generated Markdown evaluation report for BachCore 85p |
| `bach_core_roofline_report.json` | Generated JSON evaluation report for BachCore 85p |
| `bach_core_roofline.svg` | Generated standalone SVG efficiency & anti-cheat guardrail chart |
