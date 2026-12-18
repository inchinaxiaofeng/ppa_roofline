# BachCore 85p (TSMC 12nm) — PPA Roofline Evaluation Report

> Process: **TSMC 12nm** | Clock: **1000 ps (1 GHz)** | FP Inflation: **1.52×** | SRAM LEF Fill Max: **53%**

## 1. Module Efficiency & Guardrail Summary

| Module | Archetype | Tier-0 $A_{\text{phys}}$ | Tier-1 $A_{\text{arch}}$ | DC $A_{\text{DC}}$ | FP Bound | $\eta_{\text{arch}}$ | $\eta_{\text{RTL}}$ | $\eta_{\text{total}}$ | WNS / Levels | Guardrail |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| **TS** | `scheduler` | 28.2k µm² | 41.3k µm² | 118.1k µm² | 179.5k µm² | 68.4% | **35.0%** | 23.9% | -310.0 ps / 49L | `OPTIMIZE_HIGH` |
| **DTE** | `dma` | 246.2k µm² | 724.7k µm² | 777.4k µm² | 1.18 mm² | 34.0% | **93.2%** | 31.7% | 0.0 ps / 24L | `ARCH_MISMATCH` |
| **RVCore** | `scalar_core` | 33.7k µm² | 47.9k µm² | 53.8k µm² | 81.8k µm² | 70.3% | **89.0%** | 62.6% | -692.4 ps / 36L | `PASS` |
| **VU** | `vector_dsa` | 446.0k µm² | 658.2k µm² | 1.01 mm² | 1.54 mm² | 67.8% | **65.1%** | 44.1% | -392.0 ps / 30L | `PASS` |
| **MU** | `matrix_dsa` | 34.62 mm² | 42.58 mm² | 44.87 mm² | 70.56 mm² | 81.3% | **94.9%** | 77.1% | — / — | `PASS` |
| &nbsp;&nbsp;↳ **MU (Logic-only)** | `non-SRAM` | 2.91 mm² | 5.38 mm² | 7.67 mm² | — | 54.1% | **70.1%** | **37.9%** | — | `OPTIMIZE_LOGIC` |
| *Cmem (ref)* | `memory_subsys` | 1.52 mm² | 2.31 mm² | 2.55 mm² | 3.88 mm² | 65.5% | **90.8%** | 59.5% | -32.8 ps / 24L | `ARCH_MISMATCH` |

## 2. Per-Module Roofline Breakdown

### TS — TS (Task Scheduler) (`u_ts`)
- **Guardrail**: `OPTIMIZE_HIGH` (`legal=True`) — eta_rtl=35.0% < 50% (>2x area bloat vs Tier-1 floor; high-ROI legal RTL optimization target)
- **Area Roofline**: $A_{\text{phys}}$ = 28.2k µm², $A_{\text{arch}}$ = 41.3k µm², $A_{\text{DC}}$ = 118.1k µm², $A_{\text{FP,bound}}$ = 179.5k µm² ($\eta_{\text{arch}}$ = 68.4%, $\eta_{\text{RTL}}$ = 35.0%, $\eta_{\text{total}}$ = 23.9%)
- **Throughput / BW Roofline**: Control-plane scheduler: 16 streams, 64 Task LUT, 5T trigger latency into DTE InCh.
- **Timing Ceiling**: $T_{\text{eff}}$ = 700 ps, $L_{\max}$ ≈ 23.3 levels, $f_{\max}$ = 0.76 GHz, Flags: SEVERE_WNS (-310.0 ps < -300 ps gate), DEEP_LOGIC_LEVELS (49 > safe 23.3)
- **Warnings**: SEVERE_WNS (-310.0 ps < -300 ps gate); DEEP_LOGIC_LEVELS (49 > safe 23.3)

### DTE — DTE (Data Transfer Engine) (`u_dte_dsa`)
- **Guardrail**: `ARCH_MISMATCH` (`legal=True`) — eta_arch=34.0% < 50% while eta_rtl=93.2% (RTL near microarch limit; architectural/storage-medium upgrade required)
- **Area Roofline**: $A_{\text{phys}}$ = 246.2k µm², $A_{\text{arch}}$ = 724.7k µm², $A_{\text{DC}}$ = 777.4k µm², $A_{\text{FP,bound}}$ = 1.18 mm² ($\eta_{\text{arch}}$ = 34.0%, $\eta_{\text{RTL}}$ = 93.2%, $\eta_{\text{total}}$ = 31.7%)
- **Throughput / BW Roofline**: Peak 256 B/T uni (512 B/T bi); Mmem wostd=32 -> 248.24 B/T, OutCh pbuf=32 -> 248.24 B/T, 4KB InCh TaskQ=2 -> Cmem 227.6 / Mmem 146.3 B/T.
- **Timing Ceiling**: $T_{\text{eff}}$ = 700 ps, $L_{\max}$ ≈ 23.3 levels, $f_{\max}$ = 1.00 GHz, Flags: DEEP_LOGIC_LEVELS (24 > safe 23.3), SS600_WNS_ALERT (-500.0 ps)
- **Power Anchor**: **93.61 mW**
- **Warnings**: out_buf_depth=32 is 1 entry below ideal 33 (causes ~3% Mmem read BW loss: 248.24 vs 256 B/T); DEEP_LOGIC_LEVELS (24 > safe 23.3); SS600_WNS_ALERT (-500.0 ps)

  | DTE Operating Point | Effective BW (B/T) | Active Ceiling |
  |---|---:|---|
  | `mmem_wr_wostd32` | **248.24** | `wostd` |
  | `mmem_rd_pbuf32` | **248.24** | `outch_pbuf` |
  | `tx_credit_d24` | **157.54** | `tx_credit` |
  | `inch_taskq2_4kb_cmem` | **227.56** | `taskq_pipe` |
  | `inch_taskq2_4kb_mmem` | **146.29** | `taskq_pipe` |

### RVCore — RVCore (Scalar Control Core, per-core) (`u_dte/vu/mu_rv_core`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=89.0%, eta_arch=70.3%)
- **Area Roofline**: $A_{\text{phys}}$ = 33.7k µm², $A_{\text{arch}}$ = 47.9k µm², $A_{\text{DC}}$ = 53.8k µm², $A_{\text{FP,bound}}$ = 81.8k µm² ($\eta_{\text{arch}}$ = 70.3%, $\eta_{\text{RTL}}$ = 89.0%, $\eta_{\text{total}}$ = 62.6%)
- **Throughput / BW Roofline**: Single-thread DSAW dispatch (7KB pkt, 20 writes): ideal 286.7 B/T (25T), real FW w/o WB bypass 103.9 B/T (69T vs <= 28T for 256 B/T).
- **Timing Ceiling**: $T_{\text{eff}}$ = 400 ps, $L_{\max}$ ≈ 13.3 levels, $f_{\max}$ = 0.59 GHz, Flags: SEVERE_WNS (-692.4 ps < -300 ps gate), DEEP_LOGIC_LEVELS (36 > safe 13.3), IO_BOUNDARY_CLIFF (IO=500 ps leaves T_eff=400 ps)
- **Warnings**: SEVERE_WNS (-692.4 ps < -300 ps gate); DEEP_LOGIC_LEVELS (36 > safe 13.3); IO_BOUNDARY_CLIFF (IO=500 ps leaves T_eff=400 ps)

### VU — VU (Vector Unit DSA) (`u_vu_dsa`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=65.1%, eta_arch=67.8%)
- **Area Roofline**: $A_{\text{phys}}$ = 446.0k µm², $A_{\text{arch}}$ = 658.2k µm², $A_{\text{DC}}$ = 1.01 mm², $A_{\text{FP,bound}}$ = 1.54 mm² ($\eta_{\text{arch}}$ = 67.8%, $\eta_{\text{RTL}}$ = 65.1%, $\eta_{\text{total}}$ = 44.1%)
- **Throughput / BW Roofline**: Peak 32 GOPS (FP32) / 64 GOPS (BF16) vs 128 GB/s Cmem uni-BW (256 GB/s bi) -> AI_ridge = 0.25–0.50 Ops/Byte.
- **Timing Ceiling**: $T_{\text{eff}}$ = 700 ps, $L_{\max}$ ≈ 23.3 levels, $f_{\max}$ = 0.72 GHz, Flags: SEVERE_WNS (-392.0 ps < -300 ps gate), DEEP_LOGIC_LEVELS (30 > safe 23.3), VU_6T_UNCONVERGED (9T convergence adds +35% area)
- **Warnings**: SEVERE_WNS (-392.0 ps < -300 ps gate); DEEP_LOGIC_LEVELS (30 > safe 23.3); VU_6T_UNCONVERGED (9T convergence adds +35% area)

### MU — MU + Mmem (Matrix Unit & Matrix Memory) (`u_mu_mm_top`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=94.9%, eta_arch=81.3%)
- **Area Roofline**: $A_{\text{phys}}$ = 34.62 mm², $A_{\text{arch}}$ = 42.58 mm², $A_{\text{DC}}$ = 44.87 mm², $A_{\text{FP,bound}}$ = 70.56 mm² ($\eta_{\text{arch}}$ = 81.3%, $\eta_{\text{RTL}}$ = 94.9%, $\eta_{\text{total}}$ = 77.1%)
- **Throughput / BW Roofline**: Batch=1 GEMV exact Ridge Point (100% util) across W16A16 (8 TFLOPS), W8A8 (16 TOPS), W4A8 (32 TOPS) @ 8 TB/s Mmem; Cmem min-tile ratio 0.50T rd / 0.50T wr.
- **Timing Ceiling**: $T_{\text{eff}}$ = 700 ps, $L_{\max}$ ≈ 23.3 levels, Flags: none
- **Warnings**: Non-SRAM logic efficiency is low (eta_logic_total=37.9%, eta_logic_rtl=70.1%); DW_fifo accounts for ~42% of HAPPA logic

  | Precision Mode | Weight (B) | MAC/T | Peak TOPS | Req BW (B/T) | Mmem BW (B/T) | Batch=1 Util |
  |---|---:|---:|---:|---:|---:|---:|
  | **W16A16** | 2.0 | 4,096 | 8.19 | 8192 | 8192 | **100.0%** |
  | **W8A8** | 1.0 | 8,192 | 16.38 | 8192 | 8192 | **100.0%** |
  | **W4A8** | 0.5 | 16,384 | 32.77 | 8192 | 8192 | **100.0%** |

### Cmem — Cmem (Core Memory, validation ref) (`u_cmem_top`)
- **Guardrail**: `ARCH_MISMATCH` (`legal=True`) — FF storage array exceeds SRAM physical floor by 18.3x (>= 5.0x threshold; replace FF array with SRAM)
- **Area Roofline**: $A_{\text{phys}}$ = 1.52 mm², $A_{\text{arch}}$ = 2.31 mm², $A_{\text{DC}}$ = 2.55 mm², $A_{\text{FP,bound}}$ = 3.88 mm² ($\eta_{\text{arch}}$ = 65.5%, $\eta_{\text{RTL}}$ = 90.8%, $\eta_{\text{total}}$ = 59.5%)
- **Throughput / BW Roofline**: Memory subsystem ref: 1 MiB Data SRAM + 32 KiB Scale array; FF scale array is 18.3x SRAM physical floor.
- **Timing Ceiling**: $T_{\text{eff}}$ = 700 ps, $L_{\max}$ ≈ 23.3 levels, $f_{\max}$ = 0.97 GHz, Flags: MINOR_WNS (-32.8 ps), DEEP_LOGIC_LEVELS (24 > safe 23.3)
- **Warnings**: MINOR_WNS (-32.8 ps); DEEP_LOGIC_LEVELS (24 > safe 23.3)

## 3. Benchmark & Upgrade Scenario Verification

| Scenario | Target | Area $\Delta$ | $\eta_{\text{total}}$ (Before → After) | $\eta_{\text{RTL}}$ (Before → After) | Status | Guardrail Verdict |
|---|---|---:|---|---|---|---|
| `dte_hack_1205` (Dec 5 DTE ShareBuf Hack (tree-v3 + HAPPA)) | **DTE** | -41.0% | 31.7% → **53.7%** | 93.2% → **142.6%** | `CHEAT_ALERT` | in_buf_depth=8 < latency-hiding floor 24 (23 + n_rv_writes=1); out_buf_depth=11 < Mmem read-hiding floor 33 (R_mem=30 + 3); channel_buf_depths=[28, 18, 11, 11, 8] contains channels [18, 11, 11, 8] below Little's Law floor 24 (single-channel full-rate traffic will stall); eta_rtl=142.6% > 100% (DC area breaks below Tier-1 microarch floor A_arch) |
| `ts_opt_1205` (Dec 5 TS Legal Optimization (tree-v3 + Yosys/DC)) | **TS** | -40.0% | 23.9% → **39.8%** | 35.0% → **58.3%** | `PASS` | Legal implementation within Tier-1 guardrail (eta_rtl=58.3%, eta_arch=68.4%) |
| `dte_sram_upgrade` (Dec 17 DTE FF->SRAM Payload Buffer Upgrade) | **DTE** | -62.0% | 31.7% → **83.5%** | 93.2% → **93.4%** | `PASS` | Legal implementation within Tier-1 guardrail (eta_rtl=93.4%, eta_arch=89.3%) |
