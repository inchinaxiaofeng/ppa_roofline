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


def evaluate_timing(actuals: Dict[str, Any], tech: Dict[str, Any], module_id: str) -> TimingResult:
    """Compute effective timing window, safe logic level ceiling, and bottleneck flags."""
    clk_ps = float(tech.get("clk_period_ps", 1000.0))
    su_ps = float(actuals.get("su_delay_ps", tech.get("signoff_su_ps", 300.0)))
    io_ps = float(actuals.get("io_delay_ps", 0.0))
    gate_ps = float(tech.get("ss_gate_delay_ps", 30.0))
    ss_over_tt = float(tech.get("corner_tmin_ss_over_tt", 1.71))

    t_eff_ps = clk_ps - su_ps - io_ps
    l_max_safe = t_eff_ps / gate_ps if gate_ps > 0 else 0.0

    wns_ps = actuals.get("wns_ps")
    logic_levels = actuals.get("logic_levels")
    corner = str(actuals.get("corner", "ss_cold")).lower()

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
    a_comb_phys = float(spec["comb_cells_phys"]) * a_comb
    a_comb_arch = float(spec["comb_cells_arch"]) * a_comb

    a_phys = a_seq_min + a_comb_phys
    a_arch = a_seq_min + a_comb_arch
    a_dc = float(actuals["dc_area_um2"])
    a_sram_lef, _ = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)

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
            "a_comb_phys_um2": round(a_comb_phys, 2),
            "a_comb_arch_um2": round(a_comb_arch, 2),
        },
    )

    trig_lat = int(spec.get("trigger_latency_cycles", 5))
    throughput = ThroughputResult(
        summary=f"Control-plane scheduler: {spec['num_users']} streams, {spec['num_tasks']} Task LUT, {trig_lat}T trigger latency into DTE InCh.",
        ceilings={"trigger_latency_cycles": trig_lat, "ack_channels": spec.get("ack_channels", 6)},
        active_bottleneck="combinational_depth_and_trigger_latency",
        metrics={"num_users": spec["num_users"], "num_tasks": spec["num_tasks"]},
    )

    timing = evaluate_timing(actuals, tech, module_id)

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

    timing = evaluate_timing(actuals, tech, module_id)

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
    )


def evaluate_scalar_core(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for RVCore (Scalar Control Core) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech.get("a_sram_tcm_merged", 0.180))

    a_phys = a_sram_phys + float(spec["logic_phys_um2"])
    a_arch = a_sram_lef + float(spec["logic_arch_um2"])
    a_dc = float(actuals["dc_area_um2"])
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)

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
            "sram_bytes": sram_bits // 8,
            "sram_share_of_dc": round(a_sram_lef / a_dc, 4),
            "a_sram_phys_um2": round(a_sram_phys, 2),
            "a_sram_lef_um2": round(a_sram_lef, 2),
            "all_instances_dc_um2": round(a_dc * int(cfg.get("instance_count", 1)), 2),
        },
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

    timing = evaluate_timing(actuals, tech, module_id)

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

    timing = evaluate_timing(actuals, tech, module_id)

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

    timing = evaluate_timing(actuals, tech, module_id)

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
    )


def evaluate_memory_subsys(module_id: str, cfg: Dict[str, Any], tech: Dict[str, Any]) -> ModuleEvaluation:
    """Evaluator for Cmem (Memory Subsystem validation reference) archetype."""
    spec = cfg["spec"]
    actuals = cfg["actuals"]
    guard = cfg.get("guardrails", {})

    a_sram_lef, sram_bits = calc_sram_macros_summary(spec.get("sram_macros", []))
    a_sram_phys = sram_bits * float(tech["a_sram_med"])

    ff_phys_total = 0.0
    ff_arch_total = 0.0
    ff_actual_total = 0.0
    max_ff_over_sram = 1.0
    for arr in spec.get("ff_arrays", []):
        bits = int(arr["count"]) * int(arr["depth"]) * int(arr["width_data"])
        p_um2 = bits * float(arr.get("phys_sram_density", tech.get("a_sram_dte_pbuf", 0.220)))
        a_um2 = bits * float(arr.get("arch_ff_density", tech.get("a_ff1024_arch", 3.26)))
        act_um2 = bits * float(arr.get("actual_ff_density", tech.get("a_ff1024_array", 4.02)))
        ff_phys_total += p_um2
        ff_arch_total += a_um2
        ff_actual_total += act_um2
        if p_um2 > 0:
            max_ff_over_sram = max(max_ff_over_sram, act_um2 / p_um2)

    ctrl_phys = float(spec.get("ctrl_xbar_phys_um2", 0.0))
    ctrl_arch = float(spec.get("ctrl_xbar_arch_um2", ctrl_phys))

    a_phys = a_sram_phys + ff_phys_total + ctrl_phys
    a_arch = a_sram_lef + ff_arch_total + ctrl_arch
    a_dc = float(actuals["dc_area_um2"])
    a_fp_bound = calc_fp_bound(a_dc, a_sram_lef, tech)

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
            "scale_sram_phys_um2": round(ff_phys_total, 2),
            "scale_ff_arch_um2": round(ff_arch_total, 2),
            "scale_ff_actual_um2": round(ff_actual_total, 2),
            "scale_ff_over_sram_ratio": round(max_ff_over_sram, 2),
        },
    )

    throughput = ThroughputResult(
        summary=(
            f"Memory subsystem ref: 1 MiB Data SRAM + 32 KiB Scale array; "
            f"FF scale array is {max_ff_over_sram:.1f}x SRAM physical floor."
        ),
        ceilings={"data_sram_kib": round(sram_bits / 8192.0, 2)},
        active_bottleneck="ff_scale_array_medium_mismatch",
        metrics={"scale_ff_over_sram_ratio": round(max_ff_over_sram, 2)},
    )

    timing = evaluate_timing(actuals, tech, module_id)

    arch_reasons: List[str] = []
    warnings: List[str] = []
    max_ratio = float(guard.get("max_ff_over_sram_ratio", 5.0))
    if max_ff_over_sram >= max_ratio:
        arch_reasons.append(
            f"FF storage array exceeds SRAM physical floor by {max_ff_over_sram:.1f}x "
            f"(>= {max_ratio:.1f}x threshold; replace FF array with SRAM)"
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

    timing = evaluate_timing(actuals, tech, module_id)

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
        "| Module | Archetype | Tier-0 $A_{\\text{phys}}$ | Tier-1 $A_{\\text{arch}}$ | DC $A_{\\text{DC}}$ | "
        "FP Bound | $\\eta_{\\text{arch}}$ | $\\eta_{\\text{RTL}}$ | $\\eta_{\\text{total}}$ | WNS / Levels | Guardrail |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|")

    for m in modules:
        tag = f"*{m.module_id} (ref)*" if m.is_reference else f"**{m.module_id}**"
        wns_str = "—" if m.timing.wns_ps is None else f"{m.timing.wns_ps:.1f} ps"
        lvl_str = "—" if m.timing.logic_levels is None else f"{m.timing.logic_levels}L"
        lines.append(
            f"| {tag} | `{m.archetype}` | {fmt_area(m.area.a_phys_um2)} | {fmt_area(m.area.a_arch_um2)} | "
            f"{fmt_area(m.area.a_dc_um2)} | {fmt_area(m.area.a_fp_bound_um2)} | "
            f"{fmt_pct(m.area.eta_arch)} | **{fmt_pct(m.area.eta_rtl)}** | {fmt_pct(m.area.eta_total)} | "
            f"{wns_str} / {lvl_str} | `{m.guardrail.status}` |"
        )
        if m.archetype == "matrix_dsa" and "eta_logic_total" in m.area.breakdown:
            bd = m.area.breakdown
            lines.append(
                f"| &nbsp;&nbsp;↳ **MU (Logic-only)** | `non-SRAM` | {fmt_area(bd['a_logic_phys_um2'])} | "
                f"{fmt_area(bd['a_logic_arch_um2'])} | {fmt_area(bd['a_logic_dc_um2'])} | — | "
                f"{fmt_pct(bd['eta_logic_arch'])} | **{fmt_pct(bd['eta_logic_rtl'])}** | "
                f"**{fmt_pct(bd['eta_logic_total'])}** | — | `OPTIMIZE_LOGIC` |"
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
        lines.append(
            f"- **Area Roofline**: $A_{{\\text{{phys}}}}$ = {fmt_area(m.area.a_phys_um2)}, "
            f"$A_{{\\text{{arch}}}}$ = {fmt_area(m.area.a_arch_um2)}, "
            f"$A_{{\\text{{DC}}}}$ = {fmt_area(m.area.a_dc_um2)}, "
            f"$A_{{\\text{{FP,bound}}}}$ = {fmt_area(m.area.a_fp_bound_um2)} "
            f"($\\eta_{{\\text{{arch}}}}$ = {fmt_pct(m.area.eta_arch)}, "
            f"$\\eta_{{\\text{{RTL}}}}$ = {fmt_pct(m.area.eta_rtl)}, "
            f"$\\eta_{{\\text{{total}}}}$ = {fmt_pct(m.area.eta_total)})"
        )
        lines.append(f"- **Throughput / BW Roofline**: {m.throughput.summary}")
        lines.append(
            f"- **Timing Ceiling**: $T_{{\\text{{eff}}}}$ = {m.timing.t_eff_ps:.0f} ps, "
            f"$L_{{\\max}}$ ≈ {m.timing.l_max_safe:.1f} levels"
            + (f", $f_{{\\max}}$ = {m.timing.f_max_ghz:.2f} GHz" if m.timing.f_max_ghz else "")
            + (f", Flags: {', '.join(m.timing.bottleneck_flags)}" if m.timing.bottleneck_flags else ", Flags: none")
        )
        if m.power_mw is not None:
            lines.append(f"- **Power Anchor**: **{m.power_mw:.2f} mW**")
        if m.guardrail.warnings:
            lines.append(f"- **Warnings**: {'; '.join(m.guardrail.warnings)}")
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
