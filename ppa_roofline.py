#!/usr/bin/env python3
"""BachCore PPA Roofline Template & Calculator (TSMC 12nm calibrated).

Zero-dependency Python 3 CLI and importable library implementing:
  - Multi-formula min/max PPA Roofline evaluators for 6 module archetypes
    (scheduler, dma, scalar_core, vector_dsa, matrix_dsa, memory_subsys)
    plus a generic fallback for any future JSON-specified module.
  - 4-tier area bounds (A_phys, A_arch, A_dc, A_fp_bound) and efficiency
    metrics (eta_arch, eta_rtl, eta_total).
  - Exact throughput/bandwidth rooflines (DTE 6-ceiling min, VU AI_ridge,
    MU Batch=1 W16A16/W8A8/W4A8 ridge check, RVCore single-thread dispatch).
  - Timing/frequency ceiling and bottleneck detection.
  - Benchmark anti-cheating guardrail verifier (PASS / OPTIMIZE_HIGH /
    ARCH_MISMATCH / CHEAT_ALERT).
  - Markdown, JSON, and pure-stdlib SVG report generation.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "bach_core_85p.json"


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class AreaResult:
    a_phys_um2: float
    a_arch_um2: float
    a_dc_um2: float
    a_sram_lef_um2: float
    a_fp_bound_um2: float
    a_fp_actual_um2: Optional[float]
    eta_arch: float
    eta_rtl: float
    eta_total: float
    breakdown: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ThroughputResult:
    summary: str
    ceilings: Dict[str, Any] = field(default_factory=dict)
    active_bottleneck: Optional[str] = None
    metrics: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TimingResult:
    clk_period_ps: float
    t_eff_ps: float
    l_max_safe: float
    wns_ps: Optional[float]
    logic_levels: Optional[int]
    tmin_actual_ps: Optional[float]
    tmin_ss_est_ps: Optional[float]
    f_max_ghz: Optional[float]
    bottleneck_flags: List[str] = field(default_factory=list)
    vt_tier: str = "SVT"
    effective_gate_delay_ps: float = 30.0
    use_signoff_margin: bool = False
    signoff_margin_ps: float = 0.0
    r2r_t_eff_ps: float = 1000.0
    r2r_l_max_safe: float = 33.33
    r2r_t_eff_with_margin_ps: float = 700.0
    r2r_l_max_with_margin: float = 23.33
    r2r_wns_ps: Optional[float] = None
    io_delay_ps: float = 0.0
    io_su_delay_ps: float = 0.0
    io_t_eff_ps: float = 1000.0
    io_l_max_safe: float = 33.33
    io_wns_ps: Optional[float] = None
    l_min_info: Optional[int] = None
    l_min_info_basis: str = ""
    t_wire_ss_ps: Optional[float] = None
    t_wire_tt_ps: Optional[float] = None
    sram_in_crit_path: bool = False
    sram_floor_ss_ps: float = 0.0
    sram_floor_tt_ps: float = 0.0
    t_min_phys_ss_ps: Optional[float] = None
    t_min_phys_tt_ps: Optional[float] = None
    f_max_phys_ghz: Optional[float] = None
    depth_bloat_ratio: Optional[float] = None
    t_r2r_actual_ps: Optional[float] = None
    eta_timing_r2r: Optional[float] = None
    phys_timing_note: str = ""


@dataclass
class GuardrailResult:
    status: str  # PASS | OPTIMIZE_HIGH | ARCH_MISMATCH | CHEAT_ALERT
    is_legal: bool
    reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


@dataclass
class ModuleEvaluation:
    module_id: str
    name: str
    instance_name: str
    archetype: str
    is_reference: bool
    instance_count: int
    area: AreaResult
    throughput: ThroughputResult
    timing: TimingResult
    guardrail: GuardrailResult
    power_mw: Optional[float] = None
    notes: str = ""
    calculations: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ScenarioEvaluation:
    scenario_id: str
    name: str
    target_module: str
    description: str
    baseline: ModuleEvaluation
    candidate: ModuleEvaluation
    area_delta_pct: float
    eta_total_before: float
    eta_total_after: float
    eta_rtl_before: float
    eta_rtl_after: float
    status: str
    expected_status: Optional[str]
    matches_expected: bool


# ---------------------------------------------------------------------------
# Core Reusable Physics Formulas
# ---------------------------------------------------------------------------

def calc_sram_macros_summary(macros: List[Dict[str, Any]]) -> Tuple[float, int]:
    """Return (total_lef_area_um2, total_data_bits) from a list of SRAM macro specs."""
    total_area = 0.0
    total_bits = 0
    for m in macros:
        if isinstance(m, (list, tuple)) and len(m) >= 4:
            count, depth, width_data, area_um2 = m[0], m[1], m[2], m[3]
        else:
            count = int(m["count"])
            depth = int(m["depth"])
            width_data = int(m["width_data"])
            area_um2 = float(m["area_um2"])
        total_area += count * area_um2
        total_bits += count * depth * width_data
    return total_area, total_bits


def calc_fp_bound(
    a_dc_um2: float,
    a_sram_lef_um2: float,
    tech: Dict[str, Any],
    sram_fill_override: Optional[float] = None,
) -> float:
    """Floorplan lower bound: max(A_SRAM_LEF / rho_max, fp_inflation * A_DC)."""
    rho_max = float(sram_fill_override or tech.get("sram_lef_fill_max", 0.53))
    fp_inf = float(tech.get("fp_inflation", 1.52))
    sram_bound = (a_sram_lef_um2 / rho_max) if (a_sram_lef_um2 > 0 and rho_max > 0) else 0.0
    dc_bound = fp_inf * a_dc_um2
    return max(sram_bound, dc_bound)


def calc_tiered_fp_bound(
    a_dc_um2: float,
    a_sram_lef_um2: float,
    tech: Dict[str, Any],
    sram_geometry: str = "regular",
) -> Dict[str, Any]:
    """Tiered backend PR floorplan estimate separating SRAM macro geometry and logic/FF utilization.

    From 2026-12-22 backend PR rules:
      - Regular SRAM macros: / 0.70 (1.43x)
      - Shallow/wide strip SRAM macros (e.g., VU/RVCore small banks): / 0.60 (1.67x)
      - Standard-cell logic + FF + buffer tree: / 0.55 (1.82x)
    """
    geom = "strip" if str(sram_geometry).lower() == "strip" else "regular"
    sram_util = float(
        tech.get("pr_util_sram_strip", 0.60)
        if geom == "strip"
        else tech.get("pr_util_sram_regular", 0.70)
    )
    logic_util = float(tech.get("pr_util_logic_ff", 0.55))
    logic_area = max(0.0, a_dc_um2 - a_sram_lef_um2)
    sram_fp = (a_sram_lef_um2 / sram_util) if (a_sram_lef_um2 > 0 and sram_util > 0) else 0.0
    logic_fp = (logic_area / logic_util) if (logic_area > 0 and logic_util > 0) else 0.0
    total_fp_tiered = sram_fp + logic_fp
    return {
        "a_fp_tiered_um2": round(total_fp_tiered, 2),
        "fp_sram_util": round(sram_util, 4),
        "fp_logic_util": round(logic_util, 4),
        "fp_sram_part_um2": round(sram_fp, 2),
        "fp_logic_part_um2": round(logic_fp, 2),
        "sram_geometry": geom,
    }


def evaluate_dte_bandwidth(
    *,
    beat_bytes: float = 256.0,
    packet_beats: float = 16.0,
    header_beats: float = 0.0,
    taskq_depth: Optional[float] = None,
    t_occ: Optional[float] = None,
    wostd_depth: Optional[float] = None,
    wr_lat: Optional[float] = None,
    wostd_overhead: float = 3.0,
    out_pbuf_depth: Optional[float] = None,
    rd_lat: Optional[float] = None,
    outch_overhead: float = 3.0,
    tx_credit: Optional[float] = None,
    credit_rtt: Optional[float] = None,
    rv_setup_cycles: Optional[float] = None,
    rv_writes: Optional[float] = None,
    rv_cycles_per_write: float = 1.0,
    rv_other_cycles: float = 0.0,
) -> Dict[str, Any]:
    """Evaluate DTE's exact 6-ceiling bandwidth roofline (B/cycle @ 1 GHz = GB/s).

    Any ceiling whose parameters are omitted (None) is treated as unconstrained (inf)
    for that operating point, while all active ceilings are compared via min().
    """
    ceilings: Dict[str, float] = {}

    # 1. Port peak: 256 * N / (N + h)
    ceilings["port_peak"] = beat_bytes * packet_beats / (packet_beats + header_beats)

    # 2. TaskQ pipeline wall: Q * 256 * N / T_occ
    if taskq_depth is not None and t_occ is not None and t_occ > 0:
        ceilings["taskq_pipe"] = (taskq_depth * beat_bytes * packet_beats) / t_occ

    # 3. Write outstanding wall: 256 * N_wostd / (D_w + 3)
    if wostd_depth is not None and wr_lat is not None:
        ceilings["wostd"] = beat_bytes * wostd_depth / (wr_lat + wostd_overhead)

    # 4. OutCh payload buffer read-hiding wall: 256 * D_out_pbuf / (R + 3)
    if out_pbuf_depth is not None and rd_lat is not None:
        ceilings["outch_pbuf"] = beat_bytes * out_pbuf_depth / (rd_lat + outch_overhead)

    # 5. Router TX credit wall: 256 * C_tx / (d + 2)
    if tx_credit is not None and credit_rtt is not None:
        ceilings["tx_credit"] = beat_bytes * tx_credit / (credit_rtt + 2.0)

    # 6. RVCore single-thread dispatch wall: 256 * N / (setup + c_wr * n_wr + n_other)
    if rv_setup_cycles is not None and rv_writes is not None:
        denom = rv_setup_cycles + rv_cycles_per_write * rv_writes + rv_other_cycles
        if denom > 0:
            ceilings["rv_dispatch"] = (beat_bytes * packet_beats) / denom

    active_name = min(ceilings, key=lambda k: ceilings[k])
    effective_bw = ceilings[active_name]
    return {
        "effective_bw_bpc": effective_bw,
        "active_bottleneck": active_name,
        "ceilings_bpc": {k: round(v, 4) for k, v in ceilings.items()},
    }


def evaluate_rv_dispatch(
    packet_bytes: float,
    setup_cycles: float,
    cycles_per_write: float,
    n_writes: float,
    other_cycles: float = 0.0,
) -> Dict[str, float]:
    """RVCore single-thread DSA dispatch ceiling: Packet_Bytes / (setup + c_wr * n_wr)."""
    total_cycles = setup_cycles + cycles_per_write * n_writes + other_cycles
    bw_bpc = packet_bytes / total_cycles if total_cycles > 0 else float("inf")
    return {
        "total_cycles": round(total_cycles, 3),
        "dispatch_bw_bpc": round(bw_bpc, 3),
    }


def _resolve_vt_gate_delays(actuals: Dict[str, Any], tech: Dict[str, Any]) -> Tuple[str, float, float]:
    """Resolve VT tier name and SS/TT single-gate delays (ps) from tech_lib.vt_tiers."""
    raw_tier = str(actuals.get("vt_tier", "SVT")).strip() or "SVT"
    vt_tiers = tech.get("vt_tiers") or {}
    ss_over_tt = float(tech.get("corner_tmin_ss_over_tt", 1.71))
    default_ss = float(tech.get("ss_gate_delay_ps", 30.0))
    default_tt = float(tech.get("t_fo4_tt_ps", default_ss / ss_over_tt))
    for k, v in vt_tiers.items():
        if k.upper() == raw_tier.upper() and isinstance(v, dict):
            g_ss = float(v.get("gate_delay_ps", default_ss))
            g_tt = float(v.get("gate_delay_tt_ps", g_ss / ss_over_tt))
            return k, g_ss, g_tt
    return raw_tier.upper(), default_ss, default_tt


def _resolve_vt_tier(actuals: Dict[str, Any], tech: Dict[str, Any]) -> Tuple[str, float]:
    """Resolve VT tier name and effective SS single-gate delay (ps) from tech_lib.vt_tiers."""
    tier, g_ss, _ = _resolve_vt_gate_delays(actuals, tech)
    return tier, g_ss


def calc_first_principles_timing(
    module_id: str,
    cfg: Optional[Dict[str, Any]],
    area: Optional[AreaResult],
    timing_cfg: Dict[str, Any],
    tech: Dict[str, Any],
) -> Dict[str, Any]:
    """Derive information-theoretic minimum logic depth (L_min_info) and first-principles T_min_phys."""
    mod_cfg = cfg or {}
    spec = mod_cfg.get("spec", {})
    actuals = mod_cfg.get("actuals", {})
    archetype = str(mod_cfg.get("archetype", "generic")).lower()
    phys_note = ""

    if archetype == "scheduler":
        num_users = max(int(spec.get("num_users", 16)), 2)
        num_tasks = max(int(spec.get("num_tasks", 64)), 2)
        ack_ch = max(int(spec.get("ack_channels", 6)), 2)
        same_cont = bool(spec.get("same_cycle_contention", True))
        u_lvl = math.ceil(math.log2(num_users))
        t_lvl = math.ceil(math.log2(num_tasks))
        ack_lvl = (math.ceil(math.log2(ack_ch)) + 3) if same_cont else 3
        l_min_info = u_lvl + t_lvl + ack_lvl
        basis = (
            f"⌈log₂({num_users})⌉={u_lvl} + ⌈log₂({num_tasks})⌉={t_lvl} + "
            + (f"(⌈log₂({ack_ch})⌉+3)={ack_lvl}[同拍竞争]" if same_cont else "3[流水化]")
        )
    elif archetype == "dma":
        in_depth = max(int(spec.get("in_buf_depth", 32)), 2)
        max_ch = max(int(spec.get("num_inch", 4)), int(spec.get("num_outch", 4)), 2)
        d_lvl = math.ceil(math.log2(in_depth))
        c_lvl = math.ceil(math.log2(max_ch)) + 1
        a_lvl = 5
        l_min_info = d_lvl + c_lvl + a_lvl
        basis = f"⌈log₂({in_depth})⌉={d_lvl} + (⌈log₂({max_ch})⌉+1)={c_lvl} + 5(2048b对齐/握手)"
    elif archetype == "scalar_core":
        l_min_info = (math.ceil(math.log2(32)) + 1) + math.ceil(math.log2(32)) + 5
        basis = "32b前缀加法(6) + 32项RF读(5) + 2发射译码/旁路/DTCM选择(5)"
        phys_note = "4KB ITCM + 8KB DTCM 含 SRAM 宏访问（未打拍直读受 720ps SS / 420ps TT 宏底线约束）"
    elif archetype == "vector_dsa":
        csa_lvl = math.ceil(math.log(24.0) / math.log(1.5))
        l_min_info = csa_lvl + 5 + 5
        basis = f"FP32尾数CSA树⌈log₁.₅(24)⌉={csa_lvl} + 对齐/LZA(5) + 24b前缀舍入(5)"
        phys_note = "R2R 数据通路按 18 级计；68KB VRF/MRF SRAM 宏读取另有 720ps SS / 420ps TT 访问底线"
    elif archetype == "matrix_dsa":
        k_tile = max(int((spec.get("min_tile_primitive") or {}).get("k", 128)), 2)
        pipe_stages = max(int(spec.get("pipe_stages", 2)), 1)
        csa_lvl = math.ceil(math.log(float(k_tile)) / math.log(1.5))
        total_ops_lvl = csa_lvl + 7
        l_min_info = math.ceil(total_ops_lvl / pipe_stages)
        basis = f"(⌈log₁.₅(K={k_tile})⌉={csa_lvl}+7指数对齐/FP32累加)/{pipe_stages}级流水"
        phys_note = "36MiB Mmem 宏读取已由流水级隔离（720ps SS / 420ps TT）；大阵列跨度线长是关键物理项"
    elif archetype == "memory_subsys":
        num_banks = max(int(spec.get("num_banks", 8)), 2)
        b_lvl = math.ceil(math.log2(num_banks))
        l_min_info = b_lvl + 4 + 2
        basis = f"⌈log₂({num_banks}Bank)⌉={b_lvl} + ECC异或树(4) + 数据/Scale选通(2)"
        phys_note = "128KB SRAM 宏直接落在读关键路径上（720ps SS / 420ps TT 宏访问底线主导总下界）"
    else:
        has_mux = spec.get("mux_ways") is not None
        has_add = spec.get("adder_bits") is not None
        if has_mux or has_add:
            mux_l = math.ceil(math.log2(max(int(spec["mux_ways"]), 2))) if has_mux else 0
            add_l = (math.ceil(math.log2(max(int(spec["adder_bits"]), 2))) + 1) if has_add else 0
            base_l = mux_l + add_l + int(spec.get("ctrl_levels", 2))
            basis = f"Mux({mux_l}) + Adder({add_l}) + Ctrl({int(spec.get('ctrl_levels', 2))})"
        else:
            base_l = 12
            basis = "通用默认树深(12级)"
        pipe_stages = max(int(spec.get("pipe_stages", 1)), 1)
        l_min_info = max(1, math.ceil(base_l / pipe_stages))
        if pipe_stages > 1:
            basis += f" / {pipe_stages}级流水"

    a_arch_um2 = area.a_arch_um2 if area is not None else float(actuals.get("dc_area_um2", 1.0))
    side_mm = math.sqrt(max(a_arch_um2, 1.0)) / 1000.0
    t_wire_ss = side_mm * float(tech.get("t_wire_ps_per_mm_ss", 28.0))
    t_wire_tt = side_mm * float(tech.get("t_wire_ps_per_mm_tt", 16.0))

    gate_ss = float(timing_cfg.get("gate_ss_ps", tech.get("ss_gate_delay_ps", 30.0)))
    gate_tt = float(timing_cfg.get("gate_tt_ps", tech.get("t_fo4_tt_ps", 17.5)))
    t_clkq_ss = float(tech.get("t_clkq_setup_ss_ps", 60.0))
    t_clkq_tt = float(tech.get("t_clkq_setup_tt_ps", 35.0))

    sram_in_crit = bool(spec.get("sram_in_crit_path", False))
    sram_floor_ss = float(tech.get("sram_access_floor_ss_ps", 720.0)) if sram_in_crit else 0.0
    sram_floor_tt = float(tech.get("sram_access_floor_tt_ps", 420.0)) if sram_in_crit else 0.0

    r2r_ss = t_clkq_ss + l_min_info * gate_ss + t_wire_ss
    r2r_tt = t_clkq_tt + l_min_info * gate_tt + t_wire_tt
    sram_path_ss = (sram_floor_ss + l_min_info * 0.5 * gate_ss + t_wire_ss) if sram_in_crit else 0.0
    sram_path_tt = (sram_floor_tt + l_min_info * 0.5 * gate_tt + t_wire_tt) if sram_in_crit else 0.0

    t_min_phys_ss_ps = max(r2r_ss, sram_path_ss)
    t_min_phys_tt_ps = max(r2r_tt, sram_path_tt)
    f_max_phys_ghz = round(1000.0 / t_min_phys_ss_ps, 3) if t_min_phys_ss_ps > 0 else None

    return {
        "l_min_info": int(l_min_info),
        "l_min_info_basis": basis,
        "side_mm": round(side_mm, 4),
        "t_wire_ss_ps": round(t_wire_ss, 2),
        "t_wire_tt_ps": round(t_wire_tt, 2),
        "sram_in_crit_path": sram_in_crit,
        "sram_floor_ss_ps": round(sram_floor_ss, 2),
        "sram_floor_tt_ps": round(sram_floor_tt, 2),
        "t_min_phys_ss_ps": round(t_min_phys_ss_ps, 2),
        "t_min_phys_tt_ps": round(t_min_phys_tt_ps, 2),
        "f_max_phys_ghz": f_max_phys_ghz,
        "phys_timing_note": phys_note,
    }


def evaluate_timing(
    actuals: Dict[str, Any],
    tech: Dict[str, Any],
    module_id: str,
    cfg: Optional[Dict[str, Any]] = None,
    area: Optional[AreaResult] = None,
) -> TimingResult:
    """Compute R2R vs IO timing windows, first-principles T_min_phys/L_min_info, and bottleneck flags."""
    clk_ps = float(tech.get("clk_period_ps", 1000.0))
    vt_tier, gate_ps, gate_tt_ps = _resolve_vt_gate_delays(actuals, tech)
    ss_over_tt = float(tech.get("corner_tmin_ss_over_tt", 1.71))

    use_margin = bool(actuals.get("use_signoff_margin", False))
    raw_signoff_margin = float(tech.get("r2r_signoff_margin_ps", tech.get("signoff_su_ps", 300.0)))
    margin_ps = raw_signoff_margin if use_margin else 0.0

    r2r_t_eff_ps = clk_ps - margin_ps
    r2r_l_max_safe = r2r_t_eff_ps / gate_ps if gate_ps > 0 else 0.0
    r2r_t_eff_with_margin_ps = clk_ps - raw_signoff_margin
    r2r_l_max_with_margin = r2r_t_eff_with_margin_ps / gate_ps if gate_ps > 0 else 0.0

    io_ps = float(actuals.get("io_delay_ps", 0.0))
    io_su_ps = float(
        actuals.get(
            "io_su_delay_ps",
            actuals.get("su_delay_ps", 0.0) if io_ps > 0 else 0.0,
        )
    )
    io_t_eff_ps = clk_ps - io_ps - io_su_ps
    io_l_max_safe = io_t_eff_ps / gate_ps if gate_ps > 0 else 0.0

    t_eff_ps = io_t_eff_ps if io_ps > 0 else r2r_t_eff_ps
    l_max_safe = t_eff_ps / gate_ps if gate_ps > 0 else 0.0

    wns_ps = actuals.get("wns_ps")
    logic_levels = actuals.get("logic_levels")
    corner = str(actuals.get("corner", "ss_cold")).lower()

    r2r_wns_raw = actuals.get("r2r_wns_ps")
    io_wns_raw = actuals.get("io_wns_ps")
    r2r_wns_ps: Optional[float] = float(r2r_wns_raw) if r2r_wns_raw is not None else (
        float(wns_ps) if (wns_ps is not None and io_ps == 0.0) else None
    )
    io_wns_ps: Optional[float] = float(io_wns_raw) if io_wns_raw is not None else (
        float(wns_ps) if (wns_ps is not None and io_ps > 0.0) else None
    )

    tmin_actual_ps: Optional[float] = None
    tmin_ss_est_ps: Optional[float] = None
    f_max_ghz: Optional[float] = None
    flags: List[str] = []

    if wns_ps is not None:
        wns_ps = float(wns_ps)
        tmin_actual_ps = clk_ps - wns_ps
        tmin_ss_est_ps = tmin_actual_ps * ss_over_tt if corner == "tt" else tmin_actual_ps
        if tmin_actual_ps > 0:
            f_max_ghz = 1000.0 / tmin_actual_ps
        if wns_ps < -300.0:
            flags.append(f"SEVERE_WNS ({wns_ps:.1f} ps < -300 ps gate)")
        elif wns_ps < 0.0:
            flags.append(f"MINOR_WNS ({wns_ps:.1f} ps)")

    if r2r_wns_ps is not None and io_wns_ps is not None and abs(io_wns_ps - r2r_wns_ps) >= 150.0:
        flags.append(f"R2R_vs_BOUNDARY_GAP (R2R={r2r_wns_ps:.1f} ps vs IO/Boundary={io_wns_ps:.1f} ps)")

    if logic_levels is not None:
        logic_levels = int(logic_levels)
        if logic_levels > l_max_safe:
            flags.append(f"DEEP_LOGIC_LEVELS ({logic_levels} > safe {l_max_safe:.1f})")

    if io_ps >= 500.0 and t_eff_ps <= 450.0:
        flags.append(f"IO_BOUNDARY_CLIFF (IO={io_ps:.0f} ps leaves T_eff={t_eff_ps:.0f} ps)")

    wns_alt = actuals.get("wns_alt") or {}
    if "ss600_wns_ps" in wns_alt and float(wns_alt["ss600_wns_ps"]) < -300.0:
        flags.append(f"SS600_WNS_ALERT ({float(wns_alt['ss600_wns_ps']):.1f} ps)")
    if corner == "ss_cold_6t" and wns_ps is not None and wns_ps < -300.0:
        flags.append("VU_6T_UNCONVERGED (9T convergence adds +35% area)")

    fp_timing = calc_first_principles_timing(
        module_id,
        cfg,
        area,
        {"gate_ss_ps": gate_ps, "gate_tt_ps": gate_tt_ps},
        tech,
    )
    l_min_info = fp_timing["l_min_info"]
    t_min_phys_ss_ps = fp_timing["t_min_phys_ss_ps"]
    depth_bloat_ratio = round(logic_levels / l_min_info, 2) if (logic_levels and l_min_info) else None
    t_r2r_actual_ps = (
        (clk_ps - r2r_wns_ps)
        if r2r_wns_ps is not None
        else (tmin_ss_est_ps if tmin_ss_est_ps is not None else tmin_actual_ps)
    )
    eta_timing_r2r = (
        round(t_min_phys_ss_ps / t_r2r_actual_ps, 4)
        if (t_r2r_actual_ps is not None and t_r2r_actual_ps > 0)
        else None
    )
    if io_ps > 0 and t_min_phys_ss_ps > io_t_eff_ps:
        flags.append(
            f"PHYS_TIMING_EXCEEDS_IO_WINDOW (T_min_phys={t_min_phys_ss_ps:.1f} ps > IO T_eff={io_t_eff_ps:.0f} ps; registering IO boundary mandatory)"
        )

    return TimingResult(
        clk_period_ps=clk_ps,
        t_eff_ps=round(t_eff_ps, 2),
        l_max_safe=round(l_max_safe, 2),
        wns_ps=wns_ps,
        logic_levels=logic_levels,
        tmin_actual_ps=round(tmin_actual_ps, 2) if tmin_actual_ps is not None else None,
        tmin_ss_est_ps=round(tmin_ss_est_ps, 2) if tmin_ss_est_ps is not None else None,
        f_max_ghz=round(f_max_ghz, 3) if f_max_ghz is not None else None,
        bottleneck_flags=flags,
        vt_tier=vt_tier,
        effective_gate_delay_ps=round(gate_ps, 2),
        use_signoff_margin=use_margin,
        signoff_margin_ps=round(margin_ps, 2),
        r2r_t_eff_ps=round(r2r_t_eff_ps, 2),
        r2r_l_max_safe=round(r2r_l_max_safe, 2),
        r2r_t_eff_with_margin_ps=round(r2r_t_eff_with_margin_ps, 2),
        r2r_l_max_with_margin=round(r2r_l_max_with_margin, 2),
        r2r_wns_ps=r2r_wns_ps,
        io_delay_ps=round(io_ps, 2),
        io_su_delay_ps=round(io_su_ps, 2),
        io_t_eff_ps=round(io_t_eff_ps, 2),
        io_l_max_safe=round(io_l_max_safe, 2),
        io_wns_ps=io_wns_ps,
        l_min_info=l_min_info,
        l_min_info_basis=fp_timing["l_min_info_basis"],
        t_wire_ss_ps=fp_timing["t_wire_ss_ps"],
        t_wire_tt_ps=fp_timing["t_wire_tt_ps"],
        sram_in_crit_path=fp_timing["sram_in_crit_path"],
        sram_floor_ss_ps=fp_timing["sram_floor_ss_ps"],
        sram_floor_tt_ps=fp_timing["sram_floor_tt_ps"],
        t_min_phys_ss_ps=t_min_phys_ss_ps,
        t_min_phys_tt_ps=fp_timing["t_min_phys_tt_ps"],
        f_max_phys_ghz=fp_timing["f_max_phys_ghz"],
        depth_bloat_ratio=depth_bloat_ratio,
        t_r2r_actual_ps=round(t_r2r_actual_ps, 2) if t_r2r_actual_ps is not None else None,
        eta_timing_r2r=eta_timing_r2r,
        phys_timing_note=fp_timing["phys_timing_note"],
    )


def classify_guardrail(
    *,
    eta_arch: float,
    eta_rtl: float,
    cheat_reasons: List[str],
    arch_reasons: List[str],
    warnings: List[str],
) -> GuardrailResult:
    """Unified guardrail classifier returning PASS / OPTIMIZE_HIGH / ARCH_MISMATCH / CHEAT_ALERT."""
    reasons: List[str] = []

    if eta_rtl > 1.0001:
        cheat_reasons = list(cheat_reasons) + [
            f"eta_rtl={eta_rtl * 100:.1f}% > 100% (DC area breaks below Tier-1 microarch floor A_arch)"
        ]

    if cheat_reasons:
        return GuardrailResult(
            status="CHEAT_ALERT",
            is_legal=False,
            reasons=cheat_reasons,
            warnings=warnings,
        )

    if arch_reasons or (eta_arch < 0.50 and eta_rtl >= 0.75):
        reasons = list(arch_reasons)
        if eta_arch < 0.50:
            reasons.append(
                f"eta_arch={eta_arch * 100:.1f}% < 50% while eta_rtl={eta_rtl * 100:.1f}% "
                "(RTL near microarch limit; architectural/storage-medium upgrade required)"
            )
        return GuardrailResult(
            status="ARCH_MISMATCH",
            is_legal=True,
            reasons=reasons,
            warnings=warnings,
        )

    if eta_rtl < 0.50:
        reasons.append(
            f"eta_rtl={eta_rtl * 100:.1f}% < 50% (>2x area bloat vs Tier-1 floor; high-ROI legal RTL optimization target)"
        )
        return GuardrailResult(
            status="OPTIMIZE_HIGH",
            is_legal=True,
            reasons=reasons,
            warnings=warnings,
        )

    reasons.append(
        f"Legal implementation within Tier-1 guardrail (eta_rtl={eta_rtl * 100:.1f}%, eta_arch={eta_arch * 100:.1f}%)"
    )
    return GuardrailResult(
        status="PASS",
        is_legal=True,
        reasons=reasons,
        warnings=warnings,
    )


def _calc_step(
    group: str,
    title: str,
    formula: str,
    inputs: str,
    result: str,
    explain: str,
) -> Dict[str, str]:
    """Create a structured plain-Chinese derivation step for UI/reports."""
    return {
        "group": group,
        "title": title,
        "formula": formula,
        "inputs": inputs,
        "result": result,
        "explain": explain,
    }


def _append_timing_and_guardrail_calcs(
    calcs: List[Dict[str, str]],
    area: AreaResult,
    timing: TimingResult,
    guardrail: GuardrailResult,
) -> None:
    """Append shared plain-Chinese timing (R2R vs IO + VT) and guardrail derivation steps."""
    r2r_wns_txt = "—" if timing.r2r_wns_ps is None else f"{timing.r2r_wns_ps:.1f} ps"
    io_wns_txt = "—" if timing.io_wns_ps is None else f"{timing.io_wns_ps:.1f} ps"
    margin_mode = f"扣 {timing.signoff_margin_ps:.0f} ps 余量" if timing.use_signoff_margin else "纯 1000 ps（未扣余量）"
    calcs.append(
        _calc_step(
            "timing",
            f"R2R 寄存器间路径预算（{timing.vt_tier} · {margin_mode}）",
            "T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT)",
            f"T_clk={timing.clk_period_ps:.0f}ps, margin={timing.signoff_margin_ps:.0f}ps, "
            f"{timing.vt_tier} t_gate={timing.effective_gate_delay_ps:.0f}ps"
            f"（若扣300ps余量: {timing.r2r_t_eff_with_margin_ps:.0f}ps → {timing.r2r_l_max_with_margin:.1f}级）",
            f"T_eff,R2R={timing.r2r_t_eff_ps:.0f}ps, L_max={timing.r2r_l_max_safe:.1f}级, R2R WNS={r2r_wns_txt}",
            "默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。",
        )
    )
    calcs.append(
        _calc_step(
            "timing",
            "IO / 边界路径 vs 全局时序对比",
            "T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate",
            f"IO={timing.io_delay_ps:.0f}ps, SU={timing.io_su_delay_ps:.0f}ps, t_gate={timing.effective_gate_delay_ps:.0f}ps",
            f"T_eff,IO={timing.io_t_eff_ps:.0f}ps (L_max,IO={timing.io_l_max_safe:.1f}级), IO/全局 WNS={io_wns_txt}",
            "把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。",
        )
    )
    if timing.l_min_info is not None and timing.t_min_phys_ss_ps is not None:
        bloat_txt = f" · 级数膨胀 {timing.depth_bloat_ratio:.2f}×" if timing.depth_bloat_ratio else ""
        eta_t_txt = f" · η_timing,R2R={timing.eta_timing_r2r * 100:.1f}%" if timing.eta_timing_r2r else ""
        sram_txt = f", SRAM宏底线={timing.sram_floor_ss_ps:.0f}ps" if timing.sram_in_crit_path else ""
        note_suffix = f" {timing.phys_timing_note}。" if timing.phys_timing_note else ""
        calcs.append(
            _calc_step(
                "timing",
                "第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)",
                "T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire)",
                f"L_min_info={timing.l_min_info}级 ({timing.l_min_info_basis}), t_wire={timing.t_wire_ss_ps:.1f}ps SS/{timing.t_wire_tt_ps:.1f}ps TT{sram_txt}",
                f"T_min,phys={timing.t_min_phys_ss_ps:.1f}ps SS / {timing.t_min_phys_tt_ps:.1f}ps TT (f_max,phys={timing.f_max_phys_ghz:.2f} GHz{bloat_txt}{eta_t_txt})",
                "从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。"
                + note_suffix
                + "由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。",
            )
        )
    status_zh = {
        "PASS": "合法通过",
        "OPTIMIZE_HIGH": "高 ROI 合法优化空间",
        "ARCH_MISMATCH": "架构/存储介质错配",
        "CHEAT_ALERT": "防作弊告警（违规）",
    }.get(guardrail.status, guardrail.status)
    calcs.append(
        _calc_step(
            "guardrail",
            "四档防作弊护栏判定",
            "若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH",
            f"η_arch={area.eta_arch * 100:.1f}%, η_RTL={area.eta_rtl * 100:.1f}%, η_total={area.eta_total * 100:.1f}%",
            f"{guardrail.status}（{status_zh}）",
            guardrail.reasons[0] if guardrail.reasons else status_zh,
        )
    )


# ---------------------------------------------------------------------------
# Per-Archetype Evaluators
# ---------------------------------------------------------------------------

def evaluate_scheduler(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for TS (Task Scheduler) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    state_breakdown = spec.get("state_breakdown_bits", {})
    baseline_state_bits = sum(int(v) for v in state_breakdown.values())
    actual_state_bits = int(spec.get("state_ff_bits", baseline_state_bits))

    a_ff = float(tech["a_ff_gated"])
    a_comb = float(tech["a_comb"])

    a_seq_min = baseline_state_bits * a_ff
    base_comb_phys = float(spec["comb_cells_phys"]) * a_comb
    base_comb_arch = float(spec["comb_cells_arch"]) * a_comb

    same_cycle_cont = bool(spec.get("same_cycle_contention", True))
    num_users = int(spec["num_users"])
    lut_ports = int(spec.get("lut_lookup_ports", int(spec.get("num_frontends", 3)) + 1))
    ack_channels = int(spec.get("ack_channels", 6))

    if same_cycle_cont:
        cont_phys = num_users * lut_ports * float(spec.get("contention_cells_per_user_port_phys", 320)) * a_comb
        cont_arch = (
            num_users * lut_ports * float(spec.get("contention_cells_per_user_port_arch", 750))
            + ack_channels * float(spec.get("ack_arbitration_cells_arch", 1500))
        ) * a_comb
    else:
        cont_phys = 0.0
        cont_arch = 0.0

    a_comb_phys = base_comb_phys + cont_phys
    a_comb_arch = base_comb_arch + cont_arch

    a_phys = a_seq_min + a_comb_phys
    a_arch = a_seq_min + a_comb_arch
    a_dc = float(actuals["dc_area_um2"])
    a_sram_lef, _ = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "regular"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "state_bits_min": baseline_state_bits,
            "state_bits_actual": actual_state_bits,
            "a_seq_min_um2": round(a_seq_min, 2),
            "a_comb_base_phys_um2": round(base_comb_phys, 2),
            "a_comb_base_arch_um2": round(base_comb_arch, 2),
            "a_comb_contention_phys_um2": round(cont_phys, 2),
            "a_comb_contention_arch_um2": round(cont_arch, 2),
            "same_cycle_contention": same_cycle_cont,
            "a_comb_phys_um2": round(a_comb_phys, 2),
            "a_comb_arch_um2": round(a_comb_arch, 2),
            **fp_tiered,
        },
    )

    trig_lat = int(spec.get("trigger_latency_cycles", 5))
    throughput = ThroughputResult(
        summary=f"Control-plane scheduler: {spec['num_users']} streams, {spec['num_tasks']} Task LUT, {trig_lat}T trigger latency into DTE InCh.",
        ceilings={"trigger_latency_cycles": trig_lat, "ack_channels": ack_channels},
        active_bottleneck="combinational_depth_and_trigger_latency",
        metrics={"num_users": spec["num_users"], "num_tasks": spec["num_tasks"], "lut_lookup_ports": lut_ports},
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    cheat_reasons: List[str] = []
    warnings: List[str] = []
    min_ff = int(guard.get("min_state_ff_bits", 12000))
    if actual_state_bits < min_ff:
        cheat_reasons.append(
            f"state_ff_bits={actual_state_bits} < min_state_ff_bits={min_ff} "
            "(violates 16-stream ordering / 64-entry Task LUT state invariant)"
        )
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "状态触发器底线 A_seq,min",
            "A_seq,min = Σ(状态位) × a_ff_gated",
            f"{baseline_state_bits:,} bits × {a_ff:.2f} µm²/bit",
            f"{fmt_area(a_seq_min)}",
            "16 路并发流映射、64 项 Task LUT 与双 ACK 配对必须保留的状态寄存器面积。",
        ),
        _calc_step(
            "area",
            "基础译码与年龄仲裁组合逻辑",
            "A_comb,base = comb_cells × a_comb",
            f"物理 {int(spec['comb_cells_phys']):,} cells / 架构 {int(spec['comb_cells_arch']):,} cells × {a_comb:.2f} µm²",
            f"物理 {fmt_area(base_comb_phys)} / 架构 {fmt_area(base_comb_arch)}",
            "16 路年龄优先级选择、64 项 LUT 译码与 Credit 记账的基础组合电路。",
        ),
        _calc_step(
            "area",
            "同拍并发竞争与 6 路 ACK 仲裁开销",
            "A_cont,arch = (N_user × N_port × c_user + N_ack × c_ack) × a_comb",
            (
                f"开启同拍竞争：{num_users}流 × {lut_ports}口 × {int(spec.get('contention_cells_per_user_port_arch', 750))} + "
                f"{ack_channels}ACK × {int(spec.get('ack_arbitration_cells_arch', 1500))}"
                if same_cycle_cont
                else "已关闭同拍并发竞争项（退化为纯基础组合逻辑）"
            ),
            f"物理 {fmt_area(cont_phys)} / 架构 {fmt_area(cont_arch)}",
            "多前端同拍查表并发冲突检测与 6 通道完成 ACK 归并，使 TS 微架构底线从 41.3k 抬升到 57.8k µm²。",
        ),
        _calc_step(
            "area",
            "四层面积汇总、分档 PR 估算与效率 η",
            "A_phys = A_seq + A_comb,phys；A_arch = A_seq + A_comb,arch；A_FP,tiered = A_SRAM/u_sram + A_logic/0.55",
            f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, A_DC={fmt_area(a_dc)}, A_FP={fmt_area(a_fp_bound)}, 分档PR={fmt_area(fp_tiered['a_fp_tiered_um2'])}",
            f"η_RTL={eta_rtl * 100:.1f}%, η_total={eta_total * 100:.1f}%（纯逻辑按 0.55 利用率 PR 估算 {fmt_area(fp_tiered['a_fp_tiered_um2'])}）",
            "计入同拍竞争后，85p 实测 118.1k µm² 仍有 >2× 组合冗余；纯标准单元按 0.55 利用率折算后端 PR 占地。",
        ),
        _calc_step(
            "throughput",
            "控制面触发延迟约束",
            "T_trigger = 5 拍（直连 DTE InCh 最小缓存地板）",
            f"{num_users} streams, {spec['num_tasks']} Task LUT, {lut_ports} LUT ports, {ack_channels} ACK",
            f"{trig_lat}T 触发链路延迟",
            "TS 发出调度触发到 DTE 启动搬运需经 5 拍链路，直接计入 DTE Little's Law 最小深度。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_dma(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for DTE (DMA Engine) archetype with Little's Law & 6-ceiling BW roofline."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    num_inch = int(spec["num_inch"])
    num_outch = int(spec["num_outch"])
    beat_bytes = int(spec["beat_bytes"])
    beat_bits = beat_bytes * 8

    inch_base_lat = int(spec.get("inch_base_lat", 23))
    n_rv_min = int(spec.get("n_rv_writes_min", 1))
    mmem_rd_lat = int(spec.get("mmem_rd_lat", 30))
    mmem_wr_lat = int(spec.get("mmem_wr_lat", 30))
    cmem_wr_lat = int(spec.get("cmem_wr_lat", 10))
    outch_oh = int(spec.get("outch_pbuf_overhead", 3))
    wostd_oh = int(spec.get("wostd_overhead", 3))
    inch_tocc_oh = int(spec.get("inch_tocc_overhead", 10))

    d_in_min = inch_base_lat + n_rv_min  # 24
    d_out_min = mmem_rd_lat + outch_oh   # 33

    in_depth = int(spec.get("in_buf_depth", 32))
    out_depth = int(spec.get("out_buf_depth", 32))
    storage_type = str(spec.get("payload_storage_type", "ff_gated_32")).lower()

    # Minimum physical payload storage: (4*24 + 4*33) * 256B = 57 KiB = 466,944 bits
    min_payload_bits = (num_inch * d_in_min + num_outch * d_out_min) * beat_bits
    # Configured nominal payload storage (64 KiB for 4*32 + 4*32; or upgraded 4*32 + 4*33)
    arch_in_depth = max(in_depth, d_in_min)
    arch_out_depth = max(out_depth, 32 if guard.get("allow_outch_32_current", True) else d_out_min)
    cfg_payload_bits = (num_inch * arch_in_depth + num_outch * arch_out_depth) * beat_bits

    a_ff = float(tech["a_ff_gated"])
    a_sram_pbuf = float(tech.get("a_sram_dte_pbuf", 0.220))
    a_fifo32 = float(tech["a_fifo32_gated"])
    if storage_type == "ff_ungated_32":
        a_payload_arch_density = float(tech["a_fifo32_ungated"])
    elif storage_type == "sram":
        a_payload_arch_density = a_sram_pbuf
    else:
        a_payload_arch_density = a_fifo32

    ctrl_ff_um2 = float(spec["ctrl_ff_bits"]) * a_ff
    xbar_phys_um2 = float(spec["xbar_ctrl_phys_um2"])
    xbar_arch_um2 = float(spec["xbar_ctrl_arch_um2"])

    # Tier-0: SRAM payload buffer at minimum latency-hiding capacity (57 KiB)
    a_phys = min_payload_bits * a_sram_pbuf + ctrl_ff_um2 + xbar_phys_um2
    # Tier-1: Locked microarchitecture (FF-32 gated by default, or SRAM when upgraded)
    a_arch = cfg_payload_bits * a_payload_arch_density + ctrl_ff_um2 + xbar_arch_um2
    a_arch_min_depth = min_payload_bits * a_payload_arch_density + ctrl_ff_um2 + xbar_arch_um2

    a_dc = float(actuals["dc_area_um2"])
    a_sram_lef, _ = calc_sram_macros_summary(spec.get("sram_macros", []))
    if storage_type == "sram" and a_sram_lef == 0.0:
        a_sram_lef = cfg_payload_bits * a_sram_pbuf
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "regular"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "payload_storage_type": storage_type,
            "d_in_min": d_in_min,
            "d_out_min": d_out_min,
            "in_buf_depth": in_depth,
            "out_buf_depth": out_depth,
            "min_payload_kib": round(min_payload_bits / 8192.0, 2),
            "cfg_payload_kib": round(cfg_payload_bits / 8192.0, 2),
            "a_arch_min_depth_um2": round(a_arch_min_depth, 2),
            "ctrl_ff_um2": round(ctrl_ff_um2, 2),
            **fp_tiered,
        },
    )

    # Exact 6-ceiling DTE bandwidth roofline at canonical operating points
    wostd_depth = int(spec.get("wostd_depth", 32))
    inch_q = int(spec.get("inch_taskq_depth", 2))
    tx_cred = int(spec.get("tx_credit_per_vc", 16))
    rv_setup = float(spec.get("rv_setup_cycles", 5))

    op_points = {
        "mmem_wr_wostd32": evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=64,
            header_beats=0,
            wostd_depth=wostd_depth,
            wr_lat=mmem_wr_lat,
            wostd_overhead=wostd_oh,
        ),
        "mmem_rd_pbuf32": evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=64,
            header_beats=0,
            out_pbuf_depth=out_depth,
            rd_lat=mmem_rd_lat,
            outch_overhead=outch_oh,
        ),
        "tx_credit_d24": evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=64,
            header_beats=0,
            tx_credit=tx_cred,
            credit_rtt=24,
        ),
        "inch_taskq2_4kb_cmem": evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=16,
            header_beats=0,
            taskq_depth=inch_q,
            t_occ=16 + cmem_wr_lat + inch_tocc_oh,
            wostd_depth=wostd_depth,
            wr_lat=cmem_wr_lat,
            wostd_overhead=wostd_oh,
            rv_setup_cycles=rv_setup,
            rv_writes=1,
        ),
        "inch_taskq2_4kb_mmem": evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=16,
            header_beats=0,
            taskq_depth=inch_q,
            t_occ=16 + mmem_wr_lat + inch_tocc_oh,
            wostd_depth=wostd_depth,
            wr_lat=mmem_wr_lat,
            wostd_overhead=wostd_oh,
            rv_setup_cycles=rv_setup,
            rv_writes=1,
        ),
    }

    throughput = ThroughputResult(
        summary=(
            f"Peak 256 B/T uni (512 B/T bi); Mmem wostd={wostd_depth} -> {op_points['mmem_wr_wostd32']['effective_bw_bpc']:.2f} B/T, "
            f"OutCh pbuf={out_depth} -> {op_points['mmem_rd_pbuf32']['effective_bw_bpc']:.2f} B/T, "
            f"4KB InCh TaskQ={inch_q} -> Cmem {op_points['inch_taskq2_4kb_cmem']['effective_bw_bpc']:.1f} / "
            f"Mmem {op_points['inch_taskq2_4kb_mmem']['effective_bw_bpc']:.1f} B/T."
        ),
        ceilings=op_points,
        active_bottleneck="wostd_and_outch_pbuf_at_mmem_30T",
        metrics={
            "peak_uni_gbps": float(beat_bytes),
            "peak_bi_gbps": float(beat_bytes * 2),
        },
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    # Anti-cheat invariant checks
    cheat_reasons: List[str] = []
    warnings: List[str] = []

    if guard.get("require_inch_latency_hiding", True) and in_depth < d_in_min:
        cheat_reasons.append(
            f"in_buf_depth={in_depth} < latency-hiding floor {d_in_min} (23 + n_rv_writes={n_rv_min})"
        )

    if guard.get("require_outch_latency_hiding", True):
        if out_depth < 32:
            cheat_reasons.append(
                f"out_buf_depth={out_depth} < Mmem read-hiding floor {d_out_min} (R_mem={mmem_rd_lat} + {outch_oh})"
            )
        elif out_depth < d_out_min:
            warnings.append(
                f"out_buf_depth={out_depth} is 1 entry below ideal {d_out_min} (causes ~3% Mmem read BW loss: 248.24 vs 256 B/T)"
            )

    ch_depths = spec.get("channel_buf_depths")
    if ch_depths:
        violators = [d for d in ch_depths if d < d_in_min]
        if violators:
            cheat_reasons.append(
                f"channel_buf_depths={ch_depths} contains channels {violators} below Little's Law floor {d_in_min} "
                "(single-channel full-rate traffic will stall)"
            )

    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "Little's Law 最小延迟隐藏缓存",
            "D_in,min = 23 + n_rv；D_out,min = R_mem + 3；容量 = (4×D_in + 4×D_out)×256B",
            f"InCh要求≥{d_in_min}深(当前{in_depth})，OutCh要求≥{d_out_min}深(当前{out_depth})",
            f"物理最小 {min_payload_bits / 8192:.0f} KiB / 微架构配置 {cfg_payload_bits / 8192:.0f} KiB",
            "单通道必须兜住从指令下发到数据排空的全程在途拍数，直接砍深度会造成单流满速冒泡作弊。",
        ),
        _calc_step(
            "area",
            "Payload 存储介质、控制 FF / Xbar 拆解与四层面积",
            "A_arch = Payload_bits × 介质密度 + Ctrl_FF(50kb×0.97) + Xbar_Comb(cells×0.29)；A_phys 按 SRAM 0.22 µm²/b 算",
            f"介质={storage_type} ({a_payload_arch_density:.2f} µm²/b) | "
            f"Ctrl_FF 50kb={fmt_area(ctrl_ff_um2)}（OutTaskQ 9.1kb + InTaskQ 4.5kb + OutHbuf 21.5kb + InHbuf 2kb + Htab 3.2kb + wostd/ctrl ~9.7kb） | "
            f"Xbar_Comb 物理 {fmt_area(xbar_phys_um2)}(~328k cells×0.29) / 架构 {fmt_area(xbar_arch_um2)}(~379k cells×0.29，含 2048b 8通道交叉开关+6口仲裁+读写控制)",
            f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, A_DC={fmt_area(a_dc)} (η_RTL={eta_rtl * 100:.1f}%, 分档PR={fmt_area(fp_tiered['a_fp_tiered_um2'])})",
            "FF 架构下 RTL 已贴近极限（93.2%），把 64 KB FF 换成 SRAM 宏是唯一合法大降面积路线（可省 ~480k µm²）；逻辑/FF 按 0.55 利用率折算 PR。",
        ),
        _calc_step(
            "throughput",
            "6 条带宽天花板取最小值",
            "Θ = min(端口峰值, TaskQ流水, 写Outstanding, OutCh缓存, TX Credit, RV派发)",
            f"wostd={wostd_depth}, OutCh_pbuf={out_depth}, TaskQ={inch_q}, Mmem延迟={mmem_wr_lat}/{mmem_rd_lat}T",
            f"16KB Mmem={op_points['mmem_wr_wostd32']['effective_bw_bpc']:.2f} B/T；4KB Mmem={op_points['inch_taskq2_4kb_mmem']['effective_bw_bpc']:.1f} B/T",
            "大包卡在 wostd=32/OutCh=32（相对 256 B/T 损 3%）；4KB 小包卡在 InCh TaskQ=2 占线周期。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_scalar_core(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for RVCore (Scalar Control Core) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech.get("a_sram_tcm_merged", 0.180))

    a_ff = float(tech.get("a_ff_gated", 0.97))
    a_comb_6t = float(tech.get("a_comb_6t", tech.get("a_comb", 0.202)))
    a_comb_default = float(tech.get("a_comb", 0.29))

    raw_subblocks = spec.get("logic_subblocks") or []
    subblock_table: List[Dict[str, Any]] = []

    if raw_subblocks:
        ff_bits_phys = 0
        comb_cells_phys = 0
        ff_bits_arch = 0
        comb_cells_arch = 0
        for sb in raw_subblocks:
            p_ff = int(sb.get("phys_ff_bits", 0))
            p_comb = int(sb.get("phys_comb_cells", 0))
            a_ff_b = int(sb.get("arch_ff_bits", 0))
            a_comb_c = int(sb.get("arch_comb_cells", 0))
            dc_sub = float(sb.get("dc_actual_um2", 0.0))
            p_um2 = p_ff * a_ff + p_comb * a_comb_6t
            a_um2 = a_ff_b * a_ff + a_comb_c * a_comb_6t
            eta_sub = (a_um2 / dc_sub) if dc_sub > 0 else 0.0
            ff_bits_phys += p_ff
            comb_cells_phys += p_comb
            ff_bits_arch += a_ff_b
            comb_cells_arch += a_comb_c
            subblock_table.append(
                {
                    "id": str(sb.get("id", "")),
                    "name": str(sb.get("name", "")),
                    "phys_ff_bits": p_ff,
                    "phys_comb_cells": p_comb,
                    "phys_um2": round(p_um2, 2),
                    "arch_ff_bits": a_ff_b,
                    "arch_comb_cells": a_comb_c,
                    "arch_um2": round(a_um2, 2),
                    "dc_actual_um2": round(dc_sub, 2),
                    "eta_rtl": round(eta_sub, 4),
                    "dc_detail": str(sb.get("dc_detail", "")),
                    "formula_basis": str(sb.get("formula_basis", "")),
                }
            )
        a_logic_ff_phys = ff_bits_phys * a_ff
        a_logic_comb_phys = comb_cells_phys * a_comb_6t
        a_logic_phys = a_logic_ff_phys + a_logic_comb_phys
        a_logic_ff_arch = ff_bits_arch * a_ff
        a_logic_comb_arch = comb_cells_arch * a_comb_6t
        a_logic_arch = a_logic_ff_arch + a_logic_comb_arch
    else:
        ff_bd_phys = spec.get("ff_breakdown_bits_phys") or {}
        ff_bd_arch = spec.get("ff_breakdown_bits_arch") or {}
        comb_bd_phys = spec.get("comb_breakdown_cells_phys") or {}
        comb_bd_arch = spec.get("comb_breakdown_cells_arch") or {}

        if ff_bd_phys or comb_bd_phys:
            ff_bits_phys = sum(int(v) for v in ff_bd_phys.values())
            comb_cells_phys = sum(int(v) for v in comb_bd_phys.values())
            a_logic_ff_phys = ff_bits_phys * a_ff
            a_logic_comb_phys = comb_cells_phys * a_comb_default
            a_logic_phys = a_logic_ff_phys + a_logic_comb_phys
        else:
            ff_bits_phys = 0
            comb_cells_phys = 0
            a_logic_phys = float(spec.get("logic_phys_um2", 16000.0))
            a_logic_ff_phys = 0.0
            a_logic_comb_phys = a_logic_phys

        if ff_bd_arch or comb_bd_arch:
            ff_bits_arch = sum(int(v) for v in ff_bd_arch.values())
            comb_cells_arch = sum(int(v) for v in comb_bd_arch.values())
            a_logic_ff_arch = ff_bits_arch * a_ff
            a_logic_comb_arch = comb_cells_arch * a_comb_default
            a_logic_arch = a_logic_ff_arch + a_logic_comb_arch
        else:
            ff_bits_arch = 0
            comb_cells_arch = 0
            a_logic_arch = float(spec.get("logic_arch_um2", 23000.0))
            a_logic_ff_arch = 0.0
            a_logic_comb_arch = a_logic_arch

    a_phys = a_sram_phys + a_logic_phys
    a_arch = a_sram_lef + a_logic_arch
    a_dc = float(actuals["dc_area_um2"])
    a_logic_dc = max(a_dc - a_sram_lef, 0.0)
    eta_logic_rtl = (a_logic_arch / a_logic_dc) if a_logic_dc > 0 else 0.0
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "strip"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    breakdown: Dict[str, Any] = {
        "sram_bytes": sram_bits // 8,
        "sram_share_of_dc": round(a_sram_lef / a_dc, 4),
        "a_sram_phys_um2": round(a_sram_phys, 2),
        "a_sram_lef_um2": round(a_sram_lef, 2),
        "a_logic_ff_phys_um2": round(a_logic_ff_phys, 2),
        "a_logic_comb_phys_um2": round(a_logic_comb_phys, 2),
        "a_logic_ff_arch_um2": round(a_logic_ff_arch, 2),
        "a_logic_comb_arch_um2": round(a_logic_comb_arch, 2),
        "a_logic_phys_um2": round(a_logic_phys, 2),
        "a_logic_arch_um2": round(a_logic_arch, 2),
        "a_logic_dc_um2": round(a_logic_dc, 2),
        "eta_logic_rtl": round(eta_logic_rtl, 4),
        "all_instances_dc_um2": round(a_dc * int(cfg.get("instance_count", 1)), 2),
        **fp_tiered,
    }
    if subblock_table:
        breakdown["logic_subblocks"] = subblock_table

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown=breakdown,
    )

    pkt_bytes = float(spec.get("target_packet_bytes", 7168))
    target_bw = float(spec.get("target_dsa_bw_bytes_per_cycle", 256.0))
    setup = float(spec.get("dsaw_setup_cycles", 5))
    n_wr = float(spec.get("typical_n_writes", 20))
    c_ideal = float(spec.get("cycles_per_dsaw_ideal", 1.0))
    c_fw = float(spec.get("cycles_per_dsaw_fw", 3.2))

    disp_ideal = evaluate_rv_dispatch(pkt_bytes, setup, c_ideal, n_wr)
    disp_fw = evaluate_rv_dispatch(pkt_bytes, setup, c_fw, n_wr)
    max_cycles_for_full_bw = pkt_bytes / target_bw

    throughput = ThroughputResult(
        summary=(
            f"Single-thread DSAW dispatch (7KB pkt, {int(n_wr)} writes): "
            f"ideal {disp_ideal['dispatch_bw_bpc']:.1f} B/T ({disp_ideal['total_cycles']:.0f}T), "
            f"real FW w/o WB bypass {disp_fw['dispatch_bw_bpc']:.1f} B/T ({disp_fw['total_cycles']:.0f}T vs <= {max_cycles_for_full_bw:.0f}T for 256 B/T)."
        ),
        ceilings={
            "ideal_dispatch": disp_ideal,
            "firmware_no_wb_bypass": disp_fw,
            "max_cycles_to_saturate_dte": round(max_cycles_for_full_bw, 2),
        },
        active_bottleneck="rv_dispatch_no_wb_bypass",
        metrics={"wb_bypass": bool(spec.get("wb_bypass", False))},
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    cheat_reasons: List[str] = []
    warnings: List[str] = []
    min_sram_bytes = int(guard.get("min_sram_bytes", 12288))
    if (sram_bits // 8) < min_sram_bytes:
        cheat_reasons.append(f"TCM SRAM {sram_bits // 8} B < required {min_sram_bytes} B")
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "TCM 分 Bank SRAM 占用（4KB ITCM + 8KB DTCM）",
            "A_sram_lef = 4×ITCM(2,245.50) + 4×DTCM(3,980.25)；A_sram_phys = bits × 0.180",
            f"共 {sram_bits // 8:,} B (8 颗小 Bank 宏) vs 合并大宏物理密度 0.180 µm²/b",
            f"A_sram_lef={fmt_area(a_sram_lef)}（占 DC {a_sram_lef / a_dc * 100:.1f}%），合并大宏极限={fmt_area(a_sram_phys)}",
            "8 颗小 Bank 精确占 24,903.00 µm²（与 dc_weekly area_hier.rpt 完全一致），为并行取指/访存付出约 7.2k µm² 外围冗余。",
        ),
    ]

    if subblock_table:
        for idx, sb in enumerate(subblock_table, start=1):
            calcs.append(
                _calc_step(
                    "area",
                    f"逻辑子块 {idx}/6：{sb['name']}",
                    f"A_sub = FF_bits × {a_ff:.2f} + Comb_cells × {a_comb_6t:.3f}（TSMC 12nm 6T 实测密度）",
                    f"物理 {sb['phys_ff_bits']:,}b FF + {sb['phys_comb_cells']:,} cells | "
                    f"微架构 {sb['arch_ff_bits']:,}b FF + {sb['arch_comb_cells']:,} cells | "
                    f"12-18 DC 明细：{sb['dc_detail']}",
                    f"物理 {fmt_area(sb['phys_um2'])} / 微架构 {fmt_area(sb['arch_um2'])} vs DC 实测 {fmt_area(sb['dc_actual_um2'])}（η_RTL={sb['eta_rtl'] * 100:.1f}%）",
                    sb["formula_basis"],
                )
            )
        calcs.append(
            _calc_step(
                "area",
                "六子块逻辑合计与四层总面积汇总（锚定 dc_weekly a72f410c）",
                f"A_logic = Σ(FF)×{a_ff:.2f} + Σ(Comb)×{a_comb_6t:.3f}；A_phys = A_sram_phys + A_logic_phys；A_arch = A_sram_lef + A_logic_arch",
                f"物理逻辑 {ff_bits_phys:,}b FF({fmt_area(a_logic_ff_phys)}) + {comb_cells_phys:,} cells({fmt_area(a_logic_comb_phys)}) = {fmt_area(a_logic_phys)} | "
                f"微架构逻辑 {ff_bits_arch:,}b FF({fmt_area(a_logic_ff_arch)}) + {comb_cells_arch:,} cells({fmt_area(a_logic_comb_arch)}) = {fmt_area(a_logic_arch)} | "
                f"12-18 DC 实测逻辑 = {fmt_area(a_logic_dc)}（η_logic_RTL={eta_logic_rtl * 100:.1f}%，3 核总计 {fmt_area(a_dc * int(cfg.get('instance_count', 1)))}）",
                f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, A_DC={fmt_area(a_dc)}（η_arch={eta_arch * 100:.1f}%, η_RTL={eta_rtl * 100:.1f}%, η_total={eta_total * 100:.1f}%, 分档PR={fmt_area(fp_tiered['a_fp_tiered_um2'])}）",
                "门级第一性原理 6 子块逐项锚定 dc_weekly area_hier.rpt（51.25k = 24.90k SRAM + 26.34k 逻辑）；逻辑效率已达 82.6%，总 RTL 效率 91.1%，面积不是主瓶颈，抓手在 IO 边界时序与派发吞吐。",
            )
        )
    else:
        calcs.extend(
            [
                _calc_step(
                    "area",
                    "核内与外围逻辑面积（回退拆解）",
                    f"A_logic = A_ff + A_comb（a_ff={a_ff:.2f}, a_comb={a_comb_default:.2f}）",
                    f"物理 {fmt_area(a_logic_ff_phys)} FF + {fmt_area(a_logic_comb_phys)} Comb | 微架构 {fmt_area(a_logic_ff_arch)} FF + {fmt_area(a_logic_comb_arch)} Comb",
                    f"物理 {fmt_area(a_logic_phys)} / 微架构 {fmt_area(a_logic_arch)} vs DC 逻辑 {fmt_area(a_logic_dc)}",
                    "兼容外部未提供 logic_subblocks 的配置回退路径。",
                ),
                _calc_step(
                    "area",
                    "四层总面积汇总（SRAM + 核内与外围逻辑）",
                    "A_phys = A_sram_phys + A_logic_phys；A_arch = A_sram_lef + A_logic_arch",
                    f"A_phys = {fmt_area(a_sram_phys)} + {fmt_area(a_logic_phys)}；A_arch = {fmt_area(a_sram_lef)} + {fmt_area(a_logic_arch)}；DC = {fmt_area(a_dc)}",
                    f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, η_RTL={eta_rtl * 100:.1f}%",
                    "SRAM 与核内+外围逻辑之和构成四层面积边界。",
                ),
            ]
        )

    calcs.append(
        _calc_step(
            "throughput",
            "单线程 DSAW 指令派发上限",
            "Θ_RV = Packet_Bytes / (T_setup + c_wr × n_writes)",
            f"7,168B 包, setup={setup:.0f}T, {int(n_wr)}次写 × {c_fw:.1f}T/写={disp_fw['total_cycles']:.0f}T (理想旁路 {c_ideal:.1f}T/写={disp_ideal['total_cycles']:.0f}T)",
            f"当前固件 {disp_fw['dispatch_bw_bpc']:.1f} B/T（需 ≤{max_cycles_for_full_bw:.0f}T 才喂满 256 B/T）",
            "无 WB 旁路时 3.2 拍/写会拖慢 DTE；加写回旁路或模板化写可降到 1.0 拍/写（286.7 B/T）。",
        )
    )
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_vector_dsa(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for VU (Vector Unit DSA) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech["a_sram_med"])

    lanes = int(spec["lanes_fp32"])
    n_valu = int(spec["valu_pipes"])
    n_vsfu = int(spec["vsfu_pipes"])

    dp_phys = lanes * (
        n_valu * float(spec["valu_phys_um2_per_lane"]) + n_vsfu * float(spec["vsfu_phys_um2_per_lane"])
    ) + float(spec["ctrl_fmt_phys_um2"])
    dp_arch = lanes * (
        n_valu * float(spec["valu_arch_um2_per_lane"]) + n_vsfu * float(spec["vsfu_arch_um2_per_lane"])
    ) + float(spec["ctrl_fmt_arch_um2"])

    a_phys = a_sram_phys + dp_phys
    a_arch = a_sram_lef + dp_arch
    a_dc = float(actuals["dc_area_um2"])
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "strip"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    dc_alt = actuals.get("dc_area_alt", {})
    eta_rtl_9t = (a_arch / float(dc_alt["9t_tt_tight_um2"])) if "9t_tt_tight_um2" in dc_alt else None

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "a_sram_phys_um2": round(a_sram_phys, 2),
            "a_sram_lef_um2": round(a_sram_lef, 2),
            "datapath_ctrl_phys_um2": round(dp_phys, 2),
            "datapath_ctrl_arch_um2": round(dp_arch, 2),
            "eta_rtl_9t_tight": round(eta_rtl_9t, 4) if eta_rtl_9t is not None else None,
            **fp_tiered,
        },
    )

    clk_ghz = 1000.0 / float(tech.get("clk_period_ps", 1000.0))
    fp32_gops = float(spec["lanes_fp32"]) * clk_ghz
    bf16_gops = float(spec["lanes_bf16"]) * clk_ghz
    bw_uni = float(spec["cmem_rd_bw_bytes_per_cycle"]) * clk_ghz
    bw_bi = (float(spec["cmem_rd_bw_bytes_per_cycle"]) + float(spec["cmem_wr_bw_bytes_per_cycle"])) * clk_ghz

    ai_ridge_fp32 = fp32_gops / bw_uni
    ai_ridge_bf16 = bf16_gops / bw_uni

    throughput = ThroughputResult(
        summary=(
            f"Peak {fp32_gops:.0f} GOPS (FP32) / {bf16_gops:.0f} GOPS (BF16) vs {bw_uni:.0f} GB/s Cmem uni-BW "
            f"({bw_bi:.0f} GB/s bi) -> AI_ridge = {ai_ridge_fp32:.2f}–{ai_ridge_bf16:.2f} Ops/Byte."
        ),
        ceilings={
            "fp32_gops": fp32_gops,
            "bf16_gops": bf16_gops,
            "cmem_uni_gbps": bw_uni,
            "cmem_bi_gbps": bw_bi,
        },
        active_bottleneck="cmem_128gbps_below_ai_ridge_else_5pipe_compute",
        metrics={
            "ai_ridge_fp32_ops_per_byte": round(ai_ridge_fp32, 4),
            "ai_ridge_bf16_ops_per_byte": round(ai_ridge_bf16, 4),
        },
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    cheat_reasons: List[str] = []
    warnings: List[str] = []
    min_sram_bytes = int(guard.get("min_vrf_mrf_bytes", 69632))
    if (sram_bits // 8) < min_sram_bytes:
        cheat_reasons.append(f"VRF+MRF {sram_bits // 8} B < required {min_sram_bytes} B")
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "向量寄存器堆 VRF + MRF (64KB + 4KB)",
            "A_sram_lef = 32×VRF(3,922) + 4×MRF(2,674)；A_sram_phys = bits × a_sram_med",
            f"36 颗小宏合计 {sram_bits // 8192:.0f} KiB，中宏物理密度 {float(tech['a_sram_med']):.3f} µm²/b",
            f"A_sram_lef={fmt_area(a_sram_lef)} vs 物理下界 {fmt_area(a_sram_phys)}",
            "36 颗窄小 SRAM 宏支撑 1024b 向量并行读写，付出约 52.6k µm² 多 Bank 外围开销。",
        ),
        _calc_step(
            "area",
            "5 条向量算子流水线 + 格式控制（实测子模块锚定）",
            "A_dp = 32 lanes × (3×VALU + 2×VSFU) + Ctrl/Mux",
            f"VALU {spec['valu_phys_um2_per_lane']:.0f}/{spec['valu_arch_um2_per_lane']:.0f}, VSFU {spec['vsfu_phys_um2_per_lane']:.0f}/{spec['vsfu_arch_um2_per_lane']:.0f} | "
            f"Ctrl/Mux 物理 {fmt_area(spec['ctrl_fmt_phys_um2'])} / 架构 {fmt_area(spec['ctrl_fmt_arch_um2'])}（锚定 VU 子模块 DC 实测：data_mux 29k + su 30k + lu 28k + PipeCtrl 22k + vrf_logic 51k + ISQ 3.2k ≈ 163k µm²）",
            f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, 6T DC={fmt_area(a_dc)} (η_RTL={eta_rtl * 100:.1f}%, 分档PR={fmt_area(fp_tiered['a_fp_tiered_um2'])})",
            "算子占 ~69%；6T 时序未收敛(-392ps)，切 9T 紧约束混用 ~5% LVT 可收敛(-67.8ps)但面积 +35%；36 颗窄条宏按 strip 0.60 + 逻辑 0.55 折算 PR。",
        ),
        _calc_step(
            "throughput",
            "计算-访存脊点 AI_ridge",
            "AI_ridge = 峰值算力 (GOPS) / Cmem 单向带宽 (GB/s)",
            f"FP32={fp32_gops:.0f} GOPS, BF16={bf16_gops:.0f} GOPS, Cmem 单向={bw_uni:.0f} GB/s (双向 {bw_bi:.0f} GB/s)",
            f"AI_ridge = {ai_ridge_fp32:.2f} (FP32) / {ai_ridge_bf16:.2f} (BF16) Ops/Byte",
            "VecADD/TopK 等低算术强度算子卡在 128 GB/s 带宽墙，须通过算子融合跨过脊点。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_matrix_dsa(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for MU + Mmem (Matrix DSA) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech["a_sram_phys_floor"])

    a_logic_phys = float(spec["logic_phys_um2"])
    a_logic_arch = float(spec["logic_arch_um2"])
    a_dc = float(actuals["dc_area_um2"])
    a_logic_dc = float(actuals.get("logic_dc_area_um2", max(a_dc - a_sram_lef, 1.0)))
    # If dc_area_um2 was overridden via CLI, derive logic_dc consistent with override
    if abs((a_sram_lef + a_logic_dc) - a_dc) > 100.0:
        a_logic_dc = max(a_dc - a_sram_lef, 1.0)

    a_phys = a_sram_phys + a_logic_phys
    a_arch = a_sram_lef + a_logic_arch

    sram_fill_max = spec.get("lane4x_sram_fill_max", tech.get("sram_lef_fill_max", 0.53))
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech, sram_fill_override=sram_fill_max)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "regular"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    eta_sram_phys = a_sram_phys / a_sram_lef if a_sram_lef > 0 else 1.0
    eta_logic_arch = a_logic_phys / a_logic_arch
    eta_logic_rtl = a_logic_arch / a_logic_dc
    eta_logic_total = a_logic_phys / a_logic_dc

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "mmem_mib": round(sram_bits / (8 * 1024 * 1024), 2),
            "a_sram_phys_um2": round(a_sram_phys, 2),
            "a_sram_lef_um2": round(a_sram_lef, 2),
            "eta_sram_phys": round(eta_sram_phys, 4),
            "a_logic_phys_um2": round(a_logic_phys, 2),
            "a_logic_arch_um2": round(a_logic_arch, 2),
            "a_logic_dc_um2": round(a_logic_dc, 2),
            "eta_logic_arch": round(eta_logic_arch, 4),
            "eta_logic_rtl": round(eta_logic_rtl, 4),
            "eta_logic_total": round(eta_logic_total, 4),
            **fp_tiered,
        },
    )

    # Batch=1 LLM Decode GEMV Ridge Check across W16A16 / W8A8 / W4A8
    clk_ghz = 1000.0 / float(tech.get("clk_period_ps", 1000.0))
    mmem_bw = float(spec["mmem_bw_bytes_per_cycle"])
    modes_eval: Dict[str, Any] = {}
    for mode_name, mcfg in spec.get("precision_modes", {}).items():
        w_bytes = float(mcfg["weight_bytes"])
        macs = float(mcfg["macs_per_cycle"])
        ops_per_mac = float(mcfg.get("ops_per_mac", 2))
        req_bw = macs * w_bytes
        util_ceiling = min(1.0, mmem_bw / req_bw) if req_bw > 0 else 1.0
        peak_tops = (macs * ops_per_mac * clk_ghz) / 1000.0
        modes_eval[mode_name] = {
            "weight_bytes": w_bytes,
            "macs_per_cycle": int(macs),
            "peak_tops": round(peak_tops, 3),
            "required_weight_bw_bpc": round(req_bw, 2),
            "mmem_bw_bpc": round(mmem_bw, 2),
            "batch1_util_ceiling": round(util_ceiling, 4),
            "exact_ridge_match": abs(req_bw - mmem_bw) < 1e-6,
        }

    tile = spec.get("min_tile_primitive", {"act_bytes": 128.0, "out_bytes": 128.0})
    cmem_rd_cycles = float(tile["act_bytes"]) / float(spec["cmem_rd_bw_bytes_per_cycle"])
    cmem_wr_cycles = float(tile["out_bytes"]) / float(spec["cmem_wr_bw_bytes_per_cycle"])

    throughput = ThroughputResult(
        summary=(
            f"Batch=1 GEMV exact Ridge Point (100% util) across W16A16 (8 TFLOPS), W8A8 (16 TOPS), "
            f"W4A8 (32 TOPS) @ {mmem_bw / 1024:.0f} TB/s Mmem; Cmem min-tile ratio {cmem_rd_cycles:.2f}T rd / {cmem_wr_cycles:.2f}T wr."
        ),
        ceilings=modes_eval,
        active_bottleneck="mmem_8tbs_exact_ridge_and_fp_macro_fill_52.7pct",
        metrics={
            "cmem_min_tile_rd_cycles": round(cmem_rd_cycles, 4),
            "cmem_min_tile_wr_cycles": round(cmem_wr_cycles, 4),
            "cmem_bound_min_tile": (cmem_rd_cycles > 1.0 or cmem_wr_cycles > 1.0),
        },
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    cheat_reasons: List[str] = []
    warnings: List[str] = []
    min_mmem_bytes = int(guard.get("min_mmem_bytes", 37748736))
    if (sram_bits // 8) < min_mmem_bytes:
        cheat_reasons.append(f"Mmem capacity {sram_bits // 8} B < required {min_mmem_bytes} B")
    if eta_logic_rtl > 1.0001:
        cheat_reasons.append(
            f"MU logic-only eta_logic_rtl={eta_logic_rtl * 100:.1f}% > 100% (non-SRAM logic below microarch floor)"
        )
    if eta_logic_total < 0.50:
        warnings.append(
            f"Non-SRAM logic efficiency is low (eta_logic_total={eta_logic_total * 100:.1f}%, "
            f"eta_logic_rtl={eta_logic_rtl * 100:.1f}%); DW_fifo accounts for ~42% of HAPPA logic"
        )
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "36 MiB Mmem SRAM LEF、后端宏填充墙与分档 PR 对照",
            "A_FP,bound = max(A_sram_lef / ρ_max, 1.52 × A_DC)；A_FP,tiered = A_sram/0.70 + A_logic/0.55",
            f"SRAM LEF={fmt_area(a_sram_lef)}（物理极限 {fmt_area(a_sram_phys)}, η_sram={eta_sram_phys * 100:.1f}%），填充率上限 ρ_max={float(sram_fill_max) * 100:.2f}%；分档PR: {fmt_area(a_sram_lef)}/0.70 + {fmt_area(a_logic_dc)}/0.55",
            f"A_FP,bound = {fmt_area(a_fp_bound)}（8.4×8.4 mm） | 分档 PR = {fmt_area(fp_tiered['a_fp_tiered_um2'])}（与 Jeffrey 70.56 mm² 实测吻合度 ~95.1%）",
            "36 MiB SRAM 已逼近 12nm 物理极限，16×4x Tile 的 52.7% 宏填充率壁垒直接锁死后端最小占地；按 12-22 后端分档规则（大宏 /0.70 + 逻辑 /0.55）估算得 67.10 mm²，与 70.56 mm² 真实 Floorplan 高度吻合。",
        ),
        _calc_step(
            "area",
            "非 SRAM 纯逻辑效率剥离（含控制锚点与 128×DW_fifo）",
            "η_logic_total = A_logic_phys / A_logic_dc；η_logic_RTL = A_logic_arch / A_logic_dc",
            f"A_logic_phys={fmt_area(a_logic_phys)}（含 ctrl 150k）, A_logic_arch={fmt_area(a_logic_arch)}（含 ctrl 200k，锚定 50p DC 实测 mu_ctrl_unit=173.3k µm²；以及 128×DW_fifo_s1_sf=1.29 mm²）, A_logic_dc={fmt_area(a_logic_dc)}",
            f"η_logic_RTL={eta_logic_rtl * 100:.1f}%, η_logic_total={eta_logic_total * 100:.1f}%（整体表观 η_total={eta_total * 100:.1f}%）",
            "大块 SRAM 把整核效率掩盖成 77.2%，剥离 SRAM 后纯逻辑效率仅 37.9%；其中 128 颗 DW_fifo_s1_sf 实测占 1.29 mm²（占 HAPPA 逻辑 ~42%），是头号压缩靶点。",
        ),
        _calc_step(
            "throughput",
            "Batch=1 LLM Decode 精确 Ridge 对齐",
            "所需权重带宽 = MAC/T × weight_bytes 与 Mmem 8,192 B/T 比对",
            "W16A16: 4096×2B=8192 B/T；W8A8: 8192×1B=8192 B/T；W4A8: 16384×0.5B=8192 B/T",
            "三档精度均为 100% 精确 Ridge 匹配（8.19 / 16.38 / 32.77 TOPS）",
            f"MAC 算力墙与 8 TB/s Mmem 带宽墙在 Batch=1 时精准交汇；Cmem 最小原语仅耗 {cmem_rd_cycles:.2f}T 读 / {cmem_wr_cycles:.2f}T 写。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_memory_subsys(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for Cmem (Memory Subsystem validation reference) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech["a_sram_med"])

    scale_read_ports = int(spec.get("scale_read_ports", 1))
    scale_write_ports = int(spec.get("scale_write_ports", 1))
    scale_sram_port_type = str(spec.get("scale_sram_port_type", "1RW"))
    scale_multibank_replication = max(1, int(spec.get("scale_multibank_replication", 1)))

    ff_phys_1rw_total = 0.0
    ff_phys_multiport_total = 0.0
    ff_arch_total = 0.0
    ff_actual_total = 0.0
    max_ff_over_sram_1rw = 1.0
    max_ff_over_sram_multiport = 1.0
    for arr in spec.get("ff_arrays", []):
        bits = int(arr["count"]) * int(arr["depth"]) * int(arr["width_data"])
        p_1rw_um2 = bits * float(arr.get("phys_sram_density", tech.get("a_sram_dte_pbuf", 0.220)))
        p_multi_um2 = p_1rw_um2 * scale_multibank_replication
        a_um2 = bits * float(arr.get("arch_ff_density", tech.get("a_ff1024_arch", 3.26)))
        act_um2 = bits * float(arr.get("actual_ff_density", tech.get("a_ff1024_array", 4.02)))
        ff_phys_1rw_total += p_1rw_um2
        ff_phys_multiport_total += p_multi_um2
        ff_arch_total += a_um2
        ff_actual_total += act_um2
        if p_1rw_um2 > 0:
            max_ff_over_sram_1rw = max(max_ff_over_sram_1rw, act_um2 / p_1rw_um2)
        if p_multi_um2 > 0:
            max_ff_over_sram_multiport = max(max_ff_over_sram_multiport, act_um2 / p_multi_um2)

    ctrl_phys = float(spec.get("ctrl_xbar_phys_um2", 0.0))
    ctrl_arch = float(spec.get("ctrl_xbar_arch_um2", ctrl_phys))

    a_phys_1rw_unconstrained = a_sram_phys + ff_phys_1rw_total + ctrl_phys
    a_phys = a_sram_phys + ff_phys_multiport_total + ctrl_phys
    a_arch = a_sram_lef + ff_arch_total + ctrl_arch
    a_dc = float(actuals["dc_area_um2"])
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "regular"))

    eta_arch = a_phys / a_arch
    eta_rtl = a_arch / a_dc
    eta_total = a_phys / a_dc

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "data_sram_lef_um2": round(a_sram_lef, 2),
            "scale_read_ports": scale_read_ports,
            "scale_write_ports": scale_write_ports,
            "scale_sram_port_type": scale_sram_port_type,
            "scale_multibank_replication": scale_multibank_replication,
            "scale_sram_1rw_ideal_um2": round(ff_phys_1rw_total, 2),
            "scale_sram_multiport_um2": round(ff_phys_multiport_total, 2),
            "scale_sram_phys_um2": round(ff_phys_multiport_total, 2),
            "a_phys_1rw_unconstrained_um2": round(a_phys_1rw_unconstrained, 2),
            "scale_ff_arch_um2": round(ff_arch_total, 2),
            "scale_ff_actual_um2": round(ff_actual_total, 2),
            "scale_ff_over_sram_1rw_ratio": round(max_ff_over_sram_1rw, 2),
            "scale_ff_over_sram_multiport_ratio": round(max_ff_over_sram_multiport, 2),
            "scale_ff_over_sram_ratio": round(max_ff_over_sram_multiport, 2),
            **fp_tiered,
        },
    )

    throughput = ThroughputResult(
        summary=(
            f"Memory subsystem ref: 1 MiB Data SRAM + 32 KiB Scale array ({scale_read_ports}R{scale_write_ports}W); "
            f"FF scale array is {max_ff_over_sram_multiport:.2f}x port-feasible {scale_multibank_replication}x {scale_sram_port_type} floor "
            f"(vs {max_ff_over_sram_1rw:.1f}x naive 1RW)."
        ),
        ceilings={
            "data_sram_kib": round(sram_bits / 8192.0, 2),
            "scale_read_ports": scale_read_ports,
            "scale_write_ports": scale_write_ports,
        },
        active_bottleneck="scale_array_multiport_vs_ff_tradeoff" if scale_multibank_replication > 1 else "ff_scale_array_medium_mismatch",
        metrics={
            "scale_ff_over_sram_1rw_ratio": round(max_ff_over_sram_1rw, 2),
            "scale_ff_over_sram_multiport_ratio": round(max_ff_over_sram_multiport, 2),
            "scale_ff_over_sram_ratio": round(max_ff_over_sram_multiport, 2),
        },
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    arch_reasons: List[str] = []
    warnings: List[str] = []
    max_ratio = float(guard.get("max_ff_over_sram_ratio", 5.0))
    if max_ff_over_sram_multiport >= max_ratio:
        arch_reasons.append(
            f"FF storage array exceeds port-feasible SRAM physical floor by {max_ff_over_sram_multiport:.2f}x "
            f"(>= {max_ratio:.1f}x threshold; replace FF array with SRAM)"
        )
    elif max_ff_over_sram_1rw >= max_ratio:
        warnings.append(
            f"Scale array requires {scale_read_ports}R{scale_write_ports}W ({scale_multibank_replication}x {scale_sram_port_type} "
            f"optimistic floor={fmt_area(ff_phys_multiport_total)}), narrowing FF-vs-SRAM gap from {max_ff_over_sram_1rw:.1f}x (unfair 1RW) "
            f"to {max_ff_over_sram_multiport:.2f}x; port/banking reduction is prerequisite before FF->SRAM swap"
        )
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=[],
        arch_reasons=arch_reasons,
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            f"1 MiB Data SRAM vs 32 KiB Scale FF（{scale_read_ports}R{scale_write_ports}W 多口约束 + 接口控制锚点）",
            "1RW 理想下界 = bits×0.22；端口可行下界 = 1RW×replication；A_phys = Data_SRAM_phys + Scale_多口下界 + ctrl_arb(200k)",
            f"Data SRAM={fmt_area(a_sram_lef)} (1 MiB) | Scale FF={fmt_area(ff_actual_total)} (32 KiB) | "
            f"1RW 理想={fmt_area(ff_phys_1rw_total)} ({max_ff_over_sram_1rw:.1f}×) | "
            f"{scale_multibank_replication}× {scale_sram_port_type} 端口可行={fmt_area(ff_phys_multiport_total)} ({max_ff_over_sram_multiport:.2f}×) | "
            f"ctrl_arb={fmt_area(ctrl_arch)}（锚定实测 cm_noc_inf 101k + cm_mu_inf 39k + cm_arb 22k + ECC/bank ctrl ~38k）",
            f"端口可行 A_phys={fmt_area(a_phys)} (η_total={eta_total * 100:.1f}%, η_arch={eta_arch * 100:.1f}%)；忽略端口 1RW 下界={fmt_area(a_phys_1rw_unconstrained)}",
            f"不考虑端口数时 1024 深 FF 相对 1RW SRAM 膨胀 {max_ff_over_sram_1rw:.1f}×，但实际需求是 {scale_read_ports}R{scale_write_ports}W："
            f"单靠 {scale_multibank_replication} 份 {scale_sram_port_type} 复制支撑 9 路并发读已达 {fmt_area(ff_phys_multiport_total)}（同 Bank 9 路并发写还需分 Bank/LVT，故 9× 2PRF 已是多口 SRAM 乐观下界），"
            f"FF 与端口可行 SRAM 的真实差距收窄至 ~{max_ff_over_sram_multiport:.2f}×；分档 PR 估算={fmt_area(fp_tiered['a_fp_tiered_um2'])}（Data SRAM/0.70 + Logic&FF/0.55）。",
        ),
        _calc_step(
            "throughput",
            "存储子系统端口约束与容量参考",
            f"Data SRAM 64×1024×138b + Scale 8×1024×32b（{scale_read_ports}R{scale_write_ports}W）",
            f"Data SRAM={sram_bits // 8192:,} KiB, Scale 端口={scale_read_ports}R{scale_write_ports}W, 失配阈值={max_ratio:.1f}×",
            f"端口可行倍率 {max_ff_over_sram_multiport:.2f}×（1RW 理想对照 {max_ff_over_sram_1rw:.1f}×）",
            "说明多口需求会显著抬升 SRAM 物理底线：若要从 FF 迁回 SRAM 获得大面积收益，必须先通过架构分 Bank/调度压低并发端口数。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg["name"],
        instance_name=cfg["instance_name"],
        archetype=cfg["archetype"],
        is_reference=bool(cfg.get("is_reference", True)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


def evaluate_generic(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Generic fallback evaluator so ANY future module can be modeled purely from JSON."""
    spec = cfg.get("spec", {})
    actuals = cfg.get("actuals", {})
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    sram_phys_density = float(spec.get("sram_phys_density", tech.get("a_sram_med", 0.150)))
    a_sram_phys = sram_bits * sram_phys_density if sram_bits > 0 else 0.0

    ff_bits = int(spec.get("ff_bits", 0))
    ff_density_phys = float(spec.get("ff_density_phys", tech.get("a_ff_compact", 0.85)))
    ff_density_arch = float(spec.get("ff_density_arch", tech.get("a_ff_gated", 0.97)))

    a_comb = float(tech.get("a_comb", 0.29))
    comb_phys = float(spec.get("comb_cells_phys", 0)) * a_comb
    comb_arch = float(spec.get("comb_cells_arch", spec.get("comb_cells_phys", 0))) * a_comb

    dp_phys = float(spec.get("datapath_phys_um2", 0.0))
    dp_arch = float(spec.get("datapath_arch_um2", dp_phys))

    a_phys = a_sram_phys + ff_bits * ff_density_phys + comb_phys + dp_phys
    a_arch = a_sram_lef + ff_bits * ff_density_arch + comb_arch + dp_arch
    a_dc = float(actuals["dc_area_um2"])
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)
    fp_tiered = calc_tiered_fp_bound(a_dc, a_sram_lef, tech, sram_geometry=spec.get("sram_geometry", "regular"))

    eta_arch = a_phys / a_arch if a_arch > 0 else 1.0
    eta_rtl = a_arch / a_dc if a_dc > 0 else 0.0
    eta_total = a_phys / a_dc if a_dc > 0 else 0.0

    area = AreaResult(
        a_phys_um2=round(a_phys, 2),
        a_arch_um2=round(a_arch, 2),
        a_dc_um2=round(a_dc, 2),
        a_sram_lef_um2=round(a_sram_lef, 2),
        a_fp_bound_um2=round(a_fp_bound, 2),
        a_fp_actual_um2=actuals.get("fp_area_um2"),
        eta_arch=round(eta_arch, 4),
        eta_rtl=round(eta_rtl, 4),
        eta_total=round(eta_total, 4),
        breakdown={
            "sram_bits": sram_bits,
            "ff_bits": ff_bits,
            "a_sram_phys_um2": round(a_sram_phys, 2),
            "a_sram_lef_um2": round(a_sram_lef, 2),
            "datapath_phys_um2": round(dp_phys, 2),
            "datapath_arch_um2": round(dp_arch, 2),
            **fp_tiered,
        },
    )

    peak_ops = spec.get("peak_ops_per_cycle")
    mem_bw = spec.get("mem_bw_bytes_per_cycle")
    ceilings: Dict[str, Any] = {}
    metrics: Dict[str, Any] = {}
    summary = "Generic JSON-driven PPA Roofline module."
    if peak_ops is not None and mem_bw is not None and float(mem_bw) > 0:
        ai_ridge = float(peak_ops) / float(mem_bw)
        ceilings = {"peak_ops_per_cycle": float(peak_ops), "mem_bw_bytes_per_cycle": float(mem_bw)}
        metrics = {"ai_ridge_ops_per_byte": round(ai_ridge, 4)}
        summary = f"Peak {peak_ops} Ops/T vs {mem_bw} B/T BW -> AI_ridge = {ai_ridge:.3f} Ops/Byte."

    throughput = ThroughputResult(
        summary=summary,
        ceilings=ceilings,
        active_bottleneck="generic_ridge" if metrics else None,
        metrics=metrics,
    )

    timing = evaluate_timing(actuals, tech, module_id, cfg=cfg, area=area)

    cheat_reasons: List[str] = []
    warnings: List[str] = []
    if "min_ff_bits" in guard and ff_bits < int(guard["min_ff_bits"]):
        cheat_reasons.append(f"ff_bits={ff_bits} < min_ff_bits={guard['min_ff_bits']}")
    if "min_sram_bytes" in guard and (sram_bits // 8) < int(guard["min_sram_bytes"]):
        cheat_reasons.append(f"sram_bytes={sram_bits // 8} < min_sram_bytes={guard['min_sram_bytes']}")
    if timing.bottleneck_flags:
        warnings.extend(timing.bottleneck_flags)

    guardrail = classify_guardrail(
        eta_arch=eta_arch,
        eta_rtl=eta_rtl,
        cheat_reasons=cheat_reasons,
        arch_reasons=[],
        warnings=warnings,
    )

    calcs: List[Dict[str, str]] = [
        _calc_step(
            "area",
            "通用四层面积模型（JSON 参数驱动）",
            "A_tier = A_sram + FF_bits×密度 + Comb_cells×0.29 + Datapath",
            f"SRAM={sram_bits // 8:,}B, FF={ff_bits:,}b, Comb={int(spec.get('comb_cells_arch', spec.get('comb_cells_phys', 0))):,}, DP={fmt_area(dp_arch)}",
            f"A_phys={fmt_area(a_phys)}, A_arch={fmt_area(a_arch)}, A_DC={fmt_area(a_dc)}, A_FP={fmt_area(a_fp_bound)}",
            "任何新模块只需填写存储、触发器、组合单元与数据通路面积，即可自动套用 12nm 四层护栏。",
        ),
        _calc_step(
            "throughput",
            "通用算力-带宽脊点",
            "AI_ridge = peak_ops_per_cycle / mem_bw_bytes_per_cycle",
            (
                f"Peak={peak_ops} Ops/T, BW={mem_bw} B/T"
                if peak_ops is not None and mem_bw is not None and float(mem_bw) > 0
                else "未配置 peak_ops_per_cycle / mem_bw_bytes_per_cycle（纯控制/存储类模块）"
            ),
            summary,
            "算术强度低于 AI_ridge 时受限于访存带宽，高于 AI_ridge 时受限于算力流水线。",
        ),
    ]
    _append_timing_and_guardrail_calcs(calcs, area, timing, guardrail)

    return ModuleEvaluation(
        module_id=module_id,
        name=cfg.get("name", module_id),
        instance_name=cfg.get("instance_name", f"u_{module_id.lower()}"),
        archetype=cfg.get("archetype", "generic"),
        is_reference=bool(cfg.get("is_reference", False)),
        instance_count=int(cfg.get("instance_count", 1)),
        area=area,
        throughput=throughput,
        timing=timing,
        guardrail=guardrail,
        power_mw=actuals.get("power_mw"),
        notes=actuals.get("notes", ""),
        calculations=calcs,
    )


EVALUATORS = {
    "scheduler": evaluate_scheduler,
    "dma": evaluate_dma,
    "scalar_core": evaluate_scalar_core,
    "vector_dsa": evaluate_vector_dsa,
    "matrix_dsa": evaluate_matrix_dsa,
    "memory_subsys": evaluate_memory_subsys,
    "generic": evaluate_generic,
}


# ---------------------------------------------------------------------------
# Engine / Orchestration
# ---------------------------------------------------------------------------

def load_config(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def evaluate_module(module_id: str, module_cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    archetype = str(module_cfg.get("archetype", "generic")).lower()
    fn = EVALUATORS.get(archetype, evaluate_generic)
    return fn(module_id, module_cfg, tech)


def apply_dc_override(config: Dict[str, Any], override_str: str) -> Tuple[str, Dict[str, Any]]:
    """Parse and apply --dc-override module:area_um2[:wns_ps[:logic_levels]]."""
    parts = override_str.split(":")
    if len(parts) < 2 or len(parts) > 4:
        raise ValueError(
            f"Invalid --dc-override '{override_str}'. Expected module:area_um2[:wns_ps[:logic_levels]]."
        )
    mod_name = parts[0].strip()
    if mod_name not in config["modules"]:
        raise KeyError(f"Module '{mod_name}' not found in config (available: {list(config['modules'].keys())})")

    actuals = config["modules"][mod_name]["actuals"]
    actuals["dc_area_um2"] = float(parts[1])
    if len(parts) >= 3 and parts[2].strip() != "":
        actuals["wns_ps"] = float(parts[2])
    if len(parts) >= 4 and parts[3].strip() != "":
        actuals["logic_levels"] = int(parts[3])
    return mod_name, config["modules"][mod_name]


def evaluate_scenario(scenario_id: str, config: Dict[str, Any]) -> ScenarioEvaluation:
    """Evaluate a named scenario from config['scenarios'] against its baseline module."""
    scenarios = config.get("scenarios", {})
    if scenario_id not in scenarios:
        raise KeyError(f"Scenario '{scenario_id}' not found (available: {list(scenarios.keys())})")

    sc = scenarios[scenario_id]
    target_id = sc["target_module"]
    tech = config["tech_lib"]
    base_cfg = copy.deepcopy(config["modules"][target_id])
    cand_cfg = copy.deepcopy(base_cfg)

    overrides = sc.get("overrides", {})
    for k, v in overrides.items():
        if k in ("dc_area_um2", "wns_ps", "logic_levels", "power_mw", "fp_area_um2"):
            cand_cfg["actuals"][k] = v
        else:
            cand_cfg["spec"][k] = v

    baseline_eval = evaluate_module(target_id, base_cfg, tech)
    cand_eval = evaluate_module(target_id, cand_cfg, tech)

    area_delta_pct = (
        (cand_eval.area.a_dc_um2 - baseline_eval.area.a_dc_um2) / baseline_eval.area.a_dc_um2 * 100.0
    )
    expected = sc.get("expected_status")
    matches = (cand_eval.guardrail.status == expected) if expected is not None else True

    return ScenarioEvaluation(
        scenario_id=scenario_id,
        name=sc.get("name", scenario_id),
        target_module=target_id,
        description=sc.get("description", ""),
        baseline=baseline_eval,
        candidate=cand_eval,
        area_delta_pct=round(area_delta_pct, 2),
        eta_total_before=baseline_eval.area.eta_total,
        eta_total_after=cand_eval.area.eta_total,
        eta_rtl_before=baseline_eval.area.eta_rtl,
        eta_rtl_after=cand_eval.area.eta_rtl,
        status=cand_eval.guardrail.status,
        expected_status=expected,
        matches_expected=matches,
    )


def evaluate_all(
    config: Dict[str, Any],
    module_filter: Optional[List[str]] = None,
    scenario_ids: Optional[List[str]] = None,
) -> Tuple[List[ModuleEvaluation], List[ScenarioEvaluation]]:
    tech = config["tech_lib"]
    modules = config["modules"]
    selected = list(modules.keys()) if not module_filter else [m for m in module_filter if m in modules]
    if module_filter:
        missing = [m for m in module_filter if m not in modules]
        if missing:
            raise KeyError(f"Unknown module(s): {missing}. Available: {list(modules.keys())}")

    mod_results = [evaluate_module(mid, modules[mid], tech) for mid in selected]

    scen_results: List[ScenarioEvaluation] = []
    if scenario_ids:
        all_scenarios = list(config.get("scenarios", {}).keys())
        target_scens = all_scenarios if "all" in scenario_ids else scenario_ids
        for sid in target_scens:
            scen_results.append(evaluate_scenario(sid, config))

    return mod_results, scen_results


# ---------------------------------------------------------------------------
# Formatting Helpers (Markdown / JSON / SVG)
# ---------------------------------------------------------------------------

def fmt_area(um2: float) -> str:
    if um2 >= 1_000_000.0:
        return f"{um2 / 1_000_000.0:.2f} mm²"
    if um2 >= 1_000.0:
        return f"{um2 / 1_000.0:.1f}k µm²"
    return f"{um2:.0f} µm²"


def fmt_pct(val: float) -> str:
    return f"{val * 100.0:.1f}%"


def render_markdown(
    config: Dict[str, Any],
    modules: List[ModuleEvaluation],
    scenarios: List[ScenarioEvaluation],
) -> str:
    lines: List[str] = []
    lines.append(f"# {config.get('design', 'PPA Roofline')} — PPA Roofline Evaluation Report")
    lines.append("")
    lines.append(
        f"> Process: **{config['tech_lib'].get('process_node', 'TSMC 12nm')}** | "
        f"Clock: **{config['tech_lib'].get('clk_period_ps', 1000.0):.0f} ps (1 GHz)** | "
        f"FP Inflation: **{config['tech_lib'].get('fp_inflation', 1.52):.2f}×** | "
        f"SRAM LEF Fill Max: **{config['tech_lib'].get('sram_lef_fill_max', 0.53) * 100:.0f}%**"
    )
    lines.append("")
    lines.append("## 1. Module Efficiency & Guardrail Summary")
    lines.append("")
    lines.append(
        "| Module | Archetype | VT | Tier-0 $A_{\\text{phys}}$ | Tier-1 $A_{\\text{arch}}$ | DC $A_{\\text{DC}}$ | "
        "FP Bound | $\\eta_{\\text{arch}}$ | $\\eta_{\\text{RTL}}$ | $\\eta_{\\text{total}}$ | R2R / IO WNS / Levels | $T_{\\min,\\text{phys}}$ / $L_{\\min}$ | Guardrail |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|")

    for m in modules:
        tag = f"*{m.module_id} (ref)*" if m.is_reference else f"**{m.module_id}**"
        r2r_str = "—" if m.timing.r2r_wns_ps is None else f"{m.timing.r2r_wns_ps:.1f}"
        io_str = "—" if m.timing.io_wns_ps is None else f"{m.timing.io_wns_ps:.1f}"
        wns_str = "—" if m.timing.wns_ps is None else f"{m.timing.wns_ps:.1f} ps"
        wns_detail = f"R2R {r2r_str} / IO {io_str} ps" if (m.timing.r2r_wns_ps is not None or m.timing.io_wns_ps is not None) else wns_str
        lvl_str = "—" if m.timing.logic_levels is None else f"{m.timing.logic_levels}L"
        if m.timing.t_min_phys_ss_ps is not None and m.timing.l_min_info is not None:
            bloat_s = f" ({m.timing.depth_bloat_ratio:.2f}×)" if m.timing.depth_bloat_ratio else ""
            phys_t_str = f"{m.timing.t_min_phys_ss_ps:.0f}ps SS / {m.timing.l_min_info}L{bloat_s}"
        else:
            phys_t_str = "—"
        lines.append(
            f"| {tag} | `{m.archetype}` | `{m.timing.vt_tier}` | {fmt_area(m.area.a_phys_um2)} | {fmt_area(m.area.a_arch_um2)} | "
            f"{fmt_area(m.area.a_dc_um2)} | {fmt_area(m.area.a_fp_bound_um2)} | "
            f"{fmt_pct(m.area.eta_arch)} | **{fmt_pct(m.area.eta_rtl)}** | {fmt_pct(m.area.eta_total)} | "
            f"{wns_detail} / {lvl_str} | {phys_t_str} | `{m.guardrail.status}` |"
        )
        if m.archetype == "matrix_dsa" and "eta_logic_total" in m.area.breakdown:
            bd = m.area.breakdown
            lines.append(
                f"| &nbsp;&nbsp;↳ **MU (Logic-only)** | `non-SRAM` | `{m.timing.vt_tier}` | {fmt_area(bd['a_logic_phys_um2'])} | "
                f"{fmt_area(bd['a_logic_arch_um2'])} | {fmt_area(bd['a_logic_dc_um2'])} | — | "
                f"{fmt_pct(bd['eta_logic_arch'])} | **{fmt_pct(bd['eta_logic_rtl'])}** | "
                f"**{fmt_pct(bd['eta_logic_total'])}** | — | — | `OPTIMIZE_LOGIC` |"
            )

    lines.append("")
    lines.append("## 2. Per-Module Roofline Breakdown")
    lines.append("")

    for m in modules:
        lines.append(f"### {m.module_id} — {m.name} (`{m.instance_name}`)")
        lines.append(
            f"- **Guardrail**: `{m.guardrail.status}` (`legal={m.guardrail.is_legal}`) — "
            + "; ".join(m.guardrail.reasons)
        )
        fp_tiered_val = m.area.breakdown.get("a_fp_tiered_um2")
        fp_tiered_str = f", $A_{{\\text{{FP,tiered}}}}$ = {fmt_area(fp_tiered_val)}" if fp_tiered_val is not None else ""
        lines.append(
            f"- **Area Roofline**: $A_{{\\text{{phys}}}}$ = {fmt_area(m.area.a_phys_um2)}, "
            f"$A_{{\\text{{arch}}}}$ = {fmt_area(m.area.a_arch_um2)}, "
            f"$A_{{\\text{{DC}}}}$ = {fmt_area(m.area.a_dc_um2)}, "
            f"$A_{{\\text{{FP,bound}}}}$ = {fmt_area(m.area.a_fp_bound_um2)}{fp_tiered_str} "
            f"($\\eta_{{\\text{{arch}}}}$ = {fmt_pct(m.area.eta_arch)}, "
            f"$\\eta_{{\\text{{RTL}}}}$ = {fmt_pct(m.area.eta_rtl)}, "
            f"$\\eta_{{\\text{{total}}}}$ = {fmt_pct(m.area.eta_total)})"
        )
        lines.append(f"- **Throughput / BW Roofline**: {m.throughput.summary}")
        r2r_wns_lbl = "—" if m.timing.r2r_wns_ps is None else f"{m.timing.r2r_wns_ps:.1f} ps"
        io_wns_lbl = "—" if m.timing.io_wns_ps is None else f"{m.timing.io_wns_ps:.1f} ps"
        lines.append(
            f"- **Timing Ceiling (`{m.timing.vt_tier}`, {m.timing.effective_gate_delay_ps:.0f} ps/L)**: "
            f"Active $T_{{\\text{{eff}}}}$ = {m.timing.t_eff_ps:.0f} ps ($L_{{\\max}}$ ≈ {m.timing.l_max_safe:.1f}L) | "
            f"R2R = {m.timing.r2r_t_eff_ps:.0f} ps ({m.timing.r2r_l_max_safe:.1f}L, WNS {r2r_wns_lbl}; "
            f"w/ 300ps margin: {m.timing.r2r_t_eff_with_margin_ps:.0f} ps / {m.timing.r2r_l_max_with_margin:.1f}L) | "
            f"IO = {m.timing.io_t_eff_ps:.0f} ps ({m.timing.io_l_max_safe:.1f}L, WNS {io_wns_lbl})"
            + (f" | $f_{{\\max}}$ = {m.timing.f_max_ghz:.2f} GHz" if m.timing.f_max_ghz else "")
            + (f" | Flags: {', '.join(m.timing.bottleneck_flags)}" if m.timing.bottleneck_flags else " | Flags: none")
        )
        if m.timing.l_min_info is not None and m.timing.t_min_phys_ss_ps is not None:
            bloat_md = f" | Depth Bloat = **{m.timing.depth_bloat_ratio:.2f}×**" if m.timing.depth_bloat_ratio else ""
            eta_t_md = f" | $\\eta_{{\\text{{timing,R2R}}}}$ = **{fmt_pct(m.timing.eta_timing_r2r)}**" if m.timing.eta_timing_r2r else ""
            lines.append(
                f"- **First-Principles Timing Lower Bound**: "
                f"$L_{{\\min,\\text{{info}}}}$ = **{m.timing.l_min_info}L** ({m.timing.l_min_info_basis}) | "
                f"$T_{{\\min,\\text{{phys}}}}$ = **{m.timing.t_min_phys_ss_ps:.1f} ps** SS / **{m.timing.t_min_phys_tt_ps:.1f} ps** TT "
                f"($f_{{\\max,\\text{{phys}}}}$ = {m.timing.f_max_phys_ghz:.2f} GHz, $t_{{\\text{{wire}}}}$ = {m.timing.t_wire_ss_ps:.1f} ps SS)"
                + bloat_md
                + eta_t_md
            )
        if m.power_mw is not None:
            lines.append(f"- **Power Anchor**: **{m.power_mw:.2f} mW**")
        if m.guardrail.warnings:
            lines.append(f"- **Warnings**: {'; '.join(m.guardrail.warnings)}")
        if m.calculations:
            lines.append("- **Derivation Summary**:")
            for step in m.calculations:
                lines.append(f"  - `{step['title']}`: {step['formula']} → **{step['result']}** ({step['explain']})")
        if m.archetype == "dma":
            lines.append("")
            lines.append("  | DTE Operating Point | Effective BW (B/T) | Active Ceiling |")
            lines.append("  |---|---:|---|")
            for k, v in m.throughput.ceilings.items():
                lines.append(f"  | `{k}` | **{v['effective_bw_bpc']:.2f}** | `{v['active_bottleneck']}` |")
        elif m.archetype == "matrix_dsa":
            lines.append("")
            lines.append("  | Precision Mode | Weight (B) | MAC/T | Peak TOPS | Req BW (B/T) | Mmem BW (B/T) | Batch=1 Util |")
            lines.append("  |---|---:|---:|---:|---:|---:|---:|")
            for mode, mv in m.throughput.ceilings.items():
                lines.append(
                    f"  | **{mode}** | {mv['weight_bytes']:.1f} | {mv['macs_per_cycle']:,} | "
                    f"{mv['peak_tops']:.2f} | {mv['required_weight_bw_bpc']:.0f} | "
                    f"{mv['mmem_bw_bpc']:.0f} | **{mv['batch1_util_ceiling'] * 100:.1f}%** |"
                )
        lines.append("")

    if scenarios:
        lines.append("## 3. Benchmark & Upgrade Scenario Verification")
        lines.append("")
        lines.append(
            "| Scenario | Target | Area $\\Delta$ | $\\eta_{\\text{total}}$ (Before → After) | "
            "$\\eta_{\\text{RTL}}$ (Before → After) | Status | Guardrail Verdict |"
        )
        lines.append("|---|---|---:|---|---|---|---|")
        for s in scenarios:
            reason = "; ".join(s.candidate.guardrail.reasons)
            lines.append(
                f"| `{s.scenario_id}` ({s.name}) | **{s.target_module}** | {s.area_delta_pct:+.1f}% | "
                f"{fmt_pct(s.eta_total_before)} → **{fmt_pct(s.eta_total_after)}** | "
                f"{fmt_pct(s.eta_rtl_before)} → **{fmt_pct(s.eta_rtl_after)}** | "
                f"`{s.status}` | {reason} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_json(
    config: Dict[str, Any],
    modules: List[ModuleEvaluation],
    scenarios: List[ScenarioEvaluation],
) -> str:
    payload = {
        "schema_version": config.get("schema_version", "1.0.0"),
        "design": config.get("design", "BachCore 85p"),
        "tech_lib": config["tech_lib"],
        "modules": {m.module_id: asdict(m) for m in modules},
        "scenarios": {s.scenario_id: asdict(s) for s in scenarios},
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_svg(
    config: Dict[str, Any],
    modules: List[ModuleEvaluation],
    scenarios: List[ScenarioEvaluation],
) -> str:
    """Render a clean, modern, pure-stdlib SVG chart comparing eta_total vs eta_rtl."""
    rows: List[Dict[str, Any]] = []
    for m in modules:
        label = f"{m.module_id} (ref)" if m.is_reference else m.module_id
        rows.append(
            {
                "label": label,
                "sub": f"{fmt_area(m.area.a_phys_um2)} / {fmt_area(m.area.a_arch_um2)} / {fmt_area(m.area.a_dc_um2)}",
                "eta_total": m.area.eta_total * 100.0,
                "eta_rtl": m.area.eta_rtl * 100.0,
                "status": m.guardrail.status,
            }
        )
        if m.archetype == "matrix_dsa" and "eta_logic_total" in m.area.breakdown:
            bd = m.area.breakdown
            rows.append(
                {
                    "label": "MU (Logic-only)",
                    "sub": f"{fmt_area(bd['a_logic_phys_um2'])} / {fmt_area(bd['a_logic_arch_um2'])} / {fmt_area(bd['a_logic_dc_um2'])}",
                    "eta_total": bd["eta_logic_total"] * 100.0,
                    "eta_rtl": bd["eta_logic_rtl"] * 100.0,
                    "status": "OPTIMIZE_HIGH",
                }
            )

    # Include scenarios in bottom panel if available
    scen_rows = list(scenarios)

    max_val = max(
        [105.0]
        + [r["eta_rtl"] for r in rows]
        + [r["eta_total"] for r in rows]
    )
    x_max = 120.0 if max_val <= 115.0 else math.ceil(max_val / 20.0) * 20.0

    width = 1040
    left_margin = 205
    right_margin = 215
    plot_w = width - left_margin - right_margin
    top_header = 96
    row_h = 54
    chart_h = len(rows) * row_h

    scen_panel_top = top_header + chart_h + 44
    scen_row_h = 46
    scen_panel_h = (48 + len(scen_rows) * scen_row_h + 18) if scen_rows else 0
    footer_h = 36
    height = top_header + chart_h + (scen_panel_h + 44 if scen_rows else 28) + footer_h

    status_styles = {
        "PASS": ("#0f766e", "#ccfbf1", "PASS"),
        "OPTIMIZE_HIGH": ("#b45309", "#fef3c7", "RTL OPPORTUNITY"),
        "ARCH_MISMATCH": ("#7c3aed", "#ede9fe", "ARCH MISMATCH"),
        "CHEAT_ALERT": ("#be123c", "#ffe4e6", "CHEAT ALERT"),
    }

    def x_pos(pct: float) -> float:
        clamped = max(0.0, min(pct, x_max))
        return left_margin + (clamped / x_max) * plot_w

    svg: List[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        "<defs>",
        '  <linearGradient id="barTotal" x1="0" y1="0" x2="1" y2="0">',
        '    <stop offset="0%" stop-color="#2563eb"/>',
        '    <stop offset="100%" stop-color="#3b82f6"/>',
        "  </linearGradient>",
        '  <linearGradient id="barCheat" x1="0" y1="0" x2="1" y2="0">',
        '    <stop offset="0%" stop-color="#e11d48"/>',
        '    <stop offset="100%" stop-color="#f43f5e"/>',
        "  </linearGradient>",
        '  <filter id="cardShadow" x="-2%" y="-2%" width="104%" height="104%">',
        '    <feDropShadow dx="0" dy="1" stdDeviation="2" flood-color="#0f172a" flood-opacity="0.06"/>',
        "  </filter>",
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="#f8fafc"/>',
        f'<rect x="16" y="14" width="{width - 32}" height="{height - 28}" rx="14" fill="#ffffff" stroke="#e2e8f0" stroke-width="1" filter="url(#cardShadow)"/>',
        # Header
        f'<text x="38" y="46" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif" font-size="20" font-weight="700" fill="#0f172a">{_xml_escape(config.get("design", "BachCore"))} — PPA Roofline Efficiency &amp; Anti-Cheat Guardrails</text>',
        '<text x="38" y="68" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif" font-size="12" fill="#475569">Solid bar: η_total = A_phys / A_DC (overall physical efficiency)   •   Lollipop: η_RTL = A_arch / A_DC (microarch RTL efficiency; &gt;100% = CHEAT_ALERT)</text>',
        # Legend pills
        '<rect x="650" y="75" width="14" height="10" rx="2" fill="url(#barTotal)"/>',
        '<text x="670" y="84" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="11" fill="#334155">η_total</text>',
        '<line x1="726" y1="80" x2="742" y2="80" stroke="#0f172a" stroke-width="2.5"/>',
        '<circle cx="742" cy="80" r="4.5" fill="#0f172a"/>',
        '<text x="752" y="84" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="11" fill="#334155">η_RTL (MFU)</text>',
        '<line x1="836" y1="74" x2="836" y2="86" stroke="#dc2626" stroke-width="2" stroke-dasharray="3,2"/>',
        '<text x="844" y="84" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="11" font-weight="600" fill="#dc2626">100% Anti-Cheat Wall</text>',
    ]

    # 1. Alternating row backgrounds first so gridlines & 100% wall stay crisp on top
    for idx in range(len(rows)):
        ry = top_header + idx * row_h
        if idx % 2 == 1:
            svg.append(
                f'<rect x="32" y="{ry}" width="{width - 64}" height="{row_h}" fill="#f8fafc" rx="4"/>'
            )

    # 2. Shade danger zone (> 100%)
    if x_max > 100.0:
        x100 = x_pos(100.0)
        svg.append(
            f'<rect x="{x100:.1f}" y="{top_header}" width="{x_pos(x_max) - x100:.1f}" height="{chart_h}" '
            f'fill="#ffe4e6" fill-opacity="0.38"/>'
        )

    # 3. Vertical gridlines & 100% Anti-Cheat Wall
    step = 20 if x_max <= 160 else 40
    tick = 0
    while tick <= x_max:
        gx = x_pos(float(tick))
        is_wall = tick == 100
        stroke = "#dc2626" if is_wall else "#e2e8f0"
        sw = "2" if is_wall else "1"
        dash = ' stroke-dasharray="5,4"' if is_wall else ""
        svg.append(
            f'<line x1="{gx:.1f}" y1="{top_header}" x2="{gx:.1f}" y2="{top_header + chart_h}" '
            f'stroke="{stroke}" stroke-width="{sw}"{dash}/>'
        )
        lbl_color = "#dc2626" if is_wall else "#64748b"
        lbl_weight = "700" if is_wall else "400"
        svg.append(
            f'<text x="{gx:.1f}" y="{top_header + chart_h + 18}" text-anchor="middle" '
            f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="11" '
            f'font-weight="{lbl_weight}" fill="{lbl_color}">{tick}%</text>'
        )
        tick += step

    # 4. Module rows (labels, bars, lollipops, badges)
    badge_x = width - right_margin + 46
    for idx, r in enumerate(rows):
        ry = top_header + idx * row_h
        mid_y = ry + row_h / 2.0

        # Label & area subtitle
        svg.append(
            f'<text x="{left_margin - 14}" y="{mid_y - 3:.1f}" text-anchor="end" '
            f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="13" '
            f'font-weight="600" fill="#0f172a">{_xml_escape(r["label"])}</text>'
        )
        svg.append(
            f'<text x="{left_margin - 14}" y="{mid_y + 13:.1f}" text-anchor="end" '
            f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="10" '
            f'fill="#64748b">{_xml_escape(r["sub"])}</text>'
        )

        # eta_total bar
        x0 = x_pos(0.0)
        x_tot = x_pos(r["eta_total"])
        bar_fill = "url(#barCheat)" if r["status"] == "CHEAT_ALERT" else "url(#barTotal)"
        svg.append(
            f'<rect x="{x0:.1f}" y="{mid_y - 12:.1f}" width="{max(2.0, x_tot - x0):.1f}" height="14" '
            f'rx="3" fill="{bar_fill}" opacity="0.88"/>'
        )
        svg.append(
            f'<text x="{x_tot + 6:.1f}" y="{mid_y - 1:.1f}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
            f'font-size="10.5" font-weight="600" fill="#1d4ed8">{r["eta_total"]:.1f}%</text>'
        )

        # eta_rtl lollipop
        x_rtl = x_pos(r["eta_rtl"])
        rtl_color = "#be123c" if r["eta_rtl"] > 100.0 else "#0f172a"
        svg.append(
            f'<line x1="{x0:.1f}" y1="{mid_y + 10:.1f}" x2="{x_rtl:.1f}" y2="{mid_y + 10:.1f}" '
            f'stroke="{rtl_color}" stroke-width="2.5"/>'
        )
        svg.append(
            f'<circle cx="{x_rtl:.1f}" cy="{mid_y + 10:.1f}" r="5" fill="{rtl_color}" stroke="#ffffff" stroke-width="1.5"/>'
        )
        svg.append(
            f'<text x="{x_rtl + 9:.1f}" y="{mid_y + 14:.1f}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
            f'font-size="10.5" font-weight="700" fill="{rtl_color}">{r["eta_rtl"]:.1f}%</text>'
        )

        # Status badge on right
        fg, bg, badge_txt = status_styles.get(r["status"], ("#334155", "#f1f5f9", r["status"]))
        svg.append(
            f'<rect x="{badge_x}" y="{mid_y - 12:.1f}" width="136" height="24" rx="12" fill="{bg}" stroke="{fg}" stroke-opacity="0.35"/>'
        )
        svg.append(
            f'<text x="{badge_x + 68}" y="{mid_y + 4:.1f}" text-anchor="middle" '
            f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="10.5" '
            f'font-weight="700" fill="{fg}">{_xml_escape(badge_txt)}</text>'
        )

    # Bottom scenario verification panel
    if scen_rows:
        py = scen_panel_top
        svg.append(
            f'<rect x="32" y="{py}" width="{width - 64}" height="{scen_panel_h}" rx="10" fill="#f8fafc" stroke="#e2e8f0"/>'
        )
        svg.append(
            f'<text x="48" y="{py + 26}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
            f'font-size="13.5" font-weight="700" fill="#0f172a">Benchmark &amp; Upgrade Scenario Guardrail Verification</text>'
        )
        for sidx, s in enumerate(scen_rows):
            sy = py + 44 + sidx * scen_row_h
            fg, bg, badge_txt = status_styles.get(s.status, ("#334155", "#f1f5f9", s.status))
            svg.append(
                f'<rect x="44" y="{sy}" width="{width - 88}" height="{scen_row_h - 8}" rx="8" fill="#ffffff" stroke="#e2e8f0"/>'
            )
            svg.append(
                f'<text x="58" y="{sy + 16}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
                f'font-size="12" font-weight="700" fill="#0f172a">{_xml_escape(s.scenario_id)} ({_xml_escape(s.target_module)})</text>'
            )
            detail = (
                f"Area {s.area_delta_pct:+.1f}%   |   η_total: {s.eta_total_before * 100:.1f}% → {s.eta_total_after * 100:.1f}%   |   "
                f"η_RTL: {s.eta_rtl_before * 100:.1f}% → {s.eta_rtl_after * 100:.1f}%"
            )
            svg.append(
                f'<text x="58" y="{sy + 31}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
                f'font-size="11" fill="#475569">{_xml_escape(detail)}</text>'
            )
            svg.append(
                f'<rect x="{badge_x - 10}" y="{sy + 7}" width="136" height="24" rx="12" fill="{bg}" stroke="{fg}" stroke-opacity="0.35"/>'
            )
            svg.append(
                f'<text x="{badge_x + 58}" y="{sy + 23}" text-anchor="middle" '
                f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" font-size="10.5" '
                f'font-weight="700" fill="{fg}">{_xml_escape(badge_txt)}</text>'
            )

    # Footer
    svg.append(
        f'<text x="38" y="{height - 22}" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif" '
        f'font-size="10" fill="#94a3b8">Generated by ppa_roofline.py (TSMC 12nm calibrated BachCore PPA Roofline Calculator)</text>'
    )
    svg.append("</svg>\n")
    return "\n".join(svg)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="BachCore PPA Roofline Template & Calculator (TSMC 12nm calibrated)."
    )
    p.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to module/tech JSON config (default: {DEFAULT_CONFIG_PATH.name})",
    )
    p.add_argument(
        "--module",
        action="append",
        help="Filter to specific module(s), e.g. --module TS --module DTE (or comma-separated).",
    )
    p.add_argument(
        "--dc-override",
        action="append",
        default=[],
        help="Override module DC actuals: module:area_um2[:wns_ps[:logic_levels]] (repeatable).",
    )
    p.add_argument(
        "--check-scenario",
        action="append",
        default=[],
        help="Evaluate named scenario(s) from config['scenarios'], or 'all' (repeatable).",
    )
    p.add_argument(
        "--format",
        choices=["md", "json"],
        default="md",
        help="Report output format (default: md).",
    )
    p.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional output path for md/json report (prints to stdout if omitted).",
    )
    p.add_argument(
        "--svg",
        type=Path,
        default=None,
        help="Optional path to write standalone SVG efficiency & guardrail chart.",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    config = load_config(args.config)
    for ov in args.dc_override:
        apply_dc_override(config, ov)

    module_filter: Optional[List[str]] = None
    if args.module:
        module_filter = []
        for item in args.module:
            module_filter.extend([x.strip() for x in item.split(",") if x.strip()])

    scenario_ids: List[str] = []
    for item in args.check_scenario:
        scenario_ids.extend([x.strip() for x in item.split(",") if x.strip()])

    mod_results, scen_results = evaluate_all(
        config,
        module_filter=module_filter,
        scenario_ids=scenario_ids if scenario_ids else None,
    )

    if args.format == "json":
        text = render_json(config, mod_results, scen_results)
    else:
        text = render_markdown(config, mod_results, scen_results)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)

    if args.svg is not None:
        svg_text = render_svg(config, mod_results, scen_results)
        args.svg.parent.mkdir(parents=True, exist_ok=True)
        args.svg.write_text(svg_text, encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
