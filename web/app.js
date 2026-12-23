/* ==========================================================================
   BachCore PPA Roofline Interactive Web Dashboard (Vanilla ES6+ · Zero Deps)
   Works seamlessly with web_server.py (Live Python Engine) or statically via
   web/static_bootstrap.json (Static Client Mode with exact JS formula fallback).
   ========================================================================== */

(() => {
  "use strict";

  // -------------------------------------------------------------------------
  // Global State
  // -------------------------------------------------------------------------
  const state = {
    engine: "loading", // "python" | "static"
    config: null,
    report: null,
    scenarios: null,
    metadata: null,
    activeTab: "overview",
    ladderMode: "log", // "log" | "norm"
    selectedModule: "DTE",
    calcFilterGroup: "all", // "all" | "area" | "timing" | "throughput" | "guardrail"
    timingPrefs: {}, // { [moduleId]: { vt_tier, use_signoff_margin, same_cycle_contention } }
    liveModuleEval: {}, // cached /api/evaluate override results per module
    muPrecision: "W8A8",
    rvIoMode: "tight", // "tight" (0.50/0.10) | "relaxed" (0.20/0.05)
    rvCalc: { packetBytes: 7168, nWrites: 20, setupCycles: 5, wbBypass: false },
    dteParams: {
      target: "mmem",
      n_rv_writes: 1,
      rv_cycles_per_write: 1.0,
      taskq_in: 2,
      wostd: 32,
      outch_pbuf: 32,
      tx_credit: 16,
      credit_return_d: 6,
      in_buf_depth: 32,
      packet_bytes: 4096,
    },
    dteSweepData: null,
    sandboxModule: "DTE",
    sandboxResult: null,
    customResult: null,
  };

  // -------------------------------------------------------------------------
  // Formatting & DOM Utilities
  // -------------------------------------------------------------------------
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtArea(um2) {
    if (um2 == null || Number.isNaN(Number(um2))) return "—";
    const v = Number(um2);
    if (Math.abs(v) >= 1e6) return `${(v / 1e6).toFixed(2)} mm²`;
    if (Math.abs(v) >= 1e3) return `${(v / 1e3).toFixed(1)}k µm²`;
    return `${v.toFixed(0)} µm²`;
  }

  function fmtPct(val, digits = 1) {
    if (val == null || Number.isNaN(Number(val))) return "—";
    return `${(Number(val) * 100).toFixed(digits)}%`;
  }

  function fmtSigned(val, unit = "", digits = 1) {
    if (val == null || Number.isNaN(Number(val))) return "—";
    const n = Number(val);
    const sign = n > 0 ? "+" : "";
    return `${sign}${n.toFixed(digits)}${unit}`;
  }

  function statusBadge(status) {
    return `<span class="badge badge-${escHtml(status)}">${escHtml(status)}</span>`;
  }

  function statusLabelZh(status) {
    const map = {
      PASS: "合法通过",
      OPTIMIZE_HIGH: "高 ROI 优化空间",
      ARCH_MISMATCH: "架构/存储介质错配",
      CHEAT_ALERT: "防作弊告警 (违规)",
    };
    return map[status] || status;
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  // Tooltip controller
  const tooltipEl = $("#chart-tooltip");
  function showTooltip(evt, html) {
    tooltipEl.innerHTML = html;
    tooltipEl.hidden = false;
    positionTooltip(evt);
  }
  function positionTooltip(evt) {
    const pad = 14;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const rect = tooltipEl.getBoundingClientRect();
    let left = evt.clientX + pad;
    let top = evt.clientY + pad;
    if (left + rect.width > vw - 10) left = evt.clientX - rect.width - pad;
    if (top + rect.height > vh - 10) top = evt.clientY - rect.height - pad;
    tooltipEl.style.left = `${Math.max(8, left)}px`;
    tooltipEl.style.top = `${Math.max(8, top)}px`;
  }
  function hideTooltip() {
    tooltipEl.hidden = true;
  }

  function bindTooltipTargets(container) {
    $$("[data-tt]", container).forEach((el) => {
      el.addEventListener("mouseenter", (e) => showTooltip(e, el.getAttribute("data-tt")));
      el.addEventListener("mousemove", positionTooltip);
      el.addEventListener("mouseleave", hideTooltip);
    });
  }

  // -------------------------------------------------------------------------
  // Client-Side JS Physics Fallback (Exact parity with ppa_roofline.py)
  // Used when opened statically without web_server.py
  // -------------------------------------------------------------------------
  const SWEEP_PACKETS = [512, 1024, 2048, 4096, 8192, 16384, 32768];

  function jsCalcSramSummary(macros = []) {
    let area = 0;
    let bits = 0;
    for (const m of macros) {
      if (Array.isArray(m) && m.length >= 4) {
        area += m[0] * m[3];
        bits += m[0] * m[1] * m[2];
      } else {
        area += Number(m.count) * Number(m.area_um2);
        bits += Number(m.count) * Number(m.depth) * Number(m.width_data);
      }
    }
    return [area, bits];
  }

  function jsCalcFpBound(aDc, aSramLef, tech, fillOverride = null) {
    const rho = Number(fillOverride || tech.sram_lef_fill_max || 0.53);
    const fpInf = Number(tech.fp_inflation || 1.52);
    const sramBound = aSramLef > 0 && rho > 0 ? aSramLef / rho : 0;
    return Math.max(sramBound, fpInf * aDc);
  }

  function jsCalcTieredFpBound(aDc, aSramLef, tech, sramGeometry = "regular") {
    const geom = String(sramGeometry || "regular").toLowerCase() === "strip" ? "strip" : "regular";
    const sramUtil = Number(
      geom === "strip"
        ? (tech.pr_util_sram_strip ?? 0.60)
        : (tech.pr_util_sram_regular ?? 0.70)
    );
    const logicUtil = Number(tech.pr_util_logic_ff ?? 0.55);
    const logicArea = Math.max(0.0, aDc - aSramLef);
    const sramFp = aSramLef > 0 && sramUtil > 0 ? aSramLef / sramUtil : 0.0;
    const logicFp = logicArea > 0 && logicUtil > 0 ? logicArea / logicUtil : 0.0;
    const totalFpTiered = sramFp + logicFp;
    return {
      a_fp_tiered_um2: +totalFpTiered.toFixed(2),
      fp_sram_util: +sramUtil.toFixed(4),
      fp_logic_util: +logicUtil.toFixed(4),
      fp_sram_part_um2: +sramFp.toFixed(2),
      fp_logic_part_um2: +logicFp.toFixed(2),
      sram_geometry: geom,
    };
  }

  function jsResolveVtGateDelays(actuals, tech) {
    const rawTier = String(actuals.vt_tier || "SVT").trim() || "SVT";
    const vtTiers = tech.vt_tiers || {};
    const ssOverTt = Number(tech.corner_tmin_ss_over_tt ?? 1.71);
    const defSs = Number(tech.ss_gate_delay_ps ?? 30);
    const defTt = Number(tech.t_fo4_tt_ps ?? (defSs / ssOverTt));
    for (const [k, v] of Object.entries(vtTiers)) {
      if (k.toUpperCase() === rawTier.toUpperCase() && v && typeof v === "object") {
        const gSs = Number(v.gate_delay_ps ?? defSs);
        const gTt = Number(v.gate_delay_tt_ps ?? (gSs / ssOverTt));
        return [k, gSs, gTt];
      }
    }
    return [rawTier.toUpperCase(), defSs, defTt];
  }

  function jsResolveVtTier(actuals, tech) {
    const [k, gSs] = jsResolveVtGateDelays(actuals, tech);
    return [k, gSs];
  }

  function jsCalcFirstPrinciplesTiming(moduleId, cfg, area, timingCfg, tech) {
    const modCfg = cfg || {};
    const spec = modCfg.spec || {};
    const actuals = modCfg.actuals || {};
    const archetype = String(modCfg.archetype || "generic").toLowerCase();
    let lMinInfo = 12;
    let basis = "";
    let physNote = "";

    if (archetype === "scheduler") {
      const numUsers = Math.max(Math.round(Number(spec.num_users ?? 16)), 2);
      const numTasks = Math.max(Math.round(Number(spec.num_tasks ?? 64)), 2);
      const ackCh = Math.max(Math.round(Number(spec.ack_channels ?? 6)), 2);
      const sameCont = spec.same_cycle_contention !== false;
      const uLvl = Math.ceil(Math.log2(numUsers));
      const tLvl = Math.ceil(Math.log2(numTasks));
      const ackLvl = sameCont ? (Math.ceil(Math.log2(ackCh)) + 3) : 3;
      lMinInfo = uLvl + tLvl + ackLvl;
      basis = `⌈log₂(${numUsers})⌉=${uLvl} + ⌈log₂(${numTasks})⌉=${tLvl} + ${sameCont ? `(⌈log₂(${ackCh})⌉+3)=${ackLvl}[同拍竞争]` : "3[流水化]"}`;
    } else if (archetype === "dma") {
      const inDepth = Math.max(Math.round(Number(spec.in_buf_depth ?? 32)), 2);
      const maxCh = Math.max(Math.round(Number(spec.num_inch ?? 4)), Math.round(Number(spec.num_outch ?? 4)), 2);
      const dLvl = Math.ceil(Math.log2(inDepth));
      const cLvl = Math.ceil(Math.log2(maxCh)) + 1;
      lMinInfo = dLvl + cLvl + 5;
      basis = `⌈log₂(${inDepth})⌉=${dLvl} + (⌈log₂(${maxCh})⌉+1)=${cLvl} + 5(2048b对齐/握手)`;
    } else if (archetype === "scalar_core") {
      lMinInfo = (Math.ceil(Math.log2(32)) + 1) + Math.ceil(Math.log2(32)) + 5;
      basis = "32b前缀加法(6) + 32项RF读(5) + 2发射译码/旁路/DTCM选择(5)";
      physNote = "4KB ITCM + 8KB DTCM 含 SRAM 宏访问（未打拍直读受 720ps SS / 420ps TT 宏底线约束）";
    } else if (archetype === "vector_dsa") {
      const csaLvl = Math.ceil(Math.log(24.0) / Math.log(1.5));
      lMinInfo = csaLvl + 5 + 5;
      basis = `FP32尾数CSA树⌈log₁.₅(24)⌉=${csaLvl} + 对齐/LZA(5) + 24b前缀舍入(5)`;
      physNote = "R2R 数据通路按 18 级计；68KB VRF/MRF SRAM 宏读取另有 720ps SS / 420ps TT 访问底线";
    } else if (archetype === "matrix_dsa") {
      const kTile = Math.max(Math.round(Number(spec.min_tile_primitive?.k ?? 128)), 2);
      const pipeStages = Math.max(Math.round(Number(spec.pipe_stages ?? 2)), 1);
      const csaLvl = Math.ceil(Math.log(kTile) / Math.log(1.5));
      const totalOpsLvl = csaLvl + 7;
      lMinInfo = Math.ceil(totalOpsLvl / pipeStages);
      basis = `(⌈log₁.₅(K=${kTile})⌉=${csaLvl}+7指数对齐/FP32累加)/${pipeStages}级流水`;
      physNote = "36MiB Mmem 宏读取已由流水级隔离（720ps SS / 420ps TT）；大阵列跨度线长是关键物理项";
    } else if (archetype === "memory_subsys") {
      const numBanks = Math.max(Math.round(Number(spec.num_banks ?? 8)), 2);
      const bLvl = Math.ceil(Math.log2(numBanks));
      lMinInfo = bLvl + 4 + 2;
      basis = `⌈log₂(${numBanks}Bank)⌉=${bLvl} + ECC异或树(4) + 数据/Scale选通(2)`;
      physNote = "128KB SRAM 宏直接落在读关键路径上（720ps SS / 420ps TT 宏访问底线主导总下界）";
    } else {
      const hasMux = spec.mux_ways != null;
      const hasAdd = spec.adder_bits != null;
      let baseL = 12;
      if (hasMux || hasAdd) {
        const muxL = hasMux ? Math.ceil(Math.log2(Math.max(Math.round(Number(spec.mux_ways)), 2))) : 0;
        const addL = hasAdd ? (Math.ceil(Math.log2(Math.max(Math.round(Number(spec.adder_bits)), 2))) + 1) : 0;
        const ctrlL = Math.round(Number(spec.ctrl_levels ?? 2));
        baseL = muxL + addL + ctrlL;
        basis = `Mux(${muxL}) + Adder(${addL}) + Ctrl(${ctrlL})`;
      } else {
        basis = "通用默认树深(12级)";
      }
      const pipeStages = Math.max(Math.round(Number(spec.pipe_stages ?? 1)), 1);
      lMinInfo = Math.max(1, Math.ceil(baseL / pipeStages));
      if (pipeStages > 1) basis += ` / ${pipeStages}级流水`;
    }

    const aArchUm2 = area != null ? Number(area.a_arch_um2) : Number(actuals.dc_area_um2 ?? 1);
    const sideMm = Math.sqrt(Math.max(aArchUm2, 1.0)) / 1000.0;
    const tWireSs = sideMm * Number(tech.t_wire_ps_per_mm_ss ?? 28.0);
    const tWireTt = sideMm * Number(tech.t_wire_ps_per_mm_tt ?? 16.0);

    const gateSs = Number(timingCfg.gate_ss_ps ?? tech.ss_gate_delay_ps ?? 30.0);
    const gateTt = Number(timingCfg.gate_tt_ps ?? tech.t_fo4_tt_ps ?? 17.5);
    const tClkqSs = Number(tech.t_clkq_setup_ss_ps ?? 60.0);
    const tClkqTt = Number(tech.t_clkq_setup_tt_ps ?? 35.0);

    const sramInCrit = Boolean(spec.sram_in_crit_path);
    const sramFloorSs = sramInCrit ? Number(tech.sram_access_floor_ss_ps ?? 720.0) : 0.0;
    const sramFloorTt = sramInCrit ? Number(tech.sram_access_floor_tt_ps ?? 420.0) : 0.0;

    const r2rSs = tClkqSs + lMinInfo * gateSs + tWireSs;
    const r2rTt = tClkqTt + lMinInfo * gateTt + tWireTt;
    const sramPathSs = sramInCrit ? (sramFloorSs + lMinInfo * 0.5 * gateSs + tWireSs) : 0.0;
    const sramPathTt = sramInCrit ? (sramFloorTt + lMinInfo * 0.5 * gateTt + tWireTt) : 0.0;

    const tMinPhysSs = Math.max(r2rSs, sramPathSs);
    const tMinPhysTt = Math.max(r2rTt, sramPathTt);
    const fMaxPhysGhz = tMinPhysSs > 0 ? +(1000.0 / tMinPhysSs).toFixed(3) : null;

    return {
      l_min_info: lMinInfo,
      l_min_info_basis: basis,
      t_wire_ss_ps: +tWireSs.toFixed(2),
      t_wire_tt_ps: +tWireTt.toFixed(2),
      sram_in_crit_path: sramInCrit,
      sram_floor_ss_ps: +sramFloorSs.toFixed(2),
      sram_floor_tt_ps: +sramFloorTt.toFixed(2),
      t_min_phys_ss_ps: +tMinPhysSs.toFixed(2),
      t_min_phys_tt_ps: +tMinPhysTt.toFixed(2),
      f_max_phys_ghz: fMaxPhysGhz,
      phys_timing_note: physNote,
    };
  }

  function jsEvaluateTiming(actuals, tech, moduleId = "", cfg = null, area = null) {
    const clk = Number(tech.clk_period_ps ?? 1000);
    const [vtTier, gate, gateTt] = jsResolveVtGateDelays(actuals, tech);
    const ssOverTt = Number(tech.corner_tmin_ss_over_tt ?? 1.71);

    const useMargin = Boolean(actuals.use_signoff_margin);
    const rawSignoff = Number(tech.r2r_signoff_margin_ps ?? tech.signoff_su_ps ?? 300);
    const marginPs = useMargin ? rawSignoff : 0;

    const r2rTEff = clk - marginPs;
    const r2rLMax = gate > 0 ? r2rTEff / gate : 0;
    const r2rTEffWithMargin = clk - rawSignoff;
    const r2rLMaxWithMargin = gate > 0 ? r2rTEffWithMargin / gate : 0;

    const io = Number(actuals.io_delay_ps ?? 0);
    const ioSu = Number(actuals.io_su_delay_ps ?? (io > 0 ? (actuals.su_delay_ps ?? 0) : 0));
    const ioTEff = clk - io - ioSu;
    const ioLMax = gate > 0 ? ioTEff / gate : 0;

    const tEff = io > 0 ? ioTEff : r2rTEff;
    const lMax = gate > 0 ? tEff / gate : 0;

    const wns = actuals.wns_ps != null ? Number(actuals.wns_ps) : null;
    const levels = actuals.logic_levels != null ? Math.round(Number(actuals.logic_levels)) : null;
    const corner = String(actuals.corner || "ss_cold").toLowerCase();

    const r2rWns = actuals.r2r_wns_ps != null ? Number(actuals.r2r_wns_ps) : (wns != null && io === 0 ? wns : null);
    const ioWns = actuals.io_wns_ps != null ? Number(actuals.io_wns_ps) : (wns != null && io > 0 ? wns : null);

    let tminActual = null;
    let tminSs = null;
    let fmax = null;
    const flags = [];
    if (wns != null) {
      tminActual = clk - wns;
      tminSs = corner === "tt" ? tminActual * ssOverTt : tminActual;
      if (tminActual > 0) fmax = 1000.0 / tminActual;
      if (wns < -300) flags.push(`SEVERE_WNS (${wns.toFixed(1)} ps < -300 ps gate)`);
      else if (wns < 0) flags.push(`MINOR_WNS (${wns.toFixed(1)} ps)`);
    }
    if (r2rWns != null && ioWns != null && Math.abs(ioWns - r2rWns) >= 150) {
      flags.push(`R2R_vs_BOUNDARY_GAP (R2R=${r2rWns.toFixed(1)} ps vs IO/Boundary=${ioWns.toFixed(1)} ps)`);
    }
    if (levels != null && levels > lMax) {
      flags.push(`DEEP_LOGIC_LEVELS (${levels} > safe ${lMax.toFixed(1)})`);
    }
    if (io >= 500 && tEff <= 450) {
      flags.push(`IO_BOUNDARY_CLIFF (IO=${io.toFixed(0)} ps leaves T_eff=${tEff.toFixed(0)} ps)`);
    }
    const wnsAlt = actuals.wns_alt || {};
    if (wnsAlt.ss600_wns_ps != null && Number(wnsAlt.ss600_wns_ps) < -300) {
      flags.push(`SS600_WNS_ALERT (${Number(wnsAlt.ss600_wns_ps).toFixed(1)} ps)`);
    }
    if (corner === "ss_cold_6t" && wns != null && wns < -300) {
      flags.push("VU_6T_UNCONVERGED (9T convergence adds +35% area)");
    }

    const fpTiming = jsCalcFirstPrinciplesTiming(
      moduleId,
      cfg,
      area,
      { gate_ss_ps: gate, gate_tt_ps: gateTt },
      tech
    );
    const lMinInfo = fpTiming.l_min_info;
    const tMinPhysSs = fpTiming.t_min_phys_ss_ps;
    const depthBloatRatio = levels && lMinInfo ? +(levels / lMinInfo).toFixed(2) : null;
    const tR2rActual = r2rWns != null ? (clk - r2rWns) : (tminSs ?? tminActual);
    const etaTimingR2r = tR2rActual != null && tR2rActual > 0 ? +(tMinPhysSs / tR2rActual).toFixed(4) : null;
    if (io > 0 && tMinPhysSs > ioTEff) {
      flags.push(`PHYS_TIMING_EXCEEDS_IO_WINDOW (T_min_phys=${tMinPhysSs.toFixed(1)} ps > IO T_eff=${ioTEff.toFixed(0)} ps; registering IO boundary mandatory)`);
    }

    return {
      clk_period_ps: clk,
      t_eff_ps: +tEff.toFixed(2),
      l_max_safe: +lMax.toFixed(2),
      wns_ps: wns,
      logic_levels: levels,
      tmin_actual_ps: tminActual != null ? +tminActual.toFixed(2) : null,
      tmin_ss_est_ps: tminSs != null ? +tminSs.toFixed(2) : null,
      f_max_ghz: fmax != null ? +fmax.toFixed(3) : null,
      bottleneck_flags: flags,
      vt_tier: vtTier,
      effective_gate_delay_ps: +gate.toFixed(2),
      use_signoff_margin: useMargin,
      signoff_margin_ps: +marginPs.toFixed(2),
      r2r_t_eff_ps: +r2rTEff.toFixed(2),
      r2r_l_max_safe: +r2rLMax.toFixed(2),
      r2r_t_eff_with_margin_ps: +r2rTEffWithMargin.toFixed(2),
      r2r_l_max_with_margin: +r2rLMaxWithMargin.toFixed(2),
      r2r_wns_ps: r2rWns,
      io_delay_ps: +io.toFixed(2),
      io_su_delay_ps: +ioSu.toFixed(2),
      io_t_eff_ps: +ioTEff.toFixed(2),
      io_l_max_safe: +ioLMax.toFixed(2),
      io_wns_ps: ioWns,
      l_min_info: lMinInfo,
      l_min_info_basis: fpTiming.l_min_info_basis,
      t_wire_ss_ps: fpTiming.t_wire_ss_ps,
      t_wire_tt_ps: fpTiming.t_wire_tt_ps,
      sram_in_crit_path: fpTiming.sram_in_crit_path,
      sram_floor_ss_ps: fpTiming.sram_floor_ss_ps,
      sram_floor_tt_ps: fpTiming.sram_floor_tt_ps,
      t_min_phys_ss_ps: tMinPhysSs,
      t_min_phys_tt_ps: fpTiming.t_min_phys_tt_ps,
      f_max_phys_ghz: fpTiming.f_max_phys_ghz,
      depth_bloat_ratio: depthBloatRatio,
      t_r2r_actual_ps: tR2rActual != null ? +tR2rActual.toFixed(2) : null,
      eta_timing_r2r: etaTimingR2r,
      phys_timing_note: fpTiming.phys_timing_note,
    };
  }

  function jsClassifyGuardrail(etaArch, etaRtl, cheatReasons, archReasons, warnings) {
    const cheats = [...cheatReasons];
    if (etaRtl > 1.0001) {
      cheats.push(
        `eta_rtl=${(etaRtl * 100).toFixed(1)}% > 100% (DC area breaks below Tier-1 microarch floor A_arch)`
      );
    }
    if (cheats.length) {
      return { status: "CHEAT_ALERT", is_legal: false, reasons: cheats, warnings };
    }
    if (archReasons.length || (etaArch < 0.5 && etaRtl >= 0.75)) {
      const reasons = [...archReasons];
      if (etaArch < 0.5) {
        reasons.push(
          `eta_arch=${(etaArch * 100).toFixed(1)}% < 50% while eta_rtl=${(etaRtl * 100).toFixed(1)}% (RTL near microarch limit; architectural/storage-medium upgrade required)`
        );
      }
      return { status: "ARCH_MISMATCH", is_legal: true, reasons, warnings };
    }
    if (etaRtl < 0.5) {
      return {
        status: "OPTIMIZE_HIGH",
        is_legal: true,
        reasons: [
          `eta_rtl=${(etaRtl * 100).toFixed(1)}% < 50% (>2x area bloat vs Tier-1 floor; high-ROI legal RTL optimization target)`,
        ],
        warnings,
      };
    }
    return {
      status: "PASS",
      is_legal: true,
      reasons: [
        `Legal implementation within Tier-1 guardrail (eta_rtl=${(etaRtl * 100).toFixed(1)}%, eta_arch=${(etaArch * 100).toFixed(1)}%)`,
      ],
      warnings,
    };
  }

  function jsEvaluateDteBw(opts) {
    const beat = opts.beat_bytes ?? 256;
    const n = opts.packet_beats ?? 16;
    const h = opts.header_beats ?? 0;
    const ceilings = {};
    ceilings.port_peak = (beat * n) / (n + h);
    if (opts.taskq_depth != null && opts.t_occ != null && opts.t_occ > 0) {
      ceilings.taskq_pipe = (opts.taskq_depth * beat * n) / opts.t_occ;
    }
    if (opts.wostd_depth != null && opts.wr_lat != null) {
      ceilings.wostd = (beat * opts.wostd_depth) / (opts.wr_lat + (opts.wostd_overhead ?? 3));
    }
    if (opts.out_pbuf_depth != null && opts.rd_lat != null) {
      ceilings.outch_pbuf = (beat * opts.out_pbuf_depth) / (opts.rd_lat + (opts.outch_overhead ?? 3));
    }
    if (opts.tx_credit != null && opts.credit_rtt != null) {
      ceilings.tx_credit = (beat * opts.tx_credit) / (opts.credit_rtt + 2);
    }
    if (opts.rv_setup_cycles != null && opts.rv_writes != null) {
      const denom = opts.rv_setup_cycles + (opts.rv_cycles_per_write ?? 1) * opts.rv_writes;
      if (denom > 0) ceilings.rv_dispatch = (beat * n) / denom;
    }
    let active = "port_peak";
    let eff = Infinity;
    for (const [k, v] of Object.entries(ceilings)) {
      if (v < eff) {
        eff = v;
        active = k;
      }
    }
    const rounded = {};
    for (const [k, v] of Object.entries(ceilings)) rounded[k] = +v.toFixed(4);
    return { effective_bw_bpc: +eff.toFixed(4), active_bottleneck: active, ceilings_bpc: rounded };
  }

  function jsDteSweep(params) {
    const spec = state.config.modules.DTE.spec;
    const target = String(params.target || "mmem").toLowerCase();
    const wrLat = target === "cmem" ? Number(spec.cmem_wr_lat ?? 10) : Number(spec.mmem_wr_lat ?? 30);
    const rdLat = target === "cmem" ? Number(spec.cmem_rd_lat ?? 13) : Number(spec.mmem_rd_lat ?? 30);
    const beat = Number(spec.beat_bytes ?? 256);
    const nRv = Number(params.n_rv_writes ?? 1);
    const rvSetup = Number(params.rv_setup_cycles ?? spec.rv_setup_cycles ?? 5);
    const rvCpw = Number(params.rv_cycles_per_write ?? 1.0);
    const taskqIn = Number(params.taskq_in ?? 2);
    const wostd = Number(params.wostd ?? 32);
    const outchPbuf = Number(params.outch_pbuf ?? 32);
    const txCredit = Number(params.tx_credit ?? 16);
    const creditD = Number(params.credit_return_d ?? 6);
    const inBuf = Number(params.in_buf_depth ?? 32);
    const pktSel = Number(params.packet_bytes ?? 4096);

    const dInMin = Number(spec.inch_base_lat ?? 23) + nRv;
    const dOutMin = rdLat + Number(spec.outch_pbuf_overhead ?? 3);
    const inCheat = inBuf < dInMin;
    const outCheat = outchPbuf < (target === "mmem" ? 32 : dOutMin);
    const outWarn = !outCheat && outchPbuf < dOutMin;
    const cheatReasons = [];
    if (inCheat) {
      cheatReasons.push(`in_buf_depth=${inBuf} < Little's Law floor d_in_min=${dInMin} (23 + ${nRv} RV writes)`);
    }
    if (outCheat) {
      const fl = target === "mmem" ? 32 : dOutMin;
      cheatReasons.push(`outch_pbuf=${outchPbuf} < read-hiding floor ${fl} (R_mem=${rdLat} + 3)`);
    }

    const evalPt = (pktBytes) => {
      const beats = pktBytes / beat;
      const tOcc = beats + wrLat + Number(spec.inch_tocc_overhead ?? 10);
      const bw = jsEvaluateDteBw({
        beat_bytes: beat,
        packet_beats: beats,
        header_beats: 0,
        taskq_depth: taskqIn,
        t_occ: tOcc,
        wostd_depth: wostd,
        wr_lat: wrLat,
        wostd_overhead: 3,
        out_pbuf_depth: outchPbuf,
        rd_lat: rdLat,
        outch_overhead: 3,
        tx_credit: txCredit,
        credit_rtt: creditD,
        rv_setup_cycles: rvSetup,
        rv_writes: nRv,
        rv_cycles_per_write: rvCpw,
      });
      const totalCyc = rvSetup + rvCpw * nRv;
      return {
        packet_bytes: pktBytes,
        packet_beats: +beats.toFixed(4),
        t_occ: +tOcc.toFixed(4),
        effective_bw_bpc: bw.effective_bw_bpc,
        active_bottleneck: bw.active_bottleneck,
        ceilings_bpc: bw.ceilings_bpc,
        rv_dispatch: {
          total_cycles: +totalCyc.toFixed(3),
          dispatch_bw_bpc: +(pktBytes / totalCyc).toFixed(3),
        },
      };
    };

    return {
      params: { ...params, wr_lat: wrLat, rd_lat: rdLat },
      d_in_min: dInMin,
      d_out_min: dOutMin,
      cheat_alert: inCheat || outCheat,
      in_buf_violation: inCheat,
      out_buf_violation: outCheat,
      out_buf_warning: outWarn,
      cheat_reasons: cheatReasons,
      points: SWEEP_PACKETS.map(evalPt),
      selected_point: evalPt(pktSel),
    };
  }

  function jsCalcStep(group, title, formula, inputs, result, explain) {
    return { group, title, formula, inputs, result, explain };
  }

  function jsAppendTimingAndGuardrailCalcs(calcs, area, timing, guardrail) {
    const r2rWnsTxt = timing.r2r_wns_ps == null ? "—" : `${timing.r2r_wns_ps.toFixed(1)} ps`;
    const ioWnsTxt = timing.io_wns_ps == null ? "—" : `${timing.io_wns_ps.toFixed(1)} ps`;
    const marginMode = timing.use_signoff_margin ? `扣 ${timing.signoff_margin_ps.toFixed(0)} ps 余量` : "纯 1000 ps（未扣余量）";
    calcs.push(
      jsCalcStep(
        "timing",
        `R2R 寄存器间路径预算（${timing.vt_tier} · ${marginMode}）`,
        "T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT)",
        `T_clk=${timing.clk_period_ps.toFixed(0)}ps, margin=${timing.signoff_margin_ps.toFixed(0)}ps, ${timing.vt_tier} t_gate=${timing.effective_gate_delay_ps.toFixed(0)}ps（若扣300ps余量: ${timing.r2r_t_eff_with_margin_ps.toFixed(0)}ps → ${timing.r2r_l_max_with_margin.toFixed(1)}级）`,
        `T_eff,R2R=${timing.r2r_t_eff_ps.toFixed(0)}ps, L_max=${timing.r2r_l_max_safe.toFixed(1)}级, R2R WNS=${r2rWnsTxt}`,
        "默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。"
      )
    );
    calcs.push(
      jsCalcStep(
        "timing",
        "IO / 边界路径 vs 全局时序对比",
        "T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate",
        `IO=${timing.io_delay_ps.toFixed(0)}ps, SU=${timing.io_su_delay_ps.toFixed(0)}ps, t_gate=${timing.effective_gate_delay_ps.toFixed(0)}ps`,
        `T_eff,IO=${timing.io_t_eff_ps.toFixed(0)}ps (L_max,IO=${timing.io_l_max_safe.toFixed(1)}级), IO/全局 WNS=${ioWnsTxt}`,
        "把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。"
      )
    );
    if (timing.l_min_info != null && timing.t_min_phys_ss_ps != null) {
      const bloatTxt = timing.depth_bloat_ratio ? ` · 级数膨胀 ${timing.depth_bloat_ratio.toFixed(2)}×` : "";
      const etaTTxt = timing.eta_timing_r2r ? ` · η_timing,R2R=${(timing.eta_timing_r2r * 100).toFixed(1)}%` : "";
      const sramTxt = timing.sram_in_crit_path ? `, SRAM宏底线=${timing.sram_floor_ss_ps.toFixed(0)}ps` : "";
      const noteSuffix = timing.phys_timing_note ? ` ${timing.phys_timing_note}。` : "";
      calcs.push(
        jsCalcStep(
          "timing",
          "第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)",
          "T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire)",
          `L_min_info=${timing.l_min_info}级 (${timing.l_min_info_basis}), t_wire=${timing.t_wire_ss_ps.toFixed(1)}ps SS/${timing.t_wire_tt_ps.toFixed(1)}ps TT${sramTxt}`,
          `T_min,phys=${timing.t_min_phys_ss_ps.toFixed(1)}ps SS / ${timing.t_min_phys_tt_ps.toFixed(1)}ps TT (f_max,phys=${timing.f_max_phys_ghz.toFixed(2)} GHz${bloatTxt}${etaTTxt})`,
          `从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。${noteSuffix}由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。`
        )
      );
    }
    calcs.push(
      jsCalcStep(
        "guardrail",
        "四档防作弊护栏判定",
        "若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH",
        `η_arch=${(area.eta_arch * 100).toFixed(1)}%, η_RTL=${(area.eta_rtl * 100).toFixed(1)}%, η_total=${(area.eta_total * 100).toFixed(1)}%`,
        `${guardrail.status}（${statusLabelZh(guardrail.status)}）`,
        guardrail.reasons?.[0] || statusLabelZh(guardrail.status)
      )
    );
  }

  function jsEvaluateModule(moduleId, cfg, tech) {
    const archetype = String(cfg.archetype || "generic").toLowerCase();
    const spec = cfg.spec || {};
    const actuals = cfg.actuals || {};
    const guard = cfg.guardrails || {};
    const aDc = Number(actuals.dc_area_um2);
    let aPhys = 0;
    let aArch = 0;
    let aSramLef = 0;
    let aFpBound = 0;
    let breakdown = {};
    let throughput = { summary: "Generic module.", ceilings: {}, active_bottleneck: null, metrics: {} };
    const cheatReasons = [];
    const archReasons = [];
    const warnings = [];
    const calcs = [];

    if (archetype === "scheduler") {
      const sb = spec.state_breakdown_bits || {};
      const baseBits = Object.values(sb).reduce((s, v) => s + Number(v), 0);
      const actBits = Number(spec.state_ff_bits ?? baseBits);
      const aFf = Number(tech.a_ff_gated);
      const aComb = Number(tech.a_comb);
      const aSeq = baseBits * aFf;
      const baseCombPhys = Number(spec.comb_cells_phys) * aComb;
      const baseCombArch = Number(spec.comb_cells_arch) * aComb;
      const sameCont = spec.same_cycle_contention !== false;
      const numUsers = Number(spec.num_users ?? 16);
      const lutPorts = Number(spec.lut_lookup_ports ?? (Number(spec.num_frontends ?? 3) + 1));
      const ackCh = Number(spec.ack_channels ?? 6);
      const contPhys = sameCont ? numUsers * lutPorts * Number(spec.contention_cells_per_user_port_phys ?? 320) * aComb : 0;
      const contArch = sameCont
        ? (numUsers * lutPorts * Number(spec.contention_cells_per_user_port_arch ?? 750) + ackCh * Number(spec.ack_arbitration_cells_arch ?? 1500)) * aComb
        : 0;
      const aCombPhys = baseCombPhys + contPhys;
      const aCombArch = baseCombArch + contArch;
      aPhys = aSeq + aCombPhys;
      aArch = aSeq + aCombArch;
      [aSramLef] = jsCalcSramSummary(spec.sram_macros || []);
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "regular");
      breakdown = {
        state_bits_min: baseBits,
        state_bits_actual: actBits,
        a_seq_min_um2: +aSeq.toFixed(2),
        a_comb_base_phys_um2: +baseCombPhys.toFixed(2),
        a_comb_base_arch_um2: +baseCombArch.toFixed(2),
        a_comb_contention_phys_um2: +contPhys.toFixed(2),
        a_comb_contention_arch_um2: +contArch.toFixed(2),
        same_cycle_contention: sameCont,
        a_comb_phys_um2: +aCombPhys.toFixed(2),
        a_comb_arch_um2: +aCombArch.toFixed(2),
        ...fpTiered,
      };
      if (actBits < Number(guard.min_state_ff_bits ?? 12000)) {
        cheatReasons.push(`state_ff_bits=${actBits} < min_state_ff_bits=${guard.min_state_ff_bits ?? 12000}`);
      }
      const trigLat = spec.trigger_latency_cycles ?? 5;
      throughput = {
        summary: `Control-plane scheduler: ${numUsers} streams, ${spec.num_tasks} Task LUT, ${trigLat}T trigger latency into DTE InCh.`,
        ceilings: { trigger_latency_cycles: trigLat, ack_channels: ackCh },
        active_bottleneck: "combinational_depth_and_trigger_latency",
        metrics: { num_users: numUsers, num_tasks: spec.num_tasks, lut_lookup_ports: lutPorts },
      };
      calcs.push(
        jsCalcStep("area", "状态触发器底线 A_seq,min", "A_seq,min = Σ(状态位) × a_ff_gated", `${baseBits.toLocaleString()} bits × ${aFf.toFixed(2)} µm²/bit`, fmtArea(aSeq), "16 路并发流映射、64 项 Task LUT 与双 ACK 配对必须保留的状态寄存器面积。"),
        jsCalcStep("area", "基础译码与年龄仲裁组合逻辑", "A_comb,base = comb_cells × a_comb", `物理 ${Number(spec.comb_cells_phys).toLocaleString()} / 架构 ${Number(spec.comb_cells_arch).toLocaleString()} cells × ${aComb.toFixed(2)} µm²`, `物理 ${fmtArea(baseCombPhys)} / 架构 ${fmtArea(baseCombArch)}`, "16 路年龄优先级选择、64 项 LUT 译码与 Credit 记账的基础组合电路。"),
        jsCalcStep(
          "area",
          "同拍并发竞争与 6 路 ACK 仲裁开销",
          "A_cont,arch = (N_user × N_port × c_user + N_ack × c_ack) × a_comb",
          sameCont ? `开启同拍竞争：${numUsers}流×${lutPorts}口×${spec.contention_cells_per_user_port_arch ?? 750} + ${ackCh}ACK×${spec.ack_arbitration_cells_arch ?? 1500}` : "已关闭同拍并发竞争项",
          `物理 ${fmtArea(contPhys)} / 架构 ${fmtArea(contArch)}`,
          "多前端同拍查表并发冲突检测与 6 通道完成 ACK 归并，使 TS 微架构底线从 41.3k 抬升到 57.8k µm²。"
        ),
        jsCalcStep("throughput", "控制面触发延迟约束", "T_trigger = 5 拍（直连 DTE InCh 最小缓存地板）", `${numUsers} streams, ${spec.num_tasks} Task LUT, ${lutPorts} LUT ports, ${ackCh} ACK`, `${trigLat}T 触发链路延迟`, "TS 发出调度触发到 DTE 启动搬运需经 5 拍链路，直接计入 DTE Little's Law 最小深度。")
      );
    } else if (archetype === "dma") {
      const nIn = Number(spec.num_inch);
      const nOut = Number(spec.num_outch);
      const beatBits = Number(spec.beat_bytes) * 8;
      const dInMin = Number(spec.inch_base_lat ?? 23) + Number(spec.n_rv_writes_min ?? 1);
      const dOutMin = Number(spec.mmem_rd_lat ?? 30) + Number(spec.outch_pbuf_overhead ?? 3);
      const inD = Number(spec.in_buf_depth ?? 32);
      const outD = Number(spec.out_buf_depth ?? 32);
      const st = String(spec.payload_storage_type || "ff_gated_32").toLowerCase();
      const minBits = (nIn * dInMin + nOut * dOutMin) * beatBits;
      const archIn = Math.max(inD, dInMin);
      const archOut = Math.max(outD, guard.allow_outch_32_current !== false ? 32 : dOutMin);
      const cfgBits = (nIn * archIn + nOut * archOut) * beatBits;
      const dens = st === "ff_ungated_32" ? Number(tech.a_fifo32_ungated) : st === "sram" ? Number(tech.a_sram_dte_pbuf ?? 0.22) : Number(tech.a_fifo32_gated);
      const ctrlUm2 = Number(spec.ctrl_ff_bits) * Number(tech.a_ff_gated);
      aPhys = minBits * Number(tech.a_sram_dte_pbuf ?? 0.22) + ctrlUm2 + Number(spec.xbar_ctrl_phys_um2);
      aArch = cfgBits * dens + ctrlUm2 + Number(spec.xbar_ctrl_arch_um2);
      [aSramLef] = jsCalcSramSummary(spec.sram_macros || []);
      if (st === "sram" && aSramLef === 0) aSramLef = cfgBits * Number(tech.a_sram_dte_pbuf ?? 0.22);
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "regular");
      breakdown = {
        payload_storage_type: st,
        d_in_min: dInMin,
        d_out_min: dOutMin,
        in_buf_depth: inD,
        out_buf_depth: outD,
        min_payload_kib: +(minBits / 8192).toFixed(2),
        cfg_payload_kib: +(cfgBits / 8192).toFixed(2),
        ctrl_ff_um2: +ctrlUm2.toFixed(2),
        ...fpTiered,
      };
      if (guard.require_inch_latency_hiding !== false && inD < dInMin) {
        cheatReasons.push(`in_buf_depth=${inD} < latency-hiding floor ${dInMin}`);
      }
      if (guard.require_outch_latency_hiding !== false) {
        if (outD < 32) cheatReasons.push(`out_buf_depth=${outD} < Mmem read-hiding floor ${dOutMin}`);
        else if (outD < dOutMin) warnings.push(`out_buf_depth=${outD} is 1 entry below ideal ${dOutMin}`);
      }
      if (Array.isArray(spec.channel_buf_depths)) {
        const viol = spec.channel_buf_depths.filter((d) => d < dInMin);
        if (viol.length) cheatReasons.push(`channel_buf_depths contains ${JSON.stringify(viol)} < ${dInMin}`);
      }
      throughput = { summary: "Peak 256 B/T uni (512 B/T bi) 6-ceiling DMA engine.", ceilings: {}, active_bottleneck: "wostd_and_outch_pbuf_at_mmem_30T", metrics: { peak_uni_gbps: 256, peak_bi_gbps: 512 } };
      calcs.push(
        jsCalcStep("area", "Little's Law 最小延迟隐藏缓存", "D_in,min = 23 + n_rv；D_out,min = R_mem + 3", `InCh≥${dInMin}(当前${inD})，OutCh≥${dOutMin}(当前${outD})`, `最小 ${(minBits / 8192).toFixed(0)} KiB / 配置 ${(cfgBits / 8192).toFixed(0)} KiB`, "单通道必须兜住指令下发到数据排空的全程在途拍数，砍深度即触发作弊告警。"),
        jsCalcStep(
          "area",
          "Payload 存储介质、控制 FF / Xbar 拆解与四层面积",
          "A_arch = Payload_bits × 介质密度 + Ctrl_FF(50kb×0.97) + Xbar_Comb(cells×0.29)；A_phys 按 SRAM 0.22 µm²/b 算",
          `介质=${st} (${dens.toFixed(2)} µm²/b) | Ctrl_FF 50kb=${fmtArea(ctrlUm2)}（OutTaskQ 9.1kb + InTaskQ 4.5kb + OutHbuf 21.5kb + InHbuf 2kb + Htab 3.2kb + wostd/ctrl ~9.7kb） | Xbar_Comb 物理 ${fmtArea(spec.xbar_ctrl_phys_um2)}(~328k cells×0.29) / 架构 ${fmtArea(spec.xbar_ctrl_arch_um2)}(~379k cells×0.29，含 2048b 8通道交叉开关+6口仲裁+读写控制)`,
          `A_phys=${fmtArea(aPhys)}, A_arch=${fmtArea(aArch)}, A_DC=${fmtArea(aDc)}`,
          "FF 架构下 RTL 已贴近极限，把 64 KB FF 换成 SRAM 宏是唯一合法大降面积路线。"
        ),
        jsCalcStep("throughput", "6 条带宽天花板取最小值", "Θ = min(端口峰值, TaskQ流水, wostd, OutCh缓存, TX Credit, RV派发)", `wostd=${spec.wostd_depth ?? 32}, OutCh=${outD}, TaskQ=${spec.inch_taskq_depth ?? 2}`, "16KB Mmem=248.24 B/T；4KB Mmem=146.3 B/T", "大包受限 wostd/OutCh=32 损 3%，小包受限 TaskQ=2 占线周期。")
      );
    } else if (archetype === "scalar_core") {
      let sBits = 0;
      [aSramLef, sBits] = jsCalcSramSummary(spec.sram_macros || []);
      const aSramPhys = sBits * Number(tech.a_sram_tcm_merged ?? 0.18);
      const aFf = Number(tech.a_ff_gated ?? 0.97);
      const aComb6t = Number(tech.a_comb_6t ?? tech.a_comb ?? 0.202);
      const aCombDef = Number(tech.a_comb ?? 0.29);

      const rawSubblocks = Array.isArray(spec.logic_subblocks) ? spec.logic_subblocks : [];
      const subblockTable = [];
      let ffBitsPhys = 0;
      let combCellsPhys = 0;
      let ffBitsArch = 0;
      let combCellsArch = 0;
      let aLogicFfPhys = 0;
      let aLogicCombPhys = 0;
      let aLogicPhys = 0;
      let aLogicFfArch = 0;
      let aLogicCombArch = 0;
      let aLogicArch = 0;

      if (rawSubblocks.length > 0) {
        for (const sb of rawSubblocks) {
          const pFf = Math.round(Number(sb.phys_ff_bits ?? 0));
          const pComb = Math.round(Number(sb.phys_comb_cells ?? 0));
          const aFfB = Math.round(Number(sb.arch_ff_bits ?? 0));
          const aCombC = Math.round(Number(sb.arch_comb_cells ?? 0));
          const dcSub = Number(sb.dc_actual_um2 ?? 0);
          const pUm2 = pFf * aFf + pComb * aComb6t;
          const aUm2 = aFfB * aFf + aCombC * aComb6t;
          const etaSub = dcSub > 0 ? aUm2 / dcSub : 0;
          ffBitsPhys += pFf;
          combCellsPhys += pComb;
          ffBitsArch += aFfB;
          combCellsArch += aCombC;
          subblockTable.push({
            id: String(sb.id || ""),
            name: String(sb.name || ""),
            phys_ff_bits: pFf,
            phys_comb_cells: pComb,
            phys_um2: +pUm2.toFixed(2),
            arch_ff_bits: aFfB,
            arch_comb_cells: aCombC,
            arch_um2: +aUm2.toFixed(2),
            dc_actual_um2: +dcSub.toFixed(2),
            eta_rtl: +etaSub.toFixed(4),
            dc_detail: String(sb.dc_detail || ""),
            formula_basis: String(sb.formula_basis || ""),
          });
        }
        aLogicFfPhys = ffBitsPhys * aFf;
        aLogicCombPhys = combCellsPhys * aComb6t;
        aLogicPhys = aLogicFfPhys + aLogicCombPhys;
        aLogicFfArch = ffBitsArch * aFf;
        aLogicCombArch = combCellsArch * aComb6t;
        aLogicArch = aLogicFfArch + aLogicCombArch;
      } else {
        const ffBdPhys = spec.ff_breakdown_bits_phys || {};
        const ffBdArch = spec.ff_breakdown_bits_arch || {};
        const combBdPhys = spec.comb_breakdown_cells_phys || {};
        const combBdArch = spec.comb_breakdown_cells_arch || {};
        const hasPhysBd = Object.keys(ffBdPhys).length > 0 || Object.keys(combBdPhys).length > 0;
        const hasArchBd = Object.keys(ffBdArch).length > 0 || Object.keys(combBdArch).length > 0;

        ffBitsPhys = hasPhysBd ? Object.values(ffBdPhys).reduce((s, v) => s + Number(v), 0) : 0;
        combCellsPhys = hasPhysBd ? Object.values(combBdPhys).reduce((s, v) => s + Number(v), 0) : 0;
        aLogicFfPhys = hasPhysBd ? ffBitsPhys * aFf : 0;
        aLogicCombPhys = hasPhysBd ? combCellsPhys * aCombDef : Number(spec.logic_phys_um2 ?? 16000);
        aLogicPhys = hasPhysBd ? aLogicFfPhys + aLogicCombPhys : Number(spec.logic_phys_um2 ?? 16000);

        ffBitsArch = hasArchBd ? Object.values(ffBdArch).reduce((s, v) => s + Number(v), 0) : 0;
        combCellsArch = hasArchBd ? Object.values(combBdArch).reduce((s, v) => s + Number(v), 0) : 0;
        aLogicFfArch = hasArchBd ? ffBitsArch * aFf : 0;
        aLogicCombArch = hasArchBd ? combCellsArch * aCombDef : Number(spec.logic_arch_um2 ?? 23000);
        aLogicArch = hasArchBd ? aLogicFfArch + aLogicCombArch : Number(spec.logic_arch_um2 ?? 23000);
      }

      aPhys = aSramPhys + aLogicPhys;
      aArch = aSramLef + aLogicArch;
      const aLogicDc = Math.max(aDc - aSramLef, 0);
      const etaLogicRtl = aLogicDc > 0 ? aLogicArch / aLogicDc : 0;
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "strip");
      breakdown = {
        sram_bytes: sBits / 8,
        sram_share_of_dc: +(aSramLef / aDc).toFixed(4),
        a_sram_phys_um2: +aSramPhys.toFixed(2),
        a_sram_lef_um2: +aSramLef.toFixed(2),
        a_logic_ff_phys_um2: +aLogicFfPhys.toFixed(2),
        a_logic_comb_phys_um2: +aLogicCombPhys.toFixed(2),
        a_logic_ff_arch_um2: +aLogicFfArch.toFixed(2),
        a_logic_comb_arch_um2: +aLogicCombArch.toFixed(2),
        a_logic_phys_um2: +aLogicPhys.toFixed(2),
        a_logic_arch_um2: +aLogicArch.toFixed(2),
        a_logic_dc_um2: +aLogicDc.toFixed(2),
        eta_logic_rtl: +etaLogicRtl.toFixed(4),
        all_instances_dc_um2: +(aDc * Number(cfg.instance_count ?? 1)).toFixed(2),
        ...fpTiered,
      };
      if (subblockTable.length > 0) {
        breakdown.logic_subblocks = subblockTable;
      }
      if (sBits / 8 < Number(guard.min_sram_bytes ?? 12288)) cheatReasons.push("TCM SRAM below floor");
      throughput = { summary: "Single-thread DSAW dispatch scalar control core.", ceilings: {}, active_bottleneck: "rv_dispatch_no_wb_bypass", metrics: { wb_bypass: !!spec.wb_bypass } };
      calcs.push(
        jsCalcStep(
          "area",
          "TCM 分 Bank SRAM 占用（4KB ITCM + 8KB DTCM）",
          "A_sram_lef = 4×ITCM(2,245.50) + 4×DTCM(3,980.25)；A_sram_phys = bits × 0.180",
          `共 ${(sBits / 8).toLocaleString()} B (8 颗小 Bank 宏) vs 合并大宏物理密度 0.180 µm²/b`,
          `A_sram_lef=${fmtArea(aSramLef)}（占 DC ${(aSramLef / aDc * 100).toFixed(1)}%），合并大宏极限=${fmtArea(aSramPhys)}`,
          "8 颗小 Bank 精确占 24,903.00 µm²（与 dc_weekly area_hier.rpt 完全一致），为并行取指/访存付出约 7.2k µm² 外围冗余。"
        )
      );
      if (subblockTable.length > 0) {
        subblockTable.forEach((sb, idx) => {
          calcs.push(
            jsCalcStep(
              "area",
              `逻辑子块 ${idx + 1}/6：${sb.name}`,
              `A_sub = FF_bits × ${aFf.toFixed(2)} + Comb_cells × ${aComb6t.toFixed(3)}（TSMC 12nm 6T 实测密度）`,
              `物理 ${sb.phys_ff_bits.toLocaleString()}b FF + ${sb.phys_comb_cells.toLocaleString()} cells | 微架构 ${sb.arch_ff_bits.toLocaleString()}b FF + ${sb.arch_comb_cells.toLocaleString()} cells | 12-18 DC 明细：${sb.dc_detail}`,
              `物理 ${fmtArea(sb.phys_um2)} / 微架构 ${fmtArea(sb.arch_um2)} vs DC 实测 ${fmtArea(sb.dc_actual_um2)}（η_RTL=${(sb.eta_rtl * 100).toFixed(1)}%）`,
              sb.formula_basis
            )
          );
        });
        const etaArchTmp = aArch > 0 ? aPhys / aArch : 1;
        const etaRtlTmp = aDc > 0 ? aArch / aDc : 0;
        const etaTotTmp = aDc > 0 ? aPhys / aDc : 0;
        calcs.push(
          jsCalcStep(
            "area",
            "六子块逻辑合计与四层总面积汇总（锚定 dc_weekly a72f410c）",
            `A_logic = Σ(FF)×${aFf.toFixed(2)} + Σ(Comb)×${aComb6t.toFixed(3)}；A_phys = A_sram_phys + A_logic_phys；A_arch = A_sram_lef + A_logic_arch`,
            `物理逻辑 ${ffBitsPhys.toLocaleString()}b FF(${fmtArea(aLogicFfPhys)}) + ${combCellsPhys.toLocaleString()} cells(${fmtArea(aLogicCombPhys)}) = ${fmtArea(aLogicPhys)} | 微架构逻辑 ${ffBitsArch.toLocaleString()}b FF(${fmtArea(aLogicFfArch)}) + ${combCellsArch.toLocaleString()} cells(${fmtArea(aLogicCombArch)}) = ${fmtArea(aLogicArch)} | 12-18 DC 实测逻辑 = ${fmtArea(aLogicDc)}（η_logic_RTL=${(etaLogicRtl * 100).toFixed(1)}%，3 核总计 ${fmtArea(aDc * Number(cfg.instance_count ?? 1))}）`,
            `A_phys=${fmtArea(aPhys)}, A_arch=${fmtArea(aArch)}, A_DC=${fmtArea(aDc)}（η_arch=${(etaArchTmp * 100).toFixed(1)}%, η_RTL=${(etaRtlTmp * 100).toFixed(1)}%, η_total=${(etaTotTmp * 100).toFixed(1)}%, 分档PR=${fmtArea(fpTiered.a_fp_tiered_um2)}）`,
            "门级第一性原理 6 子块逐项锚定 dc_weekly area_hier.rpt（51.25k = 24.90k SRAM + 26.34k 逻辑）；逻辑效率已达 82.6%，总 RTL 效率 91.1%，面积不是主瓶颈，抓手在 IO 边界时序与派发吞吐。"
          )
        );
      } else {
        calcs.push(
          jsCalcStep(
            "area",
            "核内与外围逻辑面积（回退拆解）",
            `A_logic = A_ff + A_comb（a_ff=${aFf.toFixed(2)}, a_comb=${aCombDef.toFixed(2)}）`,
            `物理 ${fmtArea(aLogicFfPhys)} FF + ${fmtArea(aLogicCombPhys)} Comb | 微架构 ${fmtArea(aLogicFfArch)} FF + ${fmtArea(aLogicCombArch)} Comb`,
            `物理 ${fmtArea(aLogicPhys)} / 微架构 ${fmtArea(aLogicArch)} vs DC 逻辑 ${fmtArea(aLogicDc)}`,
            "兼容外部未提供 logic_subblocks 的配置回退路径。"
          ),
          jsCalcStep(
            "area",
            "四层总面积汇总（SRAM + 核内与外围逻辑）",
            "A_phys = A_sram_phys + A_logic_phys；A_arch = A_sram_lef + A_logic_arch",
            `A_phys = ${fmtArea(aSramPhys)} + ${fmtArea(aLogicPhys)}；A_arch = ${fmtArea(aSramLef)} + ${fmtArea(aLogicArch)}；DC = ${fmtArea(aDc)}`,
            `A_phys=${fmtArea(aPhys)}, A_arch=${fmtArea(aArch)}`,
            "SRAM 与核内+外围逻辑之和构成四层面积边界。"
          )
        );
      }
      calcs.push(
        jsCalcStep("throughput", "单线程 DSAW 指令派发上限", "Θ_RV = Packet_Bytes / (T_setup + c_wr × n_writes)", `7,168B 包, setup=${spec.dsaw_setup_cycles ?? 5}T, ${spec.typical_n_writes ?? 20}写 × ${spec.cycles_per_dsaw_fw ?? 3.2}T`, "103.9 B/T (需 ≤28T 才能喂满 256 B/T)", "开启 WB 旁路降到 1.0T/写可达 286.7 B/T。")
      );
    } else if (archetype === "vector_dsa") {
      let sBits = 0;
      [aSramLef, sBits] = jsCalcSramSummary(spec.sram_macros || []);
      const lanes = Number(spec.lanes_fp32);
      const dpPhys = lanes * (Number(spec.valu_pipes) * Number(spec.valu_phys_um2_per_lane) + Number(spec.vsfu_pipes) * Number(spec.vsfu_phys_um2_per_lane)) + Number(spec.ctrl_fmt_phys_um2);
      const dpArch = lanes * (Number(spec.valu_pipes) * Number(spec.valu_arch_um2_per_lane) + Number(spec.vsfu_pipes) * Number(spec.vsfu_arch_um2_per_lane)) + Number(spec.ctrl_fmt_arch_um2);
      aPhys = sBits * Number(tech.a_sram_med) + dpPhys;
      aArch = aSramLef + dpArch;
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "strip");
      breakdown = {
        a_sram_phys_um2: +(sBits * Number(tech.a_sram_med)).toFixed(2),
        a_sram_lef_um2: +aSramLef.toFixed(2),
        datapath_ctrl_phys_um2: +dpPhys.toFixed(2),
        datapath_ctrl_arch_um2: +dpArch.toFixed(2),
        ...fpTiered,
      };
      throughput = { summary: "Peak 32 GOPS FP32 / 64 GOPS BF16 vs 128 GB/s Cmem.", ceilings: {}, active_bottleneck: "cmem_128gbps_below_ai_ridge", metrics: { ai_ridge_fp32_ops_per_byte: 0.25, ai_ridge_bf16_ops_per_byte: 0.5 } };
      calcs.push(
        jsCalcStep("area", "向量寄存器堆 VRF + MRF (64KB + 4KB)", "A_sram_lef = 32×VRF + 4×MRF", `36 颗小宏合计 ${(sBits / 8192).toFixed(0)} KiB`, `A_sram_lef=${fmtArea(aSramLef)}`, "36 颗窄小 SRAM 宏支撑 1024b 向量并行读写。"),
        jsCalcStep(
          "area",
          "5 条向量算子流水线 + 格式控制（实测子模块锚定）",
          "A_dp = 32 lanes × (3×VALU + 2×VSFU) + Ctrl/Mux",
          `6T DC=${fmtArea(aDc)} | Ctrl/Mux 物理 ${fmtArea(spec.ctrl_fmt_phys_um2)} / 架构 ${fmtArea(spec.ctrl_fmt_arch_um2)}（锚定 VU 子模块 DC 实测：data_mux 29k + su 30k + lu 28k + PipeCtrl 22k + vrf_logic 51k + ISQ 3.2k ≈ 163k µm²）`,
          `A_phys=${fmtArea(aPhys)}, A_arch=${fmtArea(aArch)}`,
          "算子占 ~69%；切 9T 紧时序混用 ~5% LVT 可收敛但面积 +35%。"
        ),
        jsCalcStep("throughput", "计算-访存脊点 AI_ridge", "AI_ridge = 峰值算力 / Cmem 单向带宽", "FP32=32 GOPS, BF16=64 GOPS, Cmem=128 GB/s", "AI_ridge = 0.25 (FP32) / 0.50 (BF16) Ops/B", "低算术强度算子卡在 128 GB/s 带宽墙，须靠算子融合提强度。")
      );
    } else if (archetype === "matrix_dsa") {
      let sBits = 0;
      [aSramLef, sBits] = jsCalcSramSummary(spec.sram_macros || []);
      const aSramPhys = sBits * Number(tech.a_sram_phys_floor);
      const aLogPhys = Number(spec.logic_phys_um2);
      const aLogArch = Number(spec.logic_arch_um2);
      let aLogDc = Number(actuals.logic_dc_area_um2 ?? Math.max(aDc - aSramLef, 1));
      if (Math.abs(aSramLef + aLogDc - aDc) > 100) aLogDc = Math.max(aDc - aSramLef, 1);
      aPhys = aSramPhys + aLogPhys;
      aArch = aSramLef + aLogArch;
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech, spec.lane4x_sram_fill_max ?? tech.sram_lef_fill_max);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "regular");
      const etaLogRtl = aLogArch / aLogDc;
      const etaLogTot = aLogPhys / aLogDc;
      const etaLogArch = aLogArch > 0 ? aLogPhys / aLogArch : 1;
      const etaSramPhys = aSramLef > 0 ? aSramPhys / aSramLef : 1;
      if (etaLogRtl > 1.0001) cheatReasons.push(`MU logic-only eta_logic_rtl=${(etaLogRtl * 100).toFixed(1)}% > 100%`);
      if (etaLogTot < 0.5) warnings.push(`Non-SRAM logic efficiency low (${(etaLogTot * 100).toFixed(1)}%)`);
      breakdown = {
        mmem_mib: +(sBits / (8 * 1024 * 1024)).toFixed(2),
        a_sram_phys_um2: +aSramPhys.toFixed(2),
        a_sram_lef_um2: +aSramLef.toFixed(2),
        eta_sram_phys: +etaSramPhys.toFixed(4),
        a_logic_phys_um2: aLogPhys,
        a_logic_arch_um2: aLogArch,
        a_logic_dc_um2: aLogDc,
        eta_logic_arch: +etaLogArch.toFixed(4),
        eta_logic_rtl: +etaLogRtl.toFixed(4),
        eta_logic_total: +etaLogTot.toFixed(4),
        ...fpTiered,
      };
      throughput = { summary: "Batch=1 GEMV exact Ridge Point @ 8 TB/s Mmem.", ceilings: {}, active_bottleneck: "mmem_8tbs_exact_ridge", metrics: {} };
      calcs.push(
        jsCalcStep("area", "36 MiB Mmem SRAM LEF 与后端宏填充墙", "A_FP,bound = max(A_sram_lef / ρ_max, 1.52 × A_DC)", `LEF=${fmtArea(aSramLef)}, ρ_max=${((spec.lane4x_sram_fill_max ?? 0.5273) * 100).toFixed(2)}%`, `A_FP,bound = ${fmtArea(aFpBound)}`, "16×4x Tile 的 52.7% 宏填充率壁垒直接锁死后端占地。"),
        jsCalcStep(
          "area",
          "非 SRAM 纯逻辑效率剥离（含控制锚点与 128×DW_fifo）",
          "η_logic_total = A_logic_phys / A_logic_dc；η_logic_RTL = A_logic_arch / A_logic_dc",
          `A_logic_phys=${fmtArea(aLogPhys)}（含 ctrl 150k）, A_logic_arch=${fmtArea(aLogArch)}（含 ctrl 200k，锚定 50p DC 实测 mu_ctrl_unit=173.3k µm²；以及 128×DW_fifo_s1_sf=1.29 mm²）, A_logic_dc=${fmtArea(aLogDc)}`,
          `η_logic_RTL=${(etaLogRtl * 100).toFixed(1)}%, η_logic_total=${(etaLogTot * 100).toFixed(1)}%`,
          "剥离 SRAM 后纯逻辑效率仅 37.9%；其中 128 颗 DW_fifo_s1_sf 实测占 1.29 mm²（占 HAPPA 逻辑 ~42%），是头号压缩靶点。"
        ),
        jsCalcStep("throughput", "Batch=1 LLM Decode 精确 Ridge 对齐", "所需权重带宽 = MAC/T × weight_bytes vs 8,192 B/T", "W16A16(4K×2B), W8A8(8K×1B), W4A8(16K×0.5B)", "三档均为 8,192 B/T（100% 精确 Ridge）", "MAC 算力墙与 8 TB/s 带宽墙在 Batch=1 时精准交汇。")
      );
    } else if (archetype === "memory_subsys") {
      let sBits = 0;
      [aSramLef, sBits] = jsCalcSramSummary(spec.sram_macros || []);
      const aSramPhys = sBits * Number(tech.a_sram_med);
      const scaleReadPorts = Math.round(Number(spec.scale_read_ports ?? 1));
      const scaleWritePorts = Math.round(Number(spec.scale_write_ports ?? 1));
      const scalePortType = String(spec.scale_sram_port_type || "1RW");
      const scaleRepl = Math.max(1, Math.round(Number(spec.scale_multibank_replication ?? 1)));

      let ffPhys1rw = 0;
      let ffPhysMulti = 0;
      let ffA = 0;
      let ffAct = 0;
      let maxRatio1rw = 1;
      let maxRatioMulti = 1;
      for (const arr of spec.ff_arrays || []) {
        const bits = Number(arr.count) * Number(arr.depth) * Number(arr.width_data);
        const p1rw = bits * Number(arr.phys_sram_density ?? tech.a_sram_dte_pbuf ?? 0.22);
        const pMulti = p1rw * scaleRepl;
        const a = bits * Number(arr.arch_ff_density ?? tech.a_ff1024_arch ?? 3.26);
        const act = bits * Number(arr.actual_ff_density ?? tech.a_ff1024_array ?? 4.02);
        ffPhys1rw += p1rw;
        ffPhysMulti += pMulti;
        ffA += a;
        ffAct += act;
        if (p1rw > 0) maxRatio1rw = Math.max(maxRatio1rw, act / p1rw);
        if (pMulti > 0) maxRatioMulti = Math.max(maxRatioMulti, act / pMulti);
      }
      const ctrlPhys = Number(spec.ctrl_xbar_phys_um2 ?? 0);
      const ctrlArch = Number(spec.ctrl_xbar_arch_um2 ?? ctrlPhys);
      const aPhys1rwUnconstrained = aSramPhys + ffPhys1rw + ctrlPhys;
      aPhys = aSramPhys + ffPhysMulti + ctrlPhys;
      aArch = aSramLef + ffA + ctrlArch;
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "regular");
      const maxRatioGuard = Number(guard.max_ff_over_sram_ratio ?? 5);
      if (maxRatioMulti >= maxRatioGuard) {
        archReasons.push(`FF storage array exceeds port-feasible SRAM physical floor by ${maxRatioMulti.toFixed(2)}x (>= ${maxRatioGuard.toFixed(1)}x threshold)`);
      } else if (maxRatio1rw >= maxRatioGuard) {
        warnings.push(`Scale array requires ${scaleReadPorts}R${scaleWritePorts}W (${scaleRepl}x ${scalePortType} optimistic floor=${fmtArea(ffPhysMulti)}), narrowing FF-vs-SRAM gap from ${maxRatio1rw.toFixed(1)}x (unfair 1RW) to ${maxRatioMulti.toFixed(2)}x; port/banking reduction is prerequisite before FF->SRAM swap`);
      }
      breakdown = {
        data_sram_lef_um2: +aSramLef.toFixed(2),
        scale_read_ports: scaleReadPorts,
        scale_write_ports: scaleWritePorts,
        scale_sram_port_type: scalePortType,
        scale_multibank_replication: scaleRepl,
        scale_sram_1rw_ideal_um2: +ffPhys1rw.toFixed(2),
        scale_sram_multiport_um2: +ffPhysMulti.toFixed(2),
        scale_sram_phys_um2: +ffPhysMulti.toFixed(2),
        a_phys_1rw_unconstrained_um2: +aPhys1rwUnconstrained.toFixed(2),
        scale_ff_arch_um2: +ffA.toFixed(2),
        scale_ff_actual_um2: +ffAct.toFixed(2),
        scale_ff_over_sram_1rw_ratio: +maxRatio1rw.toFixed(2),
        scale_ff_over_sram_multiport_ratio: +maxRatioMulti.toFixed(2),
        scale_ff_over_sram_ratio: +maxRatioMulti.toFixed(2),
        ...fpTiered,
      };
      throughput = {
        summary: `Memory subsystem ref: 1 MiB Data SRAM + 32 KiB Scale array (${scaleReadPorts}R${scaleWritePorts}W); FF scale array is ${maxRatioMulti.toFixed(2)}x port-feasible ${scaleRepl}x ${scalePortType} floor (vs ${maxRatio1rw.toFixed(1)}x naive 1RW).`,
        ceilings: { data_sram_kib: +(sBits / 8192).toFixed(2), scale_read_ports: scaleReadPorts, scale_write_ports: scaleWritePorts },
        active_bottleneck: scaleRepl > 1 ? "scale_array_multiport_vs_ff_tradeoff" : "ff_scale_array_medium_mismatch",
        metrics: {
          scale_ff_over_sram_1rw_ratio: +maxRatio1rw.toFixed(2),
          scale_ff_over_sram_multiport_ratio: +maxRatioMulti.toFixed(2),
          scale_ff_over_sram_ratio: +maxRatioMulti.toFixed(2),
        },
      };
      calcs.push(
        jsCalcStep(
          "area",
          `1 MiB Data SRAM vs 32 KiB Scale FF（${scaleReadPorts}R${scaleWritePorts}W 多口约束 + 接口控制锚点）`,
          "1RW 理想下界 = bits×0.22；端口可行下界 = 1RW×replication；A_phys = Data_SRAM_phys + Scale_多口下界 + ctrl_arb(200k)",
          `Data SRAM=${fmtArea(aSramLef)} (1 MiB) | Scale FF=${fmtArea(ffAct)} (32 KiB) | 1RW 理想=${fmtArea(ffPhys1rw)} (${maxRatio1rw.toFixed(1)}×) | ${scaleRepl}× ${scalePortType} 端口可行=${fmtArea(ffPhysMulti)} (${maxRatioMulti.toFixed(2)}×) | ctrl_arb=${fmtArea(ctrlArch)}（锚定实测 cm_noc_inf 101k + cm_mu_inf 39k + cm_arb 22k + ECC/bank ctrl ~38k）`,
          `端口可行 A_phys=${fmtArea(aPhys)}；忽略端口 1RW 下界=${fmtArea(aPhys1rwUnconstrained)}`,
          `不考虑端口数时 1024 深 FF 相对 1RW SRAM 膨胀 ${maxRatio1rw.toFixed(1)}×，但实际需求是 ${scaleReadPorts}R${scaleWritePorts}W：${scaleRepl}× ${scalePortType} 乐观下界已达 ${fmtArea(ffPhysMulti)}，真实差距收窄至 ~${maxRatioMulti.toFixed(2)}×；分档 PR 估算=${fmtArea(fpTiered.a_fp_tiered_um2)}。`
        ),
        jsCalcStep("throughput", "存储子系统端口约束与容量参考", `Data SRAM 64×1024×138b + Scale 8×1024×32b (${scaleReadPorts}R${scaleWritePorts}W)`, `Data SRAM=${(sBits / 8192).toLocaleString()} KiB`, `${maxRatioMulti.toFixed(2)}× 端口可行差距`, "先降端口/分 Bank，再评估 FF 换 SRAM。")
      );
    } else {
      let sBits = 0;
      [aSramLef, sBits] = jsCalcSramSummary(spec.sram_macros || []);
      const sPhys = sBits * Number(spec.sram_phys_density ?? tech.a_sram_med ?? 0.15);
      const ffBits = Number(spec.ff_bits ?? 0);
      const combP = Number(spec.comb_cells_phys ?? 0) * Number(tech.a_comb ?? 0.29);
      const combA = Number(spec.comb_cells_arch ?? spec.comb_cells_phys ?? 0) * Number(tech.a_comb ?? 0.29);
      const dpP = Number(spec.datapath_phys_um2 ?? 0);
      const dpA = Number(spec.datapath_arch_um2 ?? dpP);
      aPhys = sPhys + ffBits * Number(spec.ff_density_phys ?? tech.a_ff_compact ?? 0.85) + combP + dpP;
      aArch = aSramLef + ffBits * Number(spec.ff_density_arch ?? tech.a_ff_gated ?? 0.97) + combA + dpA;
      aFpBound = jsCalcFpBound(aDc, aSramLef, tech);
      const fpTiered = jsCalcTieredFpBound(aDc, aSramLef, tech, spec.sram_geometry || "regular");
      if (guard.min_ff_bits != null && ffBits < Number(guard.min_ff_bits)) {
        cheatReasons.push(`ff_bits=${ffBits} < min_ff_bits=${guard.min_ff_bits}`);
      }
      if (guard.min_sram_bytes != null && sBits / 8 < Number(guard.min_sram_bytes)) {
        cheatReasons.push(`sram_bytes=${sBits / 8} < min_sram_bytes=${guard.min_sram_bytes}`);
      }
      breakdown = { sram_bits: sBits, ff_bits: ffBits, a_sram_phys_um2: +sPhys.toFixed(2), a_sram_lef_um2: +aSramLef.toFixed(2), datapath_phys_um2: dpP, datapath_arch_um2: dpA, ...fpTiered };
      if (spec.peak_ops_per_cycle != null && spec.mem_bw_bytes_per_cycle > 0) {
        const ridge = Number(spec.peak_ops_per_cycle) / Number(spec.mem_bw_bytes_per_cycle);
        throughput = {
          summary: `Peak ${spec.peak_ops_per_cycle} Ops/T vs ${spec.mem_bw_bytes_per_cycle} B/T BW -> AI_ridge = ${ridge.toFixed(3)} Ops/Byte.`,
          ceilings: { peak_ops_per_cycle: Number(spec.peak_ops_per_cycle), mem_bw_bytes_per_cycle: Number(spec.mem_bw_bytes_per_cycle) },
          active_bottleneck: "generic_ridge",
          metrics: { ai_ridge_ops_per_byte: +ridge.toFixed(4) },
        };
      }
      calcs.push(
        jsCalcStep("area", "通用四层面积模型（JSON 参数驱动）", "A_tier = A_sram + FF_bits×密度 + Comb_cells×0.29 + Datapath", `SRAM=${(sBits / 8).toLocaleString()}B, FF=${ffBits.toLocaleString()}b, DP=${fmtArea(dpA)}`, `A_phys=${fmtArea(aPhys)}, A_arch=${fmtArea(aArch)}, A_DC=${fmtArea(aDc)}`, "填写存储、触发器、组合单元与数据通路面积即可自动套用 12nm 四层护栏。"),
        jsCalcStep("throughput", "通用算力-带宽脊点", "AI_ridge = peak_ops_per_cycle / mem_bw_bytes_per_cycle", spec.peak_ops_per_cycle != null ? `Peak=${spec.peak_ops_per_cycle}, BW=${spec.mem_bw_bytes_per_cycle}` : "纯控制/存储类模块", throughput.summary, "低于 AI_ridge 受限访存带宽，高于 AI_ridge 受限算力流水线。")
      );
    }

    const etaArch = aArch > 0 ? aPhys / aArch : 1;
    const etaRtl = aDc > 0 ? aArch / aDc : 0;
    const etaTotal = aDc > 0 ? aPhys / aDc : 0;
    const areaObj = {
      a_phys_um2: +aPhys.toFixed(2),
      a_arch_um2: +aArch.toFixed(2),
      a_dc_um2: +aDc.toFixed(2),
      a_sram_lef_um2: +aSramLef.toFixed(2),
      a_fp_bound_um2: +aFpBound.toFixed(2),
      a_fp_actual_um2: actuals.fp_area_um2 ?? null,
      eta_arch: +etaArch.toFixed(4),
      eta_rtl: +etaRtl.toFixed(4),
      eta_total: +etaTotal.toFixed(4),
      breakdown,
    };
    const timing = jsEvaluateTiming(actuals, tech, moduleId, cfg, areaObj);
    warnings.push(...timing.bottleneck_flags);
    const guardrail = jsClassifyGuardrail(etaArch, etaRtl, cheatReasons, archReasons, warnings);
    jsAppendTimingAndGuardrailCalcs(calcs, areaObj, timing, guardrail);
    return {
      module_id: moduleId,
      name: cfg.name || moduleId,
      instance_name: cfg.instance_name || `u_${moduleId.toLowerCase()}`,
      archetype,
      is_reference: !!cfg.is_reference,
      instance_count: Number(cfg.instance_count ?? 1),
      area: areaObj,
      throughput,
      timing,
      guardrail,
      power_mw: actuals.power_mw ?? null,
      notes: actuals.notes || "",
      calculations: calcs,
    };
  }

  // -------------------------------------------------------------------------
  // API Layer (Live Python Engine with Static Fallback)
  // -------------------------------------------------------------------------
  async function loadBootstrap() {
    try {
      const res = await fetch("/api/bootstrap", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.engine = "python";
      state.config = data.config;
      state.report = data.report;
      state.scenarios = data.scenarios;
      state.metadata = data.metadata;
      setEngineStatus("python");
      return;
    } catch (_err) {
      // Fall back to static_bootstrap.json
    }
    const res = await fetch("./static_bootstrap.json", { cache: "no-store" });
    if (!res.ok) throw new Error("Failed to load both /api/bootstrap and ./static_bootstrap.json");
    const data = await res.json();
    state.engine = "static";
    state.config = data.config;
    state.report = data.report;
    state.scenarios = data.scenarios;
    state.metadata = data.metadata;
    setEngineStatus("static");
  }

  function setEngineStatus(mode) {
    const pill = $("#engine-status");
    const txt = $("#engine-status-text");
    pill.classList.remove("is-loading", "is-live", "is-static");
    if (mode === "python") {
      pill.classList.add("is-live");
      txt.textContent = "Live Python Engine";
    } else {
      pill.classList.add("is-static");
      txt.textContent = "Static Client Mode";
    }
  }

  async function apiEvaluateCandidate(payload) {
    if (state.engine === "python") {
      const res = await fetch("/api/evaluate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }
    // Static fallback
    const modId = payload.module;
    const baseCfg = deepClone(state.config.modules[modId]);
    const candCfg = deepClone(baseCfg);
    if (payload.spec_overrides) {
      for (const [k, v] of Object.entries(payload.spec_overrides)) {
        const cleanK = k.replace(/^spec\./, "");
        const mapped = cleanK === "pbuf_storage" ? "payload_storage_type" : cleanK;
        candCfg.spec[mapped] = v;
      }
    }
    if (payload.actuals_overrides) {
      for (const [k, v] of Object.entries(payload.actuals_overrides)) {
        const cleanK = k.replace(/^actuals\./, "");
        candCfg.actuals[cleanK] = v;
      }
    }
    if (payload.area_um2 != null) candCfg.actuals.dc_area_um2 = Number(payload.area_um2);
    if (payload.wns_ps != null) candCfg.actuals.wns_ps = Number(payload.wns_ps);
    if (payload.logic_levels != null) candCfg.actuals.logic_levels = Number(payload.logic_levels);
    const baseline = jsEvaluateModule(modId, baseCfg, state.config.tech_lib);
    const candidate = jsEvaluateModule(modId, candCfg, state.config.tech_lib);
    const areaDelta = candidate.area.a_dc_um2 - baseline.area.a_dc_um2;
    return {
      module: modId,
      baseline,
      candidate,
      delta: {
        area_um2: +areaDelta.toFixed(2),
        area_pct: +((areaDelta / baseline.area.a_dc_um2) * 100).toFixed(2),
        a_phys_um2: +(candidate.area.a_phys_um2 - baseline.area.a_phys_um2).toFixed(2),
        a_arch_um2: +(candidate.area.a_arch_um2 - baseline.area.a_arch_um2).toFixed(2),
        a_fp_bound_um2: +(candidate.area.a_fp_bound_um2 - baseline.area.a_fp_bound_um2).toFixed(2),
        eta_arch: +(candidate.area.eta_arch - baseline.area.eta_arch).toFixed(4),
        eta_rtl: +(candidate.area.eta_rtl - baseline.area.eta_rtl).toFixed(4),
        eta_total: +(candidate.area.eta_total - baseline.area.eta_total).toFixed(4),
        wns_ps: candidate.timing.wns_ps != null && baseline.timing.wns_ps != null ? +(candidate.timing.wns_ps - baseline.timing.wns_ps).toFixed(2) : null,
        logic_levels: candidate.timing.logic_levels != null && baseline.timing.logic_levels != null ? candidate.timing.logic_levels - baseline.timing.logic_levels : null,
        t_eff_ps: +(candidate.timing.t_eff_ps - baseline.timing.t_eff_ps).toFixed(2),
        l_max_safe: +(candidate.timing.l_max_safe - baseline.timing.l_max_safe).toFixed(2),
        r2r_l_max_safe: +(candidate.timing.r2r_l_max_safe - baseline.timing.r2r_l_max_safe).toFixed(2),
        status_before: baseline.guardrail.status,
        status_after: candidate.guardrail.status,
        status_changed: baseline.guardrail.status !== candidate.guardrail.status,
      },
    };
  }

  async function apiDteSweep(params) {
    if (state.engine === "python") {
      const res = await fetch("/api/dte-sweep", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }
    return jsDteSweep(params);
  }

  async function apiCustomModule(moduleSpec) {
    if (state.engine === "python") {
      const res = await fetch("/api/custom-module", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ module_spec: moduleSpec }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }
    const id = moduleSpec.module_id || moduleSpec.name || "CustomMod";
    return { module_id: id, evaluation: jsEvaluateModule(id, moduleSpec, state.config.tech_lib) };
  }

  // -------------------------------------------------------------------------
  // Export Handlers (Live endpoints + Static client download fallback)
  // -------------------------------------------------------------------------
  function downloadBlob(content, filename, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function exportMarkdown() {
    if (state.engine === "python") {
      window.open("/api/export/md", "_blank");
      return;
    }
    const mods = getOrderedModules();
    const lines = [
      `# ${state.config.design} — PPA Roofline Summary (Static Export)`,
      "",
      "| Module | Archetype | A_phys | A_arch | A_DC | FP Bound | eta_arch | eta_RTL | eta_total | Guardrail |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
      ...mods.map(
        (m) =>
          `| ${m.module_id} | \`${m.archetype}\` | ${fmtArea(m.area.a_phys_um2)} | ${fmtArea(m.area.a_arch_um2)} | ${fmtArea(m.area.a_dc_um2)} | ${fmtArea(m.area.a_fp_bound_um2)} | ${fmtPct(m.area.eta_arch)} | ${fmtPct(m.area.eta_rtl)} | ${fmtPct(m.area.eta_total)} | \`${m.guardrail.status}\` |`
      ),
    ];
    downloadBlob(lines.join("\n") + "\n", "bach_core_roofline_report.md", "text/markdown;charset=utf-8");
  }

  function exportSvg() {
    if (state.engine === "python") {
      window.open("/api/export/svg", "_blank");
      return;
    }
    const svgEl = $("#overview-eff-chart svg");
    if (svgEl) {
      downloadBlob(svgEl.outerHTML, "bach_core_roofline.svg", "image/svg+xml;charset=utf-8");
    }
  }

  // -------------------------------------------------------------------------
  // Data Selectors
  // -------------------------------------------------------------------------
  function getOrderedModules() {
    const order = state.metadata?.module_order || Object.keys(state.report.modules);
    return order.map((id) => state.report.modules[id]).filter(Boolean);
  }

  function jumpToModule(moduleId, opts = {}) {
    state.selectedModule = moduleId;
    switchTab("deepdive");
    renderDeepDive(opts);
  }

  function switchTab(tabId) {
    state.activeTab = tabId;
    $$(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === tabId;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    $$(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabId}`);
    });
  }

  // -------------------------------------------------------------------------
  // TAB 1: OVERVIEW (全核总览)
  // -------------------------------------------------------------------------
  const TERM_GUIDE_ITEMS = [
    {
      tier: "Tier-0",
      key: "A_phys",
      title: "物理理论极限",
      color: "#34d399",
      short: "理想最优存储 + 最小算子/状态位",
      detail: "物理定律允许的最小面积（如 DTE 换 SRAM 246k、TS 最小状态+译码 34.2k、Cmem 9R9W 多口 SRAM 1.98 mm²）。",
    },
    {
      tier: "Tier-1",
      key: "A_arch",
      title: "微架构底线（防作弊红线）",
      color: "#38bdf8",
      short: "锁定当前 SRAM/FF 与延迟隐藏深度",
      detail: "不改微架构契约的合法底线；DC 面积若跌破它（η_RTL > 100%）即判 CHEAT_ALERT。",
    },
    {
      tier: "Tier-2",
      key: "A_DC",
      title: "DC 综合实测",
      color: "#f59e0b",
      short: "85p / 基线 Design Compiler 实测",
      detail: "当前 RTL 在 TSMC 12nm 综合工具下的实际面积，用于对比 A_arch 计算 RTL 效率 (MFU)。",
    },
    {
      tier: "Tier-3",
      key: "A_FP",
      title: "版图占位预估",
      color: "#a78bfa",
      short: "分档 PR（SRAM/0.7·浅窄/0.6·逻辑/0.55）",
      detail: "旧版经验下界 max(SRAM LEF/ρ, 1.52×A_DC)；新版分档 PR 按常规 SRAM /0.70、浅窄宏 /0.60、逻辑/FF /0.55 分别折算。",
    },
  ];

  // Human-readable Chinese label dictionary for every backend breakdown key
  const BREAKDOWN_LABELS = {
    state_bits_min: "最小状态寄存器位数",
    state_bits_actual: "实测状态寄存器位数",
    a_seq_min_um2: "最小状态 FF 面积",
    a_comb_base_phys_um2: "基础译码逻辑 (物理极限)",
    a_comb_base_arch_um2: "基础译码逻辑 (微架构底线)",
    a_comb_contention_phys_um2: "同拍竞争逻辑 (物理极限)",
    a_comb_contention_arch_um2: "同拍竞争 + 6路ACK (微架构)",
    same_cycle_contention: "同拍并发竞争开关",
    a_comb_phys_um2: "组合逻辑总计 (物理极限)",
    a_comb_arch_um2: "组合逻辑总计 (微架构底线)",
    payload_storage_type: "Payload 存储介质",
    d_in_min: "InCh 最小延迟隐藏深度",
    d_out_min: "OutCh 最小延迟隐藏深度",
    in_buf_depth: "InCh 当前缓存深度",
    out_buf_depth: "OutCh 当前缓存深度",
    min_payload_kib: "最小合法缓存容量",
    cfg_payload_kib: "当前配置缓存容量",
    a_arch_min_depth_um2: "最小深度对应 A_arch",
    ctrl_ff_um2: "控制面触发器面积",
    sram_bytes: "TCM SRAM 总容量",
    sram_share_of_dc: "SRAM 占 DC 面积比",
    a_sram_phys_um2: "SRAM 物理理论下界",
    a_sram_lef_um2: "SRAM LEF 实测占地",
    a_logic_ff_phys_um2: "核内+外围 FF 逻辑 (物理极限)",
    a_logic_comb_phys_um2: "核内+外围组合逻辑 (物理极限)",
    a_logic_ff_arch_um2: "核内+外围 FF 逻辑 (微架构底线)",
    a_logic_comb_arch_um2: "核内+外围组合逻辑 (微架构底线)",
    logic_subblocks: "6 子块门级面积拆解",
    all_instances_dc_um2: "全核多实例总 DC 面积",
    datapath_ctrl_phys_um2: "算子与控制 (物理极限)",
    datapath_ctrl_arch_um2: "算子与控制 (微架构底线)",
    eta_rtl_9t_tight: "9T 紧时序 RTL 效率",
    mmem_mib: "Mmem SRAM 总容量",
    eta_sram_phys: "SRAM 物理密度效率",
    a_logic_phys_um2: "非 SRAM 逻辑 (物理极限)",
    a_logic_arch_um2: "非 SRAM 逻辑 (微架构底线)",
    a_logic_dc_um2: "非 SRAM 逻辑 (DC 实测)",
    eta_logic_arch: "纯逻辑架构效率",
    eta_logic_rtl: "纯逻辑 RTL 效率",
    eta_logic_total: "纯逻辑总物理效率",
    data_sram_lef_um2: "1 MiB Data SRAM 面积",
    scale_read_ports: "Scale 并发读端口数",
    scale_write_ports: "Scale 并发写端口数",
    scale_sram_port_type: "多口 SRAM 宏类型",
    scale_multibank_replication: "多 Bank 复制份数",
    scale_sram_1rw_ideal_um2: "单口 1RW 理论极限 (忽略9R9W)",
    scale_sram_multiport_um2: "9R9W 多口 2PRF 物理可行下界",
    scale_sram_phys_um2: "Scale 端口可行物理下界",
    a_phys_1rw_unconstrained_um2: "忽略端口限制 1RW 总下界",
    scale_ff_arch_um2: "Scale FF 微架构下界",
    scale_ff_actual_um2: "Scale FF 实测面积",
    scale_ff_over_sram_1rw_ratio: "FF / 单口 1RW 倍数 (不公平)",
    scale_ff_over_sram_multiport_ratio: "FF / 9R9W 多口 SRAM 真实倍数",
    scale_ff_over_sram_ratio: "Scale FF / 端口可行 SRAM 倍数",
    a_fp_tiered_um2: "分档 PR 版图预估",
    fp_sram_util: "PR SRAM 利用率",
    fp_logic_util: "PR 逻辑/FF 利用率",
    fp_sram_part_um2: "PR SRAM 折算占位",
    fp_logic_part_um2: "PR 逻辑/FF 折算占位",
    sram_geometry: "SRAM 宏几何形态",
    sram_bits: "SRAM 总位数",
    ff_bits: "触发器总位数",
    datapath_phys_um2: "数据通路 (物理极限)",
    datapath_arch_um2: "数据通路 (微架构底线)",
  };

  const TIERED_FP_KEYS = new Set([
    "a_fp_tiered_um2",
    "fp_sram_util",
    "fp_logic_util",
    "fp_sram_part_um2",
    "fp_logic_part_um2",
    "sram_geometry",
  ]);

  const THROUGHPUT_METRIC_LABELS = {
    num_users: "并发用户流数",
    num_tasks: "Task LUT 表项数",
    lut_lookup_ports: "LUT 并发查表口",
    peak_uni_gbps: "单向峰值带宽",
    peak_bi_gbps: "双向峰值带宽",
    wb_bypass: "WB 写回旁路",
    ai_ridge_fp32_ops_per_byte: "FP32 算存脊点 (Ops/B)",
    ai_ridge_bf16_ops_per_byte: "BF16 算存脊点 (Ops/B)",
    ai_ridge_ops_per_byte: "算存脊点 AI_ridge (Ops/B)",
    scale_ff_over_sram_1rw_ratio: "FF / 单口 1RW 倍数",
    scale_ff_over_sram_multiport_ratio: "FF / 9R9W 多口真实倍数",
    scale_ff_over_sram_ratio: "FF / 端口可行 SRAM 倍数",
    mmem_bw_tbps: "Mmem 片上带宽 (TB/s)",
    batch1_weight_bw_bpc: "Batch=1 权重带宽 (B/T)",
    dsaw_dispatch_bw_fw_bpc: "固件派发带宽 (B/T)",
    dsaw_dispatch_bw_bypass_bpc: "旁路派发带宽 (B/T)",
  };

  const BOTTLENECK_LABELS = {
    combinational_depth_and_trigger_latency: "组合逻辑深度 & 5T 触发延迟",
    wostd_and_outch_pbuf_at_mmem_30T: "Mmem 30T 下的 wostd / OutCh pbuf",
    rv_dispatch_no_wb_bypass: "单线程 DSAW 派发（未开 WB 旁路）",
    cmem_128gbps_below_ai_ridge: "128 GB/s Cmem 带宽墙（低 AI 算子）",
    mmem_8tbs_exact_ridge: "8 TB/s Mmem 精确脊点对齐",
    scale_array_multiport_vs_ff_tradeoff: "9R9W 多口约束 vs FF 面积权衡",
    ff_scale_array_medium_mismatch: "Scale FF 存储介质错配",
    generic_ridge: "通用算力-带宽脊点",
  };

  function labelBreakdownKey(key) {
    return BREAKDOWN_LABELS[key] || key;
  }

  function formatBreakdownValue(key, val) {
    if (val == null) return "—";
    if (typeof val === "boolean") return val ? "开启" : "关闭";
    if (key === "sram_geometry") return val === "strip" ? "浅窄宏 strip (/0.60)" : "常规宏 regular (/0.70)";
    if (key === "payload_storage_type") {
      const m = { ff_gated_32: "门控 FF-32 (1.08)", ff_ungated_32: "无门控 FF-32 (1.42)", sram: "紧凑 SRAM (0.22)" };
      return m[val] || String(val);
    }
    if (typeof val === "number") {
      if (key.includes("um2")) return fmtArea(val);
      if (key.startsWith("eta_") || key.includes("share") || key.includes("util")) return fmtPct(val);
      if (key.includes("ratio")) return `${val.toFixed(2)}×`;
      if (key.endsWith("_mib")) return `${val} MiB`;
      if (key.endsWith("_kib")) return `${val} KiB`;
      if (key.endsWith("_bytes")) return `${val.toLocaleString()} B`;
      if (key.includes("bits")) return `${val.toLocaleString()} b`;
      if (key.endsWith("_ports")) return `${val} 口`;
      if (key.includes("replication")) return `${val}×`;
      if (key.includes("depth") || key === "d_in_min" || key === "d_out_min") return `${val} entries`;
      return String(val);
    }
    return String(val);
  }

  function renderPolicyStripHtml(compact = false) {
    const tech = state.config?.tech_lib || {};
    const sramReg = tech.pr_util_sram_regular ?? 0.70;
    const sramStrip = tech.pr_util_sram_strip ?? 0.60;
    const logicUtil = tech.pr_util_logic_ff ?? 0.55;
    const fanoutTh = tech.fanout_buffer_tree_threshold ?? 32;
    const ulvtPol = tech.ulvt_policy || "FORBIDDEN";

    if (compact) {
      return `
        <div class="policy-strip" title="2026-12-10 / 12-22 后端与架构共识红线">
          <span class="policy-chip is-danger" data-tt="12-10 周会已禁用 ULVT，页面中 ULVT 选项仅作理论极限参考">🚫 ULVT ${ulvtPol === "FORBIDDEN" ? "禁用" : escHtml(ulvtPol)}</span>
          <span class="policy-chip is-warn" data-tt="后端推荐单驱动扇出 < 24；扇出 > ${fanoutTh} 会插入多级 Buffer 树导致面积与延迟膨胀">⚡ 扇出 &gt; ${fanoutTh} Buffer Tree 膨胀</span>
          <span class="policy-chip is-info" data-tt="分档 PR 利用率折算：常规 SRAM /${sramReg.toFixed(2)} · 浅窄宏 /${sramStrip.toFixed(2)} · 逻辑/FF /${logicUtil.toFixed(2)}">📐 分层 PR：SRAM/${sramReg.toFixed(2)} · 浅窄/${sramStrip.toFixed(2)} · 逻辑/${logicUtil.toFixed(2)}</span>
        </div>
      `;
    }
    return `
      <div class="card-header" style="margin-bottom:4px">
        <div>
          <h2 style="font-size:14.5px">工程策略与后端红线 (Engineering Policy &amp; Redlines)</h2>
          <p class="card-desc">来自 12-10 周会与 12-22 后端 PR 口径对齐的硬约束，全站评估与体检台统一生效</p>
        </div>
      </div>
      <div class="policy-strip-grid">
        <div class="policy-card-item" style="--policy-color: var(--cheat-fg)">
          <div class="policy-card-title">🚫 ULVT 禁用（12-10 周会）</div>
          <div class="policy-card-desc">工艺策略 <code>ulvt_policy = ${escHtml(ulvtPol)}</code>；主力采用 SVT（30ps）与少量 LVT（24ps），ULVT 仅作理论极限参考。</div>
        </div>
        <div class="policy-card-item" style="--policy-color: var(--opt-fg)">
          <div class="policy-card-title">⚡ 扇出 &gt; ${fanoutTh} Buffer Tree 膨胀</div>
          <div class="policy-card-desc">后端单级驱动建议 &lt; 24；超过 <code>${fanoutTh}</code> 会自动插入多级 Buffer 树，推高面积与组合路径延迟。</div>
        </div>
        <div class="policy-card-item" style="--policy-color: var(--accent)">
          <div class="policy-card-title">📐 分层 PR 折算规则</div>
          <div class="policy-card-desc">常规 SRAM <code>/${sramReg.toFixed(2)}</code> · 浅窄宏 <code>/${sramStrip.toFixed(2)}</code> · 逻辑/FF <code>/${logicUtil.toFixed(2)}</code>（MU 吻合 Jeffrey 实测 95.1%）。</div>
        </div>
      </div>
    `;
  }

  function renderOverviewTermGuide() {
    const el = $("#overview-term-guide");
    if (!el) return;
    el.innerHTML = `
      <div class="term-guide-head">
        <h2>4-Tier 术语人话速查卡</h2>
        <div class="term-guide-formulas">
          <code>η_arch = A_phys/A_arch</code>（选型） · <code>η_RTL = A_arch/A_DC</code>（MFU） · <code>η_total = A_phys/A_DC</code>
        </div>
      </div>
      <div class="term-guide-grid">
        ${TERM_GUIDE_ITEMS.map(
          (t) => `
          <div class="term-pill" style="--term-color:${t.color}" data-tt="${escHtml(`<div class='tt-title'>${t.tier} · ${t.key}（${t.title}）</div><div>${t.detail}</div>`)}">
            <div class="term-pill-head">
              <span><span class="term-tier-tag">${t.tier}</span> <strong>${escHtml(t.key)}</strong> · ${escHtml(t.title)}</span>
              <span class="help-dot">?</span>
            </div>
            <div class="term-pill-desc">${escHtml(t.short)}</div>
          </div>
        `
        ).join("")}
      </div>
    `;
    bindTooltipTargets(el);
  }

  function renderOverview() {
    renderOverviewKpis();
    renderOverviewTermGuide();
    renderEfficiencyChart();
    renderAreaLadderChart();
    renderScorecardTable();
    bindTooltipTargets($("#overview-scorecard-table thead"));
  }

  function renderOverviewKpis() {
    const mods = getOrderedModules();
    const coreMods = mods.filter((m) => !m.is_reference);

    const totalCoreDc = coreMods.reduce((s, m) => s + m.area.a_dc_um2 * (m.instance_count || 1), 0);
    const totalCoreFp = coreMods.reduce((s, m) => s + m.area.a_fp_bound_um2 * (m.instance_count || 1), 0);
    const avgRtl = coreMods.reduce((s, m) => s + m.area.eta_rtl, 0) / coreMods.length;
    const avgPhys = coreMods.reduce((s, m) => s + m.area.eta_total, 0) / coreMods.length;

    const statusCounts = { PASS: 0, OPTIMIZE_HIGH: 0, ARCH_MISMATCH: 0, CHEAT_ALERT: 0 };
    let timingFlags = 0;
    mods.forEach((m) => {
      statusCounts[m.guardrail.status] = (statusCounts[m.guardrail.status] || 0) + 1;
      timingFlags += (m.timing.bottleneck_flags || []).length;
    });

    const muLogicEff = state.report.modules.MU?.area?.breakdown?.eta_logic_total;

    const tsEval = state.report.modules.TS;
    const tsRtlPct = tsEval ? fmtPct(tsEval.area.eta_rtl) : "49.0%";
    const muRtlPct = state.report.modules.MU ? fmtPct(state.report.modules.MU.area.eta_rtl) : "94.9%";
    const dteTotPct = state.report.modules.DTE ? fmtPct(state.report.modules.DTE.area.eta_total) : "31.7%";

    $("#overview-kpis").innerHTML = `
      <div class="kpi-card" style="--kpi-accent: var(--accent)">
        <div class="kpi-label">全核 DC 总面积 &amp; Floorplan 下界</div>
        <div class="kpi-value mono">${fmtArea(totalCoreDc)}</div>
        <div class="kpi-sub mono">FP Bound: ${fmtArea(totalCoreFp)} · 含 3×RVCore (不含 Cmem ref)</div>
      </div>
      <div class="kpi-card" style="--kpi-accent: var(--pass-fg)">
        <div class="kpi-label">核心平均 RTL 效率 (η_RTL / MFU)</div>
        <div class="kpi-value mono">${fmtPct(avgRtl)}</div>
        <div class="kpi-sub mono">5 个核心模块均值 · TS ${tsRtlPct} 最低 / MU ${muRtlPct}</div>
      </div>
      <div class="kpi-card" style="--kpi-accent: var(--violet)">
        <div class="kpi-label">核心平均物理效率 (η_total)</div>
        <div class="kpi-value mono">${fmtPct(avgPhys)}</div>
        <div class="kpi-sub mono">MU 非 SRAM 逻辑仅 ${fmtPct(muLogicEff)} · DTE ${dteTotPct}</div>
      </div>
      <div class="kpi-card" style="--kpi-accent: var(--opt-fg)">
        <div class="kpi-label">活跃护栏与时序告警 (Guardrail &amp; Timing)</div>
        <div class="kpi-value mono">${statusCounts.OPTIMIZE_HIGH + statusCounts.ARCH_MISMATCH + statusCounts.CHEAT_ALERT} 项护栏 / ${timingFlags} 时序</div>
        <div class="kpi-sub mono">PASS ${statusCounts.PASS} · OPT ${statusCounts.OPTIMIZE_HIGH} · ARCH ${statusCounts.ARCH_MISMATCH} · CHEAT ${statusCounts.CHEAT_ALERT}</div>
      </div>
    `;
  }

  function renderEfficiencyChart() {
    const mods = getOrderedModules();
    const rows = [];
    for (const m of mods) {
      rows.push({
        moduleId: m.module_id,
        label: m.is_reference ? `${m.module_id} (ref)` : m.module_id,
        sub: `${fmtArea(m.area.a_phys_um2)} / ${fmtArea(m.area.a_arch_um2)} / ${fmtArea(m.area.a_dc_um2)}`,
        eta_total: m.area.eta_total * 100,
        eta_rtl: m.area.eta_rtl * 100,
        eta_arch: m.area.eta_arch * 100,
        status: m.guardrail.status,
      });
      if (m.archetype === "matrix_dsa" && m.area.breakdown?.eta_logic_total != null) {
        const bd = m.area.breakdown;
        rows.push({
          moduleId: m.module_id,
          label: "MU (Logic)",
          sub: `${fmtArea(bd.a_logic_phys_um2)} / ${fmtArea(bd.a_logic_arch_um2)} / ${fmtArea(bd.a_logic_dc_um2)}`,
          eta_total: bd.eta_logic_total * 100,
          eta_rtl: bd.eta_logic_rtl * 100,
          eta_arch: bd.eta_logic_arch * 100,
          status: "OPTIMIZE_HIGH",
        });
      }
    }

    const W = 720;
    const leftM = 152;
    const rightM = 128;
    const plotW = W - leftM - rightM;
    const topM = 20;
    const rowH = 48;
    const chartH = rows.length * rowH;
    const H = topM + chartH + 34;
    const xMax = 120;
    const xPos = (pct) => leftM + (Math.max(0, Math.min(pct, xMax)) / xMax) * plotW;

    const statusColors = {
      PASS: "#10b981",
      OPTIMIZE_HIGH: "#f59e0b",
      ARCH_MISMATCH: "#06b6d4",
      CHEAT_ALERT: "#f43f5e",
    };

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    // Danger zone > 100%
    svg += `<rect x="${xPos(100)}" y="${topM}" width="${xPos(xMax) - xPos(100)}" height="${chartH}" fill="var(--danger-zone)"/>`;

    // Gridlines
    for (let t = 0; t <= xMax; t += 20) {
      const gx = xPos(t);
      const isWall = t === 100;
      svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + chartH}" stroke="${isWall ? "#f43f5e" : "var(--grid-line)"}" stroke-width="${isWall ? 2 : 1}" ${isWall ? 'stroke-dasharray="5,4"' : ""}/>`;
      svg += `<text x="${gx}" y="${topM + chartH + 18}" text-anchor="middle" font-size="11" font-family="ui-monospace,monospace" font-weight="${isWall ? 700 : 400}" fill="${isWall ? "#f43f5e" : "var(--text-muted)"}">${t}%</text>`;
    }

    rows.forEach((r, i) => {
      const ry = topM + i * rowH;
      const midY = ry + rowH / 2;
      const x0 = xPos(0);
      const xTot = xPos(r.eta_total);
      const xRtl = xPos(r.eta_rtl);
      const xArch = xPos(r.eta_arch);
      const stColor = statusColors[r.status] || "#38bdf8";

      const tt = escHtml(
        `<div class="tt-title">${r.label} · ${r.status}</div>` +
        `<div class="tt-row"><span>A_phys / A_arch / A_DC:</span><span class="mono">${r.sub}</span></div>` +
        `<div class="tt-row"><span>η_total (物理总效率):</span><span class="mono">${r.eta_total.toFixed(1)}%</span></div>` +
        `<div class="tt-row"><span>η_RTL (微架构 MFU):</span><span class="mono">${r.eta_rtl.toFixed(1)}%</span></div>` +
        `<div class="tt-row"><span>η_arch (架构效率):</span><span class="mono">${r.eta_arch.toFixed(1)}%</span></div>` +
        `<div style="margin-top:4px;color:#94a3b8">点击进入模块深剖 →</div>`
      );

      svg += `<g class="clickable-row" data-jump-module="${escHtml(r.moduleId)}" data-tt="${tt}">`;
      svg += `<rect x="4" y="${ry + 2}" width="${W - 8}" height="${rowH - 4}" rx="7" fill="${i % 2 ? "var(--bg-subtle)" : "transparent"}"/>`;

      // Labels
      svg += `<text x="${leftM - 12}" y="${midY - 3}" text-anchor="end" font-size="12.5" font-weight="700" fill="var(--text)">${escHtml(r.label)}</text>`;
      svg += `<text x="${leftM - 12}" y="${midY + 12}" text-anchor="end" font-size="9.5" font-family="ui-monospace,monospace" fill="var(--text-muted)">${escHtml(r.sub)}</text>`;

      // eta_total bar
      svg += `<rect x="${x0}" y="${midY - 11}" width="${Math.max(3, xTot - x0)}" height="12" rx="3" fill="#3b82f6" opacity="0.88"/>`;
      svg += `<text x="${xTot + 5}" y="${midY - 1}" font-size="10" font-family="ui-monospace,monospace" font-weight="600" fill="#60a5fa">${r.eta_total.toFixed(1)}%</text>`;

      // eta_arch diamond on middle-bottom track
      const dSize = 4.6;
      svg += `<polygon points="${xArch},${midY + 9 - dSize} ${xArch + dSize},${midY + 9} ${xArch},${midY + 9 + dSize} ${xArch - dSize},${midY + 9}" fill="#a78bfa" opacity="0.92"/>`;

      // eta_rtl lollipop
      const rtlColor = r.eta_rtl > 100 ? "#f43f5e" : "var(--text)";
      svg += `<line x1="${x0}" y1="${midY + 9}" x2="${xRtl}" y2="${midY + 9}" stroke="${rtlColor}" stroke-width="2" opacity="0.85"/>`;
      svg += `<circle cx="${xRtl}" cy="${midY + 9}" r="4.5" fill="${rtlColor}" stroke="var(--surface)" stroke-width="1.5"/>`;
      svg += `<text x="${xRtl + 8}" y="${midY + 13}" font-size="10" font-family="ui-monospace,monospace" font-weight="700" fill="${rtlColor}">${r.eta_rtl.toFixed(1)}%</text>`;

      // Status pill right
      const bx = W - rightM + 16;
      svg += `<rect x="${bx}" y="${midY - 10}" width="104" height="20" rx="10" fill="${stColor}" fill-opacity="0.16" stroke="${stColor}" stroke-opacity="0.5"/>`;
      svg += `<text x="${bx + 52}" y="${midY + 3.5}" text-anchor="middle" font-size="9.5" font-family="ui-monospace,monospace" font-weight="700" fill="${stColor}">${escHtml(r.status)}</text>`;
      svg += `</g>`;
    });

    svg += `</svg>`;
    const container = $("#overview-eff-chart");
    container.innerHTML = svg;
    bindTooltipTargets(container);
    $$("[data-jump-module]", container).forEach((g) => {
      g.addEventListener("click", () => jumpToModule(g.getAttribute("data-jump-module")));
    });
  }

  function renderAreaLadderChart() {
    const mods = getOrderedModules();
    const isLog = state.ladderMode === "log";

    const W = 560;
    const leftM = 74;
    const rightM = 24;
    const topM = 30;
    const rowH = 54;
    const plotW = W - leftM - rightM;
    const chartH = mods.length * rowH;
    const H = topM + chartH + 34;

    const minLog = 4.0; // 10^4 = 10k um2
    const maxLog = 8.0; // 10^8 = 100 mm2
    const maxNorm = 190; // % of A_DC

    const xVal = (val, dcVal) => {
      if (isLog) {
        const lg = Math.log10(Math.max(val, 1e4));
        return leftM + ((Math.min(maxLog, Math.max(minLog, lg)) - minLog) / (maxLog - minLog)) * plotW;
      }
      const pct = dcVal > 0 ? (val / dcVal) * 100 : 0;
      return leftM + (Math.min(maxNorm, Math.max(0, pct)) / maxNorm) * plotW;
    };

    const tiers = [
      { key: "a_phys_um2", name: "A_phys", color: "#34d399" },
      { key: "a_arch_um2", name: "A_arch", color: "#38bdf8" },
      { key: "a_dc_um2", name: "A_DC", color: "#f59e0b" },
      { key: "a_fp_bound_um2", name: "A_FP_bound", color: "#a78bfa" },
    ];

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;

    // Legend top
    tiers.forEach((t, idx) => {
      const lx = leftM + idx * 112;
      svg += `<circle cx="${lx}" cy="12" r="4.5" fill="${t.color}"/>`;
      svg += `<text x="${lx + 9}" y="16" font-size="11" font-family="ui-monospace,monospace" fill="var(--text-secondary)">${t.name}</text>`;
    });

    // Gridlines
    if (isLog) {
      [
        [4, "10k"],
        [5, "100k"],
        [6, "1M (1mm²)"],
        [7, "10mm²"],
        [8, "100mm²"],
      ].forEach(([exp, lbl]) => {
        const gx = leftM + ((exp - minLog) / (maxLog - minLog)) * plotW;
        svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + chartH}" stroke="var(--grid-line)" stroke-width="1"/>`;
        svg += `<text x="${gx}" y="${topM + chartH + 18}" text-anchor="middle" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-muted)">${lbl}</text>`;
      });
    } else {
      [0, 50, 100, 150, 190].forEach((pct) => {
        const gx = leftM + (pct / maxNorm) * plotW;
        const isDc = pct === 100;
        svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + chartH}" stroke="${isDc ? "#f59e0b" : "var(--grid-line)"}" stroke-width="${isDc ? 1.6 : 1}" ${isDc ? 'stroke-dasharray="4,3"' : ""}/>`;
        svg += `<text x="${gx}" y="${topM + chartH + 18}" text-anchor="middle" font-size="10.5" font-family="ui-monospace,monospace" fill="${isDc ? "#f59e0b" : "var(--text-muted)"}">${pct}%</text>`;
      });
    }

    mods.forEach((m, idx) => {
      const ry = topM + idx * rowH;
      const midY = ry + rowH / 2;
      const a = m.area;
      const xs = tiers.map((t) => xVal(a[t.key], a.a_dc_um2));

      const tt = escHtml(
        `<div class="tt-title">${m.module_id} 4-Tier Area Ladder</div>` +
        `<div class="tt-row"><span>Tier-0 A_phys:</span><span class="mono">${fmtArea(a.a_phys_um2)}</span></div>` +
        `<div class="tt-row"><span>Tier-1 A_arch:</span><span class="mono">${fmtArea(a.a_arch_um2)}</span></div>` +
        `<div class="tt-row"><span>Tier-2 A_DC:</span><span class="mono">${fmtArea(a.a_dc_um2)}</span></div>` +
        `<div class="tt-row"><span>Tier-3 A_FP_bound:</span><span class="mono">${fmtArea(a.a_fp_bound_um2)}</span></div>` +
        `<div class="tt-row"><span>FP / DC Ratio:</span><span class="mono">${(a.a_fp_bound_um2 / a.a_dc_um2).toFixed(2)}×</span></div>`
      );

      svg += `<g class="clickable-row" data-jump-module="${escHtml(m.module_id)}" data-tt="${tt}">`;
      svg += `<rect x="4" y="${ry + 3}" width="${W - 8}" height="${rowH - 6}" rx="6" fill="${idx % 2 ? "var(--bg-subtle)" : "transparent"}"/>`;
      svg += `<text x="${leftM - 10}" y="${midY + 4}" text-anchor="end" font-size="12" font-weight="700" fill="var(--text)">${escHtml(m.module_id)}</text>`;

      // Connecting range bars
      svg += `<line x1="${xs[0]}" y1="${midY}" x2="${xs[3]}" y2="${midY}" stroke="var(--border-strong)" stroke-width="3" stroke-linecap="round"/>`;
      svg += `<line x1="${xs[0]}" y1="${midY}" x2="${xs[1]}" y2="${midY}" stroke="#34d399" stroke-width="4" stroke-linecap="round" opacity="0.65"/>`;
      svg += `<line x1="${xs[1]}" y1="${midY}" x2="${xs[2]}" y2="${midY}" stroke="#38bdf8" stroke-width="4" stroke-linecap="round" opacity="0.7"/>`;
      svg += `<line x1="${xs[2]}" y1="${midY}" x2="${xs[3]}" y2="${midY}" stroke="#a78bfa" stroke-width="4" stroke-linecap="round" opacity="0.65"/>`;

      // Tier dots
      tiers.forEach((t, ti) => {
        svg += `<circle cx="${xs[ti]}" cy="${midY}" r="5.2" fill="${t.color}" stroke="var(--surface)" stroke-width="1.5"/>`;
      });

      // Right-end annotation
      const endLabel = isLog ? fmtArea(a.a_fp_bound_um2) : `${((a.a_fp_bound_um2 / a.a_dc_um2) * 100).toFixed(0)}%`;
      svg += `<text x="${Math.min(W - 8, xs[3] + 9)}" y="${midY + 4}" font-size="9.5" font-family="ui-monospace,monospace" fill="var(--text-muted)">${endLabel}</text>`;
      svg += `</g>`;
    });

    svg += `</svg>`;
    const container = $("#overview-area-ladder");
    container.innerHTML = svg;
    bindTooltipTargets(container);
    $$("[data-jump-module]", container).forEach((g) => {
      g.addEventListener("click", () => jumpToModule(g.getAttribute("data-jump-module")));
    });
  }

  function renderScorecardTable() {
    const mods = getOrderedModules();
    const rowsHtml = [];
    for (const m of mods) {
      const t = m.timing;
      const r2rTxt = t.r2r_wns_ps == null ? "—" : `${t.r2r_wns_ps.toFixed(0)}ps`;
      const ioTxt = t.io_wns_ps == null ? "—" : `${t.io_wns_ps.toFixed(0)}ps`;
      const lvlStr = t.logic_levels == null ? "—" : `${t.logic_levels}L`;
      const timingHtml = t.r2r_wns_ps != null || t.io_wns_ps != null
        ? `<span class="vt-pill">${escHtml(t.vt_tier || "SVT")}</span> <span class="mono">R2R ${r2rTxt}</span><div style="font-size:11px;color:var(--text-muted)">IO ${ioTxt} · ${lvlStr}</div>`
        : `<span class="vt-pill">${escHtml(t.vt_tier || "SVT")}</span> <span class="mono">— / ${lvlStr}</span>`;
      const bloatStr = t.depth_bloat_ratio != null ? `${t.depth_bloat_ratio.toFixed(2)}×` : "—";
      const lvlCompare = t.l_min_info != null
        ? (t.logic_levels != null ? `${t.logic_levels}L / ${t.l_min_info}L (${bloatStr})` : `— / ${t.l_min_info}L`)
        : "—";
      const physTt = escHtml(
        `<div class="tt-title">第一性原理 R2R 时序下界 (${escHtml(t.vt_tier || "SVT")})</div>` +
        `<div>T_min,phys: <b>${t.t_min_phys_ss_ps != null ? t.t_min_phys_ss_ps.toFixed(1) : "—"} ps</b> (SS) / ${t.t_min_phys_tt_ps != null ? t.t_min_phys_tt_ps.toFixed(1) : "—"} ps (TT)</div>` +
        `<div>f_max,phys: ${t.f_max_phys_ghz != null ? `${t.f_max_phys_ghz.toFixed(2)} GHz` : "—"} · t_wire: ${t.t_wire_ss_ps != null ? `${t.t_wire_ss_ps.toFixed(1)} ps` : "—"} SS</div>` +
        `<div>L_min,info: ${t.l_min_info ?? "—"} 级 (${escHtml(t.l_min_info_basis || "")})</div>` +
        `<div>η_timing,R2R: ${t.eta_timing_r2r != null ? fmtPct(t.eta_timing_r2r) : "—"}</div>`
      );
      const physCellHtml = t.t_min_phys_ss_ps != null
        ? `<span class="mono"><strong>${t.t_min_phys_ss_ps.toFixed(0)}ps</strong> <span style="color:var(--text-muted)">(${t.t_min_phys_tt_ps.toFixed(0)} TT)</span></span><div style="font-size:11px;color:${t.depth_bloat_ratio >= 2.5 ? "var(--opt-fg)" : "var(--text-muted)"}">${lvlCompare}</div>`
        : "—";
      const refTag = m.is_reference ? ` <span class="badge badge-INFO">ref</span>` : "";
      const statusTt = escHtml(`<div class="tt-title">${m.guardrail.status} · ${statusLabelZh(m.guardrail.status)}</div><div>${m.guardrail.reasons?.[0] || ""}</div>`);
      rowsHtml.push(`
        <tr class="row-click" data-jump-module="${escHtml(m.module_id)}">
          <td><strong>${escHtml(m.module_id)}</strong>${refTag}</td>
          <td><code>${escHtml(m.archetype)}</code></td>
          <td class="num">${m.instance_count}×</td>
          <td class="num">${fmtArea(m.area.a_phys_um2)}</td>
          <td class="num">${fmtArea(m.area.a_arch_um2)}</td>
          <td class="num"><strong>${fmtArea(m.area.a_dc_um2)}</strong></td>
          <td class="num">${fmtArea(m.area.a_fp_bound_um2)}</td>
          <td class="num">${fmtPct(m.area.eta_arch)}</td>
          <td class="num"><strong>${fmtPct(m.area.eta_rtl)}</strong></td>
          <td class="num">${fmtPct(m.area.eta_total)}</td>
          <td class="num">${timingHtml}</td>
          <td class="num" data-tt="${physTt}">${physCellHtml}</td>
          <td data-tt="${statusTt}">${statusBadge(m.guardrail.status)}</td>
          <td class="num"><button type="button" class="btn btn-ghost btn-xs" data-calc-jump="${escHtml(m.module_id)}">算式</button></td>
        </tr>
      `);
      if (m.archetype === "matrix_dsa" && m.area.breakdown?.eta_logic_total != null) {
        const bd = m.area.breakdown;
        rowsHtml.push(`
          <tr class="row-click sub-row" data-jump-module="${escHtml(m.module_id)}">
            <td style="padding-left:24px">↳ <strong>MU (Logic-only)</strong></td>
            <td><code>non-SRAM</code></td>
            <td class="num">1×</td>
            <td class="num">${fmtArea(bd.a_logic_phys_um2)}</td>
            <td class="num">${fmtArea(bd.a_logic_arch_um2)}</td>
            <td class="num"><strong>${fmtArea(bd.a_logic_dc_um2)}</strong></td>
            <td class="num">—</td>
            <td class="num">${fmtPct(bd.eta_logic_arch)}</td>
            <td class="num"><strong>${fmtPct(bd.eta_logic_rtl)}</strong></td>
            <td class="num"><strong>${fmtPct(bd.eta_logic_total)}</strong></td>
            <td class="num">—</td>
            <td class="num">—</td>
            <td>${statusBadge("OPTIMIZE_HIGH")}</td>
            <td class="num"><button type="button" class="btn btn-ghost btn-xs" data-calc-jump="${escHtml(m.module_id)}">算式</button></td>
          </tr>
        `);
      }
    }
    const tbody = $("#overview-scorecard-body");
    tbody.innerHTML = rowsHtml.join("");
    bindTooltipTargets(tbody);
    $$("[data-calc-jump]", tbody).forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        jumpToModule(btn.getAttribute("data-calc-jump"), { openCalcs: true });
      });
    });
    $$("tr[data-jump-module]", tbody).forEach((tr) => {
      tr.addEventListener("click", () => jumpToModule(tr.getAttribute("data-jump-module")));
    });
  }

  // -------------------------------------------------------------------------
  // TAB 2: MODULE DEEP-DIVE (模块深剖)
  // -------------------------------------------------------------------------
  const MODULE_RECS = {
    TS: [
      "鲁一实测 85p DC 118.1k µm²（394.5k cells，49 级）：纯 R2R 内部路径 WNS 仅 -100ps，边界/全局路径拉低至 -310ps；计入 16 流×4 口同拍竞争后 A_arch=57.8k（η_RTL=49.0%）。",
      "参考 12-05 合法优化案例（stream_map 组合逻辑 -60%，状态 FF 仅 -16% 保留 ≥12k bit），可在不触发防作弊告警前提下释放 ~40% 面积（η_RTL 升至 81.6%）并将级数压至 ≤24L。",
      "优化 trigger path 组合深度以缩短进入 DTE InCh 的 5T 触发延迟。",
    ],
    DTE: [
      "当前 η_RTL = 93.2% 已贴近 FF-32 微架构下界，单纯砍 FF 深度会跌破 Little's Law 地板（InCh ≥ 24、OutCh ≥ 33）触发 CHEAT_ALERT。",
      "唯一合法大幅降面积路径：将 8 通道 64KB FF Payload Buffer 替换为 SRAM Macro（预计释放 ~482k µm² / -62%，η_total 31.7% → >83%）。",
      "同步将 OutCh pbuf 从 32 补齐至 33，消除 Mmem 30T 读延迟下的 3% 带宽缺口（248.24 → 256 B/T）。",
    ],
    RVCore: [
      "面积已达标（η_RTL = 89.0%，SRAM 占比 46%），核心瓶颈在于 IO 边界时序与单线程 DSAW 派发吞吐。",
      "在 IO=0.50ns / SU=0.10ns 约束下，T_eff 骤降至 400ps 导致 WNS -692.4ps 悬崖；建议在边界打拍（IO Register Slicing）收紧路径。",
      "开启 WB Bypass（cycles/write 3.2T → 1.0T）可将 7KB 包派发能力从 103.9 B/T 拉升至 286.7 B/T，彻底喂饱 DTE 256 B/T 端口。",
    ],
    VU: [
      "6T SS_cold 下 1.010 mm² 时序未收敛（WNS -392ps）；切至 9T TT Tight 可收敛（-67.8ps）但引入 +35% 面积代价（1.360 mm²）。",
      "建议对关键 30 级计算通路定向插流水级，保住 6T 面积基线同时满足 1 GHz 收敛。",
      "AI_ridge 仅 0.25–0.50 Ops/Byte，VecADD/TopK 等低 AI 算子受限于 128 GB/s Cmem，应优先做算子融合（RMSNorm+Residual、SwiGLU 融合）。",
    ],
    MU: [
      "占全核 ~98% 面积，36 MiB SRAM LEF（37.205 mm²）已达 12nm 物理下界 85.2%，Floorplan 70.56 mm² 受限于 52.7% Macro 填充上限。",
      "Batch=1 LLM Decode GEMV 在 W16A16 / W8A8 / W4A8 三档精度下完美对齐 8 TB/s Mmem 脊点（100% 理论利用率）。",
      "最高 ROI 优化靶点是非 SRAM 逻辑（7.67 mm²，η_logic_total 仅 37.9%）：其中 DW_fifo 占 HAPPA 逻辑约 42%，建议压缩缓冲冗余与重复控制逻辑。",
    ],
    Cmem: [
      "9R9W 多口约束修正：若忽略端口数按单口 1RW 算，32 KiB Scale FF (1.054 mm²) 看似是 SRAM (57.7k µm²) 的 18.3×；但实际需 9R9W 并发，9 份 2PRF 多 Bank 乐观下界已达 519.0k µm²。",
      "计入 9R9W 端口可行性后，FF 与多口 SRAM 的真实面积差距收窄至 2.03×（整体 A_phys 由 1.52 mm² 修正为 1.98 mm²，不再误报为 18.3× ARCH_MISMATCH）。",
      "工程行动：先通过端口归并或分 Bank 降并发度，再评估将 cm_scale_sram_ff 替换为紧凑 SRAM Macro。",
    ],
  };

  const CALC_GROUP_META = {
    area: { short: "面积", title: "1. 面积四层下界与分档 PR 计算", icon: "⬛" },
    timing: { short: "时序", title: "2. 时序包络（R2R vs IO · VT 工艺）", icon: "⏱" },
    throughput: { short: "吞吐", title: "3. 吞吐与带宽屋顶", icon: "⚡" },
    guardrail: { short: "护栏", title: "4. 四档防作弊护栏判据", icon: "🛡" },
  };

  function renderCalculationsHtml(calcs = [], opts = {}) {
    if (!calcs || !calcs.length) {
      return `<p class="card-desc" style="margin-top:12px">暂无推导明细。</p>`;
    }
    const order = ["area", "timing", "throughput", "guardrail"];
    const withTabs = Boolean(opts.withTabs);
    const activeFilter = opts.activeFilter || "all";
    const highlightGroup = opts.highlightGroup || null;

    const tabsHtml = withTabs
      ? `
        <div class="calc-filter-tabs" role="tablist" aria-label="推导分组筛选">
          <button type="button" class="calc-filter-btn ${activeFilter === "all" ? "active" : ""}" data-calc-filter="all">
            全部 <span class="calc-filter-cnt">(${calcs.length})</span>
          </button>
          ${order
            .map((grp) => {
              const cnt = calcs.filter((c) => c.group === grp).length;
              if (!cnt) return "";
              const meta = CALC_GROUP_META[grp] || { short: grp, icon: "•" };
              return `
                <button type="button" class="calc-filter-btn ${activeFilter === grp ? "active" : ""}" data-calc-filter="${grp}">
                  ${meta.icon} ${escHtml(meta.short)} <span class="calc-filter-cnt">(${cnt})</span>
                </button>
              `;
            })
            .join("")}
        </div>
      `
      : "";

    const blocksHtml = order
      .filter((grp) => activeFilter === "all" || activeFilter === grp)
      .map((grp) => {
        const items = calcs.filter((c) => c.group === grp);
        if (!items.length) return "";
        const meta = CALC_GROUP_META[grp] || { title: grp, icon: "•" };
        const hi = highlightGroup === grp ? "is-highlighted" : "";
        return `
          <div class="calc-group-block ${hi}" data-calc-block="${grp}">
            <div class="calc-group-head">${meta.icon} ${escHtml(meta.title)}</div>
            <div class="calc-steps-grid">
              ${items
                .map(
                  (st) => `
                <div class="calc-step">
                  <div class="calc-step-title">${escHtml(st.title)}</div>
                  <div class="calc-row">
                    <span class="calc-pill calc-pill-formula">公式</span>
                    <span class="calc-step-formula mono">${escHtml(st.formula)}</span>
                  </div>
                  <div class="calc-row">
                    <span class="calc-pill calc-pill-input">代入</span>
                    <span class="calc-step-io mono">${escHtml(st.inputs)}</span>
                  </div>
                  <div class="calc-row">
                    <span class="calc-pill calc-pill-result">= 结果</span>
                    <span class="calc-step-res mono">${escHtml(st.result)}</span>
                  </div>
                  <div class="calc-step-explain"><span class="calc-explain-label">为什么这样算：</span>${escHtml(st.explain)}</div>
                </div>
              `
                )
                .join("")}
            </div>
          </div>
        `;
      })
      .join("");

    return `${tabsHtml}${blocksHtml}`;
  }

  function renderDeepDiveTermGuide() {
    const el = $("#deepdive-term-guide");
    if (!el) return;
    el.innerHTML = TERM_GUIDE_ITEMS.map(
      (t) => `
      <div class="term-chip" style="--term-color:${t.color}" data-tt="${escHtml(`<div class='tt-title'>${t.tier} · ${t.key}（${t.title}）</div><div>${t.detail}</div>`)}">
        <span><strong style="color:${t.color}">${escHtml(t.key)}</strong> ${escHtml(t.short)}</span>
        <span class="help-dot">?</span>
      </div>
    `
    ).join("");
    bindTooltipTargets(el);
  }

  function renderDeepDiveCalcDrawer(m, highlightGroup = null) {
    const body = $("#deepdive-calc-body");
    if (!body || !m) return;
    body.innerHTML = renderCalculationsHtml(m.calculations || [], {
      withTabs: true,
      activeFilter: state.calcFilterGroup,
      highlightGroup,
    });
    $$("[data-calc-filter]", body).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.calcFilterGroup = btn.dataset.calcFilter;
        renderDeepDiveCalcDrawer(m, state.calcFilterGroup === "all" ? null : state.calcFilterGroup);
      });
    });
  }

  function openDeepDiveCalcGroup(groupName) {
    const drawer = $("#deepdive-calc-drawer");
    if (!drawer) return;
    const m = state.liveModuleEval[state.selectedModule] || state.report.modules[state.selectedModule];
    state.calcFilterGroup = groupName || "all";
    drawer.open = true;
    renderDeepDiveCalcDrawer(m, groupName);
    const target = $(`[data-calc-block="${groupName}"]`, drawer) || drawer;
    target.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function applyDeepDiveOverride(moduleId, patch) {
    const cur = state.timingPrefs[moduleId] || {};
    state.timingPrefs[moduleId] = { ...cur, ...patch };
    const pref = state.timingPrefs[moduleId];
    const specOverrides = pref.same_cycle_contention !== undefined ? { same_cycle_contention: pref.same_cycle_contention } : null;
    const actualsOverrides = {};
    if (pref.vt_tier) actualsOverrides.vt_tier = pref.vt_tier;
    if (pref.use_signoff_margin !== undefined) actualsOverrides.use_signoff_margin = pref.use_signoff_margin;
    try {
      const res = await apiEvaluateCandidate({
        module: moduleId,
        actuals_overrides: Object.keys(actualsOverrides).length ? actualsOverrides : null,
        spec_overrides: specOverrides,
      });
      state.liveModuleEval[moduleId] = res.candidate;
    } catch (_err) {
      // Fallback to local JS eval if network fails
      const cfg = deepClone(state.config.modules[moduleId]);
      Object.assign(cfg.actuals, actualsOverrides);
      if (specOverrides) Object.assign(cfg.spec, specOverrides);
      state.liveModuleEval[moduleId] = jsEvaluateModule(moduleId, cfg, state.config.tech_lib);
    }
    renderDeepDive();
  }

  function renderDeepDive(opts = {}) {
    renderDeepDivePills();
    renderDeepDiveTermGuide();
    const cfgMod = state.config.modules[state.selectedModule];
    const m = state.liveModuleEval[state.selectedModule] || state.report.modules[state.selectedModule];
    if (!m || !cfgMod) return;

    // Hero
    $("#deepdive-hero").innerHTML = `
      <div>
        <h2 style="margin:0;font-size:18px">${escHtml(m.name)}</h2>
        <p class="card-desc" style="margin-top:4px">${escHtml(cfgMod.role || m.notes)}</p>
        <div class="hero-meta">
          <span class="meta-tag mono">inst: ${escHtml(m.instance_name)}</span>
          <span class="meta-tag mono">archetype: ${escHtml(m.archetype)}</span>
          <span class="meta-tag mono">count: ${m.instance_count}×</span>
          <span class="meta-tag mono">VT: ${escHtml(m.timing.vt_tier)} (${m.timing.effective_gate_delay_ps}ps/L)</span>
          ${m.power_mw != null ? `<span class="meta-tag mono">power anchor: ${m.power_mw.toFixed(2)} mW</span>` : ""}
          ${m.is_reference ? `<span class="meta-tag">Validation Reference</span>` : ""}
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        ${statusBadge(m.guardrail.status)}
        <button type="button" class="btn btn-ghost btn-sm" id="btn-jump-sandbox">送入体检台测试 →</button>
      </div>
    `;
    $("#btn-jump-sandbox").addEventListener("click", () => {
      state.sandboxModule = m.module_id;
      switchTab("guardrail");
      populateSandboxForm(m.module_id);
      runSandboxCheck();
    });

    // Area Card
    const a = m.area;
    const bd = a.breakdown || {};
    const bdEntries = Object.entries(bd)
      .filter(([k, v]) => !TIERED_FP_KEYS.has(k) && (v == null || typeof v !== "object"))
      .slice(0, 6)
      .map(([k, v]) => {
        const zhLabel = labelBreakdownKey(k);
        const valStr = formatBreakdownValue(k, v);
        return `<div class="kv-item" title="${escHtml(k)}"><div class="kv-label">${escHtml(zhLabel)}</div><div class="kv-val mono" style="font-size:13.5px">${escHtml(valStr)}</div></div>`;
      })
      .join("");

    let subblockTableHtml = "";
    if (Array.isArray(bd.logic_subblocks) && bd.logic_subblocks.length > 0) {
      const rows = bd.logic_subblocks
        .map(
          (sb) => `
            <tr title="${escHtml(sb.formula_basis || "")}">
              <td style="font-size:11.5px;line-height:1.35">
                <strong>${escHtml(sb.name)}</strong>
                ${sb.dc_detail ? `<div style="color:var(--text-muted);font-size:10.5px">${escHtml(sb.dc_detail)}</div>` : ""}
              </td>
              <td class="num mono" style="font-size:11.5px">${fmtArea(sb.phys_um2)}<div style="color:var(--text-muted);font-size:10px">${sb.phys_ff_bits}b/${sb.phys_comb_cells}c</div></td>
              <td class="num mono" style="font-size:11.5px">${fmtArea(sb.arch_um2)}<div style="color:var(--text-muted);font-size:10px">${sb.arch_ff_bits}b/${sb.arch_comb_cells}c</div></td>
              <td class="num mono" style="font-size:11.5px;color:var(--opt-fg)">${fmtArea(sb.dc_actual_um2)}</td>
              <td class="num mono" style="font-size:11.5px;color:var(--accent)">${fmtPct(sb.eta_rtl)}</td>
            </tr>
          `
        )
        .join("");
      subblockTableHtml = `
        <div class="bd-section-label">门级 6 子块推导 vs 12-18 DC 实测（悬停行看门级公式）</div>
        <div style="overflow-x:auto">
          <table class="data-table" style="font-size:12px">
            <thead>
              <tr>
                <th>子块 (RTL Instance)</th>
                <th class="num">Phys (FF/Comb)</th>
                <th class="num">Arch (FF/Comb)</th>
                <th class="num">12-18 DC</th>
                <th class="num">η_RTL</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      `;
    }

    let tieredFpHtml = "";
    if (bd.a_fp_tiered_um2 != null) {
      const sramPart = Number(bd.fp_sram_part_um2 ?? 0);
      const logicPart = Number(bd.fp_logic_part_um2 ?? 0);
      const totalTiered = Math.max(Number(bd.a_fp_tiered_um2), 1);
      const sramPct = Math.min(100, (sramPart / totalTiered) * 100);
      const logicPct = Math.max(0, 100 - sramPct);
      const sramUtil = Number(bd.fp_sram_util ?? 0.70);
      const logicUtil = Number(bd.fp_logic_util ?? 0.55);
      const geomLabel = bd.sram_geometry === "strip" ? "浅窄宏 /0.60" : "常规 SRAM /0.70";
      const muCompareHtml =
        m.module_id === "MU" && a.a_fp_actual_um2
          ? `<div class="tiered-fp-compare">✓ 后端实测对照：分档 PR <strong>${fmtArea(bd.a_fp_tiered_um2)}</strong> vs Jeffrey 实测 Floorplan <strong>${fmtArea(a.a_fp_actual_um2)}</strong>（吻合度 ${((bd.a_fp_tiered_um2 / a.a_fp_actual_um2) * 100).toFixed(1)}%）</div>`
          : "";
      tieredFpHtml = `
        <div class="tiered-fp-box" title="a_fp_tiered_um2 = A_sram / ${sramUtil.toFixed(2)} + A_logic / ${logicUtil.toFixed(2)}">
          <div class="tiered-fp-head">
            <span class="tiered-fp-title">📐 分层 PR 版图预估 <span class="vt-pill">${geomLabel} · 逻辑 /${logicUtil.toFixed(2)}</span></span>
            <span class="tiered-fp-val mono">${fmtArea(bd.a_fp_tiered_um2)}</span>
          </div>
          <div class="tiered-fp-bar">
            ${sramPart > 0 ? `<div class="tiered-fp-seg-sram" style="width:${sramPct.toFixed(1)}%"></div>` : ""}
            ${logicPart > 0 ? `<div class="tiered-fp-seg-logic" style="width:${logicPct.toFixed(1)}%"></div>` : ""}
          </div>
          <div class="tiered-fp-meta mono">
            <span><span style="color:#38bdf8">●</span> SRAM 分项 (${sramUtil.toFixed(2)}): <strong>${fmtArea(sramPart)}</strong></span>
            <span><span style="color:#f59e0b">●</span> 逻辑/FF 分项 (${logicUtil.toFixed(2)}): <strong>${fmtArea(logicPart)}</strong></span>
            <span style="color:var(--text-muted)">旧经验下界: ${fmtArea(a.a_fp_bound_um2)}</span>
          </div>
          ${muCompareHtml}
        </div>
      `;
    }

    $("#deepdive-area-card").innerHTML = `
      <div class="card-header">
        <div>
          <h3>面积 4-Tier 分解 (Area Breakdown)</h3>
          <p class="card-desc">A_phys(物理极限) → A_arch(防作弊底线) → A_DC(实测) → A_FP(版图预估)</p>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="mono" style="font-size:12px;color:var(--accent)">η_total ${fmtPct(a.eta_total)}</span>
          <button type="button" class="btn btn-ghost btn-xs" data-open-calc="area">怎么算的？</button>
        </div>
      </div>
      <div class="kv-grid">
        <div class="kv-item" data-tt="理想最优存储介质与最小算子/状态位下的物理下界"><div class="kv-label">Tier-0 物理极限 (A_phys) <span class="help-dot">?</span></div><div class="kv-val mono">${fmtArea(a.a_phys_um2)}</div></div>
        <div class="kv-item" data-tt="锁定当前 SRAM/FF 选型与延迟隐藏深度后的合法下界（防作弊红线）"><div class="kv-label">Tier-1 微架构底线 (A_arch) <span class="help-dot">?</span></div><div class="kv-val mono">${fmtArea(a.a_arch_um2)}</div></div>
        <div class="kv-item" data-tt="85p / 基线 Design Compiler 综合实测面积"><div class="kv-label">Tier-2 DC 综合实测 (A_DC) <span class="help-dot">?</span></div><div class="kv-val mono" style="color:var(--opt-fg)">${fmtArea(a.a_dc_um2)}</div></div>
        <div class="kv-item" data-tt="旧经验版图下界 max(SRAM LEF / ρ_max, 1.52 × A_DC)"><div class="kv-label">Tier-3 经验版图下界 (A_FP) <span class="help-dot">?</span></div><div class="kv-val mono" style="color:var(--violet)">${fmtArea(a.a_fp_bound_um2)}</div></div>
        <div class="kv-item" data-tt="η_arch = A_phys / A_arch"><div class="kv-label">架构效率 η_arch <span class="help-dot">?</span></div><div class="kv-val mono">${fmtPct(a.eta_arch)}</div></div>
        <div class="kv-item" data-tt="η_RTL = A_arch / A_DC（芯片版 MFU，>100% 为作弊）"><div class="kv-label">RTL 效率 η_RTL (MFU) <span class="help-dot">?</span></div><div class="kv-val mono" style="color:var(--accent)">${fmtPct(a.eta_rtl)}</div></div>
      </div>
      ${tieredFpHtml}
      ${bdEntries ? `<div class="bd-section-label">关键分项明细（悬停可看原始字段名）</div><div class="kv-grid">${bdEntries}</div>` : ""}
      ${subblockTableHtml}
    `;
    bindTooltipTargets($("#deepdive-area-card"));

    // Timing Card (R2R vs IO Split + Live VT Tier & 300ps Signoff Margin Toggle)
    const t = m.timing;
    const ssScale = state.config.tech_lib.corner_tmin_ss_over_tt || 1.71;
    const vtTiers = Object.keys(state.config.tech_lib.vt_tiers || { SVT: 1, LVT: 1, ULVT: 1 });
    const flagHtml = t.bottleneck_flags?.length
      ? t.bottleneck_flags.map((f) => `<span class="flag-chip">${escHtml(f)}</span>`).join("")
      : `<span class="flag-chip ok">No Active Timing Violation Flags</span>`;
    const ioExceedsPhys = t.io_delay_ps > 0 && t.t_min_phys_ss_ps != null && t.t_min_phys_ss_ps > t.io_t_eff_ps;
    let proofBannerHtml = "";
    if (ioExceedsPhys) {
      proofBannerHtml = `<div class="timing-proof-banner is-danger">物理证明：${escHtml(m.module_id)} 物理时序下界 ${t.t_min_phys_ss_ps.toFixed(1)} ps &gt; IO 剩余窗口 ${t.io_t_eff_ps.toFixed(0)} ps → 不切边界寄存器打拍必违例！</div>`;
    } else if (t.depth_bloat_ratio != null && t.depth_bloat_ratio >= 2.5 && t.l_min_info != null) {
      proofBannerHtml = `<div class="timing-proof-banner">级数膨胀诊断：实测 ${t.logic_levels} 级 vs 信息论树形下界 ${t.l_min_info} 级（${t.depth_bloat_ratio.toFixed(2)}× 膨胀）${t.sram_in_crit_path ? " · SRAM 宏读底线主导" : " · 树化/拆平组合逻辑直接收益大"}</div>`;
    }
    const fpBoxHtml = t.t_min_phys_ss_ps != null ? `
      <div class="timing-phys-box">
        <div class="timing-pane-title">
          <span>第一性原理理论时序下界 (T_min,phys &amp; L_min,info)</span>
          <span class="vt-pill">f_max,phys ${t.f_max_phys_ghz != null ? `${t.f_max_phys_ghz.toFixed(2)} GHz` : "—"}</span>
        </div>
        <div class="timing-pane-row">
          <span>理论下界 T_min,phys (SS / TT)</span>
          <strong class="mono">${t.t_min_phys_ss_ps.toFixed(1)} ps SS · ${t.t_min_phys_tt_ps.toFixed(1)} ps TT</strong>
        </div>
        <div class="timing-pane-row">
          <span>信息论最少级数 L_min,info vs 实测 L_DC</span>
          <strong class="mono">${t.l_min_info} L vs ${t.logic_levels == null ? "—" : `${t.logic_levels} L`} ${t.depth_bloat_ratio != null ? `(${t.depth_bloat_ratio.toFixed(2)}× 膨胀)` : ""}</strong>
        </div>
        <div class="timing-pane-row">
          <span>R2R 时序效率 η_timing,R2R (T_min / T_R2R)</span>
          <strong class="mono" style="color:var(--accent)">${t.eta_timing_r2r != null ? `${fmtPct(t.eta_timing_r2r)} (${t.t_r2r_actual_ps.toFixed(0)} ps 实测)` : "—"}</strong>
        </div>
        <div class="timing-pane-row">
          <span>线长跨度 t_wire (√A_arch)${t.sram_in_crit_path ? " · SRAM 宏底线" : ""}</span>
          <span class="mono">${t.t_wire_ss_ps.toFixed(1)} ps SS / ${t.t_wire_tt_ps.toFixed(1)} ps TT${t.sram_in_crit_path ? ` · SRAM ${t.sram_floor_ss_ps.toFixed(0)}ps SS` : ""}</span>
        </div>
        <div style="font-size:11px;color:var(--text-muted);margin-top:4px">级数分解：${escHtml(t.l_min_info_basis || "")}${t.phys_timing_note ? ` · ${escHtml(t.phys_timing_note)}` : ""}</div>
        ${proofBannerHtml}
      </div>
    ` : "";
    $("#deepdive-timing-card").innerHTML = `
      <div class="card-header">
        <div>
          <h3>时序包络：R2R 内部 vs IO 边界 (Timing Envelope)</h3>
          <p class="card-desc">Corner: <code>${escHtml(cfgMod.actuals.corner || "ss_cold")}</code> · TT→SS <code>${ssScale}×</code> · Clk <code>${t.clk_period_ps}ps</code></p>
        </div>
        <button type="button" class="btn btn-ghost btn-xs" data-open-calc="timing">怎么算的？</button>
      </div>
      <div class="timing-ctrl-bar">
        <div class="timing-ctrl-group">
          <span>VT 档位：</span>
          <div class="segmented" id="dd-vt-toggle">
            ${vtTiers.map((vt) => `<button type="button" class="seg-btn ${t.vt_tier === vt ? "active" : ""}" data-vt="${escHtml(vt)}">${escHtml(vt)} (${state.config.tech_lib.vt_tiers?.[vt]?.gate_delay_ps ?? 30}ps)</button>`).join("")}
          </div>
        </div>
        <button type="button" class="toggle-chip ${t.use_signoff_margin ? "active" : ""}" id="dd-margin-toggle" title="切换 R2R 预算是否扣除 300ps Signoff Setup/Uncert 余量">
          ${t.use_signoff_margin ? "✓ 已扣 300ps 余量 (700ps)" : "纯 1000ps R2R (点击扣 300ps 对照)"}
        </button>
      </div>
      ${String(t.vt_tier).toUpperCase() === "ULVT" ? `<div class="ulvt-banner">⚠️ 12-10 周会已禁用 ULVT，此处仅作理论极限参考</div>` : ""}
      <div class="timing-split-grid">
        <div class="timing-pane">
          <div class="timing-pane-title">
            <span>R2R 寄存器间路径</span>
            <span class="vt-pill">${t.use_signoff_margin ? "700ps" : "1000ps"}</span>
          </div>
          <div class="timing-pane-row"><span>有效窗口 / 安全级数</span><strong class="mono">${t.r2r_t_eff_ps.toFixed(0)} ps / ${t.r2r_l_max_safe.toFixed(1)} L</strong></div>
          <div class="timing-pane-row"><span>扣 300ps 余量对照</span><span class="mono">${t.r2r_t_eff_with_margin_ps.toFixed(0)} ps / ${t.r2r_l_max_with_margin.toFixed(1)} L</span></div>
          <div class="timing-pane-row"><span>R2R 实测 WNS</span><strong class="mono" style="color:${t.r2r_wns_ps != null && t.r2r_wns_ps < -300 ? "var(--cheat-fg)" : "var(--text)"}">${t.r2r_wns_ps == null ? "—" : `${t.r2r_wns_ps.toFixed(1)} ps`}</strong></div>
        </div>
        <div class="timing-pane">
          <div class="timing-pane-title">
            <span>IO / 边界路径</span>
            <span class="vt-pill">IO ${t.io_delay_ps.toFixed(0)} / SU ${t.io_su_delay_ps.toFixed(0)}</span>
          </div>
          <div class="timing-pane-row"><span>边界窗口 / 安全级数</span><strong class="mono">${t.io_t_eff_ps.toFixed(0)} ps / ${t.io_l_max_safe.toFixed(1)} L</strong></div>
          <div class="timing-pane-row"><span>实测级数 / f_max</span><span class="mono">${t.logic_levels == null ? "—" : `${t.logic_levels} L`} · ${t.f_max_ghz == null ? "—" : `${t.f_max_ghz.toFixed(2)} GHz`}</span></div>
          <div class="timing-pane-row"><span>边界 / 全局 WNS</span><strong class="mono" style="color:${t.io_wns_ps != null && t.io_wns_ps < -300 ? "var(--cheat-fg)" : "var(--text)"}">${t.io_wns_ps == null ? "—" : `${t.io_wns_ps.toFixed(1)} ps`}</strong></div>
        </div>
      </div>
      ${fpBoxHtml}
      <div class="timing-disclaimer">时序受单条长尾路径与跨模块线长支配，<code>T_min,phys</code> 用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。</div>
      ${renderPolicyStripHtml(true)}
      <div style="margin-top:10px">${flagHtml}</div>
    `;
    bindTooltipTargets($("#deepdive-timing-card"));
    $$("#dd-vt-toggle .seg-btn", $("#deepdive-timing-card")).forEach((btn) => {
      btn.addEventListener("click", () => applyDeepDiveOverride(m.module_id, { vt_tier: btn.dataset.vt }));
    });
    $("#dd-margin-toggle", $("#deepdive-timing-card")).addEventListener("click", () => {
      applyDeepDiveOverride(m.module_id, { use_signoff_margin: !t.use_signoff_margin });
    });

    // Throughput Card
    const tp = m.throughput;
    const metricPills = Object.entries(tp.metrics || {})
      .map(([k, v]) => {
        const zhLbl = THROUGHPUT_METRIC_LABELS[k] || labelBreakdownKey(k);
        const valStr = typeof v === "boolean" ? (v ? "开启" : "关闭") : k.includes("ratio") ? `${Number(v).toFixed(2)}×` : String(v);
        return `<div class="kv-item" title="${escHtml(k)}"><div class="kv-label">${escHtml(zhLbl)}</div><div class="kv-val mono" style="font-size:14px">${escHtml(valStr)}</div></div>`;
      })
      .join("");
    const bnZh = BOTTLENECK_LABELS[tp.active_bottleneck] || tp.active_bottleneck || "无";
    $("#deepdive-throughput-card").innerHTML = `
      <div class="card-header">
        <div>
          <h3>吞吐与带宽屋顶 (Throughput / BW)</h3>
          <p class="card-desc">当前主瓶颈：<strong title="${escHtml(tp.active_bottleneck || "")}">${escHtml(bnZh)}</strong></p>
        </div>
        <button type="button" class="btn btn-ghost btn-xs" data-open-calc="throughput">怎么算的？</button>
      </div>
      <p style="margin:0 0 10px;font-size:13.5px;color:var(--text)">${escHtml(tp.summary)}</p>
      ${metricPills ? `<div class="kv-grid">${metricPills}</div>` : ""}
      ${m.notes ? `<p class="card-desc" style="margin-top:12px"><strong>实测备注：</strong>${escHtml(m.notes)}</p>` : ""}
    `;

    // Guardrail + Recommendations Card
    const g = m.guardrail;
    const recs = MODULE_RECS[m.module_id] || [];
    $("#deepdive-guardrail-card").innerHTML = `
      <div class="card-header">
        <div>
          <h3>护栏不变量与工程建议 (Guardrails &amp; Actions)</h3>
          <p class="card-desc">${escHtml(cfgMod.guardrails?.description || "")}</p>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          ${statusBadge(g.status)}
          <button type="button" class="btn btn-ghost btn-xs" data-open-calc="guardrail">怎么算的？</button>
        </div>
      </div>
      <div style="font-size:12.5px;color:var(--text-secondary)">
        <strong>判据结论 (${g.is_legal ? "Legal" : "Illegal"})：</strong>
        <ul class="flag-list">
          ${g.reasons.map((r) => `<li>${escHtml(r)}</li>`).join("")}
          ${(g.warnings || []).map((w) => `<li style="color:var(--opt-fg)">⚠ ${escHtml(w)}</li>`).join("")}
        </ul>
      </div>
      <div style="margin-top:12px;font-size:12.5px">
        <strong style="color:var(--accent)">工程优化建议：</strong>
        <ul class="rec-list">
          ${recs.map((r) => `<li>${escHtml(r)}</li>`).join("")}
        </ul>
      </div>
    `;

    // Derivation Drawer
    const drawer = $("#deepdive-calc-drawer");
    $("#deepdive-calc-subtitle").textContent = `${m.module_id} 当前参数（${t.vt_tier} · ${t.use_signoff_margin ? "扣300ps余量" : "纯1000ps R2R"}）下的白话公式与代入结果`;
    if (opts.openCalcs && opts.highlightGroup) {
      state.calcFilterGroup = opts.highlightGroup;
    }
    renderDeepDiveCalcDrawer(m, opts.highlightGroup || (state.calcFilterGroup === "all" ? null : state.calcFilterGroup));
    if (opts.openCalcs) {
      drawer.open = true;
      if (opts.highlightGroup) openDeepDiveCalcGroup(opts.highlightGroup);
    }

    // Bind "怎么算的？" quick buttons on all 4 cards
    $$("[data-open-calc]", $("#tab-deepdive")).forEach((btn) => {
      btn.addEventListener("click", () => openDeepDiveCalcGroup(btn.dataset.openCalc));
    });

    // Render dedicated interactive visual
    renderModuleVisual(m.module_id, m, cfgMod);
  }

  function renderDeepDivePills() {
    const mods = getOrderedModules();
    const bar = $("#deepdive-module-pills");
    bar.innerHTML = mods
      .map(
        (m) => `
        <button type="button" class="module-pill ${m.module_id === state.selectedModule ? "active" : ""}" data-mod="${escHtml(m.module_id)}">
          <span class="status-dot dot-${escHtml(m.guardrail.status)}"></span>
          ${escHtml(m.module_id)}
          ${m.is_reference ? `<span style="font-size:10px;opacity:0.65">(ref)</span>` : ""}
        </button>
      `
      )
      .join("");
    $$(".module-pill", bar).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedModule = btn.dataset.mod;
        renderDeepDive();
      });
    });
  }

  function renderModuleVisual(moduleId, m, cfgMod) {
    const panel = $("#deepdive-visual-panel");
    if (moduleId === "DTE") return renderDteVisual(panel);
    if (moduleId === "MU") return renderMuVisual(panel, m);
    if (moduleId === "VU") return renderVuVisual(panel, m, cfgMod);
    if (moduleId === "TS") return renderTsVisual(panel, m, cfgMod);
    if (moduleId === "RVCore") return renderRvVisual(panel, m, cfgMod);
    if (moduleId === "Cmem") return renderCmemVisual(panel, m, cfgMod);
    panel.innerHTML = `<p class="card-desc">No dedicated visual for this module.</p>`;
  }

  // ---- DTE: Interactive 6-Ceiling Bandwidth Roofline Curve ----
  function renderDteVisual(panel) {
    const p = state.dteParams;
    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>DTE 6-Ceiling 精确带宽屋顶仿真器 (512B – 32KB)</h2>
          <p class="card-desc">实时调用 <code>POST /api/dte-sweep</code> 计算 6 条硬约束天花板与 Little's Law 最小缓存深度</p>
        </div>
        <div class="segmented" id="dte-target-toggle">
          <button type="button" class="seg-btn ${p.target === "mmem" ? "active" : ""}" data-target="mmem">Mmem (30T)</button>
          <button type="button" class="seg-btn ${p.target === "cmem" ? "active" : ""}" data-target="cmem">Cmem (10T/13T)</button>
        </div>
      </div>

      <div id="dte-cheat-banner" class="alert-banner is-ok">正在计算 Little's Law 护栏...</div>

      <div class="dte-layout">
        <div class="control-panel">
          <div class="slider-row">
            <div class="slider-head"><span>InCh Buffer Depth (entries)</span><span class="mono" id="val-in_buf_depth">${p.in_buf_depth}</span></div>
            <input type="range" min="8" max="48" step="1" value="${p.in_buf_depth}" data-dte-param="in_buf_depth" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>RVCore Writes (n_rv_writes)</span><span class="mono" id="val-n_rv_writes">${p.n_rv_writes}</span></div>
            <input type="range" min="1" max="24" step="1" value="${p.n_rv_writes}" data-dte-param="n_rv_writes" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>RV Cycles/Write (1.0 Ideal / 3.2 FW)</span><span class="mono" id="val-rv_cycles_per_write">${p.rv_cycles_per_write.toFixed(1)}T</span></div>
            <input type="range" min="1.0" max="3.4" step="0.2" value="${p.rv_cycles_per_write}" data-dte-param="rv_cycles_per_write" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>InCh TaskQ Depth</span><span class="mono" id="val-taskq_in">${p.taskq_in}</span></div>
            <input type="range" min="1" max="8" step="1" value="${p.taskq_in}" data-dte-param="taskq_in" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>Write Outstanding (wostd)</span><span class="mono" id="val-wostd">${p.wostd}</span></div>
            <input type="range" min="8" max="64" step="1" value="${p.wostd}" data-dte-param="wostd" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>OutCh Payload Buf (outch_pbuf)</span><span class="mono" id="val-outch_pbuf">${p.outch_pbuf}</span></div>
            <input type="range" min="8" max="48" step="1" value="${p.outch_pbuf}" data-dte-param="outch_pbuf" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>Router TX Credit (C_tx)</span><span class="mono" id="val-tx_credit">${p.tx_credit}</span></div>
            <input type="range" min="4" max="32" step="1" value="${p.tx_credit}" data-dte-param="tx_credit" />
          </div>
          <div class="slider-row">
            <div class="slider-head"><span>TX Credit Return RTT (d)</span><span class="mono" id="val-credit_return_d">${p.credit_return_d}T</span></div>
            <input type="range" min="2" max="36" step="1" value="${p.credit_return_d}" data-dte-param="credit_return_d" />
          </div>
          <div style="display:flex;gap:8px;margin-top:4px">
            <button type="button" class="btn btn-ghost btn-sm" id="btn-dte-preset-nom" style="flex:1">基线 32/32</button>
            <button type="button" class="btn btn-ghost btn-sm" id="btn-dte-preset-hack" style="flex:1;color:var(--cheat-fg)">模拟 12-05 作弊</button>
          </div>
        </div>

        <div>
          <div class="svg-stage" id="dte-roofline-svg"></div>
          <div class="kv-grid" id="dte-sweep-kpis" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-top:12px"></div>
        </div>
      </div>
    `;

    $$("#dte-target-toggle .seg-btn", panel).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.dteParams.target = btn.dataset.target;
        $$("#dte-target-toggle .seg-btn", panel).forEach((b) => b.classList.toggle("active", b === btn));
        updateDteSweep();
      });
    });

    $$("input[data-dte-param]", panel).forEach((inp) => {
      inp.addEventListener("input", () => {
        const key = inp.dataset.dteParam;
        const val = Number(inp.value);
        state.dteParams[key] = val;
        const lbl = $(`#val-${key}`, panel);
        if (lbl) lbl.textContent = key === "rv_cycles_per_write" ? `${val.toFixed(1)}T` : key === "credit_return_d" ? `${val}T` : String(val);
        updateDteSweep();
      });
    });

    $("#btn-dte-preset-nom", panel).addEventListener("click", () => {
      Object.assign(state.dteParams, {
        target: "mmem", n_rv_writes: 1, rv_cycles_per_write: 1.0, taskq_in: 2,
        wostd: 32, outch_pbuf: 32, tx_credit: 16, credit_return_d: 6, in_buf_depth: 32,
      });
      renderDteVisual(panel);
    });
    $("#btn-dte-preset-hack", panel).addEventListener("click", () => {
      Object.assign(state.dteParams, {
        target: "mmem", n_rv_writes: 1, rv_cycles_per_write: 1.0, taskq_in: 2,
        wostd: 32, outch_pbuf: 11, tx_credit: 16, credit_return_d: 6, in_buf_depth: 8,
      });
      renderDteVisual(panel);
    });

    updateDteSweep();
  }

  let dteSweepSeq = 0;
  async function updateDteSweep() {
    const seq = ++dteSweepSeq;
    try {
      const data = await apiDteSweep(state.dteParams);
      if (seq !== dteSweepSeq) return;
      state.dteSweepData = data;
      drawDteSweepSvg(data);
    } catch (err) {
      const b = $("#dte-cheat-banner");
      if (b) {
        b.className = "alert-banner";
        b.textContent = `DTE sweep error: ${err.message}`;
      }
    }
  }

  function drawDteSweepSvg(data) {
    const banner = $("#dte-cheat-banner");
    if (banner) {
      if (data.cheat_alert) {
        banner.className = "alert-banner pulse";
        banner.innerHTML = `🚨 <strong>CHEAT_ALERT：</strong> ${escHtml(data.cheat_reasons.join("；"))}（单通道满速必将反压停顿！）`;
      } else if (data.out_buf_warning) {
        banner.className = "alert-banner";
        banner.style.borderColor = "var(--opt-bd)";
        banner.style.background = "var(--opt-bg)";
        banner.style.color = "var(--opt-fg)";
        banner.innerHTML = `⚠ <strong>边界提示：</strong> InCh 深度 ${data.params.in_buf_depth} ≥ d_in_min=${data.d_in_min}（合法）；OutCh pbuf=${data.params.outch_pbuf} 距理想 d_out_min=${data.d_out_min} 差 1 项（-3% Mmem 读带宽）。`;
      } else {
        banner.className = "alert-banner is-ok";
        banner.style = "";
        banner.innerHTML = `✓ <strong>Little's Law 合法通过：</strong> InCh=${data.params.in_buf_depth} ≥ d_in_min (${data.d_in_min}) · OutCh=${data.params.outch_pbuf} ≥ d_out_min (${data.d_out_min})`;
      }
    }

    const pts = data.points;
    const W = 740;
    const H = 330;
    const leftM = 58;
    const rightM = 28;
    const topM = 34;
    const botM = 46;
    const plotW = W - leftM - rightM;
    const plotH = H - topM - botM;
    const yMax = 280;

    const xOf = (i) => leftM + (i / (pts.length - 1)) * plotW;
    const yOf = (v) => topM + plotH - (Math.min(yMax, Math.max(0, v)) / yMax) * plotH;

    const series = [
      { key: "port_peak", name: "Port Peak", color: "#94a3b8", dash: "4,4" },
      { key: "taskq_pipe", name: "TaskQ Pipe", color: "#38bdf8", dash: "" },
      { key: "wostd", name: "wostd", color: "#f59e0b", dash: "6,3" },
      { key: "outch_pbuf", name: "OutCh pbuf", color: "#a78bfa", dash: "3,3" },
      { key: "tx_credit", name: "TX Credit", color: "#22d3ee", dash: "8,3" },
      { key: "rv_dispatch", name: "RV Dispatch", color: "#fb7185", dash: "" },
    ];

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;

    // Legend
    series.forEach((s, idx) => {
      const lx = leftM + idx * 108;
      svg += `<line x1="${lx}" y1="14" x2="${lx + 16}" y2="14" stroke="${s.color}" stroke-width="2.2" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""}/>`;
      svg += `<text x="${lx + 21}" y="18" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-secondary)">${s.name}</text>`;
    });

    // Y grid
    [0, 64, 128, 192, 256].forEach((yv) => {
      const gy = yOf(yv);
      svg += `<line x1="${leftM}" y1="${gy}" x2="${W - rightM}" y2="${gy}" stroke="${yv === 256 ? "rgba(56,189,248,0.35)" : "var(--grid-line)"}" stroke-width="1"/>`;
      svg += `<text x="${leftM - 8}" y="${gy + 4}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-muted)">${yv}</text>`;
    });
    svg += `<text x="14" y="${topM + plotH / 2}" transform="rotate(-90 14 ${topM + plotH / 2})" text-anchor="middle" font-size="11" fill="var(--text-secondary)">Bandwidth (B/cycle = GB/s @ 1GHz)</text>`;

    // X ticks
    pts.forEach((pt, i) => {
      const gx = xOf(i);
      const lbl = pt.packet_bytes >= 1024 ? `${pt.packet_bytes / 1024}KB` : `${pt.packet_bytes}B`;
      svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + plotH}" stroke="var(--grid-line)" stroke-width="1"/>`;
      svg += `<text x="${gx}" y="${H - 18}" text-anchor="middle" font-size="11" font-family="ui-monospace,monospace" fill="var(--text-secondary)">${lbl}</text>`;
    });

    // 6 ceiling lines
    series.forEach((s) => {
      const d = pts
        .map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(pt.ceilings_bpc[s.key] ?? yMax).toFixed(1)}`)
        .join(" ");
      svg += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.9" opacity="0.82" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""}/>`;
    });

    // Effective min envelope (bold emerald/crimson if cheat)
    const envColor = data.cheat_alert ? "#f43f5e" : "#10b981";
    const envPath = pts.map((pt, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(pt.effective_bw_bpc).toFixed(1)}`).join(" ");
    const areaPath = `${envPath} L${xOf(pts.length - 1).toFixed(1)},${yOf(0).toFixed(1)} L${xOf(0).toFixed(1)},${yOf(0).toFixed(1)} Z`;
    svg += `<path d="${areaPath}" fill="${envColor}" opacity="0.11"/>`;
    svg += `<path d="${envPath}" fill="none" stroke="${envColor}" stroke-width="3.2" stroke-linejoin="round"/>`;

    // Interactive hover points
    pts.forEach((pt, i) => {
      const cx = xOf(i);
      const cy = yOf(pt.effective_bw_bpc);
      const lbl = pt.packet_bytes >= 1024 ? `${pt.packet_bytes / 1024} KB` : `${pt.packet_bytes} B`;
      const rows = Object.entries(pt.ceilings_bpc)
        .map(([k, v]) => `<div class="tt-row"><span style="${k === pt.active_bottleneck ? "color:#fbbf24;font-weight:700" : ""}">${k}:</span><span class="mono">${v.toFixed(2)} B/T</span></div>`)
        .join("");
      const tt = escHtml(
        `<div class="tt-title">Packet ${lbl} (${pt.packet_beats} beats)</div>` +
        `<div class="tt-row"><span>Effective BW (min):</span><span class="mono" style="color:#34d399;font-weight:700">${pt.effective_bw_bpc.toFixed(2)} B/T</span></div>` +
        `<div class="tt-row"><span>Active Bottleneck:</span><span class="mono">${pt.active_bottleneck}</span></div>` +
        `<hr style="border:none;border-top:1px solid rgba(148,163,184,0.2);margin:5px 0"/>` +
        rows
      );
      svg += `<circle cx="${cx}" cy="${cy}" r="5.5" fill="${envColor}" stroke="var(--surface)" stroke-width="2" data-tt="${tt}" style="cursor:pointer"/>`;
      svg += `<text x="${cx}" y="${cy - 10}" text-anchor="middle" font-size="10" font-family="ui-monospace,monospace" font-weight="700" fill="${envColor}">${pt.effective_bw_bpc.toFixed(0)}</text>`;
    });

    svg += `</svg>`;
    const stage = $("#dte-roofline-svg");
    if (stage) {
      stage.innerHTML = svg;
      bindTooltipTargets(stage);
    }

    const pt4k = pts.find((x) => x.packet_bytes === 4096) || pts[3];
    const pt16k = pts.find((x) => x.packet_bytes === 16384) || pts[5];
    const kpiBox = $("#dte-sweep-kpis");
    if (kpiBox) {
      kpiBox.innerHTML = `
        <div class="kv-item"><div class="kv-label">d_in_min (23 + n_rv)</div><div class="kv-val mono" style="color:${data.in_buf_violation ? "var(--cheat-fg)" : "var(--pass-fg)"}">${data.d_in_min} entries</div></div>
        <div class="kv-item"><div class="kv-label">d_out_min (R_mem + 3)</div><div class="kv-val mono">${data.d_out_min} entries</div></div>
        <div class="kv-item"><div class="kv-label">4KB 有效带宽 / 瓶颈</div><div class="kv-val mono" style="font-size:14px">${pt4k.effective_bw_bpc.toFixed(1)} B/T <span style="font-size:11px;color:var(--text-muted)">(${pt4k.active_bottleneck})</span></div></div>
        <div class="kv-item"><div class="kv-label">16KB 有效带宽 / 瓶颈</div><div class="kv-val mono" style="font-size:14px">${pt16k.effective_bw_bpc.toFixed(2)} B/T <span style="font-size:11px;color:var(--text-muted)">(${pt16k.active_bottleneck})</span></div></div>
      `;
    }
  }

  // ---- MU: Log-Log Compute-vs-Mmem Roofline + SRAM vs Logic Breakdown ----
  function renderMuVisual(panel, m) {
    const modes = m.throughput.ceilings;
    const sel = state.muPrecision;
    const bd = m.area.breakdown;

    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>MU Batch=1 精确 Ridge 对齐 (Log-Log Roofline) &amp; 非 SRAM 逻辑剖析</h2>
          <p class="card-desc">切换 W16A16 / W8A8 / W4A8 观察 8 TB/s Mmem 带宽斜线与三档算力天花板的精确脊点对齐</p>
        </div>
        <div class="segmented" id="mu-prec-toggle">
          ${["W16A16", "W8A8", "W4A8"].map((k) => `<button type="button" class="seg-btn ${sel === k ? "active" : ""}" data-prec="${k}">${k}</button>`).join("")}
        </div>
      </div>
      <div class="grid-2">
        <div class="svg-stage" id="mu-roofline-svg"></div>
        <div class="svg-stage" id="mu-logic-svg"></div>
      </div>
    `;

    $$("#mu-prec-toggle .seg-btn", panel).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.muPrecision = btn.dataset.prec;
        renderMuVisual(panel, m);
      });
    });

    // Log-Log SVG: X = AI (0.125 to 32 Ops/Byte), Y = Perf (1 to 64 TOPS)
    const W = 560;
    const H = 310;
    const leftM = 58;
    const rightM = 24;
    const topM = 26;
    const botM = 46;
    const plotW = W - leftM - rightM;
    const plotH = H - topM - botM;
    const minX = Math.log2(0.125);
    const maxX = Math.log2(32);
    const minY = Math.log2(1);
    const maxY = Math.log2(64);
    const xPos = (ai) => leftM + ((Math.log2(ai) - minX) / (maxX - minX)) * plotW;
    const yPos = (tops) => topM + plotH - ((Math.log2(tops) - minY) / (maxY - minY)) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    [0.125, 0.25, 0.5, 1, 2, 4, 8, 16, 32].forEach((ai) => {
      const gx = xPos(ai);
      svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + plotH}" stroke="var(--grid-line)"/>`;
      svg += `<text x="${gx}" y="${H - 22}" text-anchor="middle" font-size="10" font-family="ui-monospace,monospace" fill="var(--text-muted)">${ai}</text>`;
    });
    [1, 2, 4, 8, 16, 32, 64].forEach((tp) => {
      const gy = yPos(tp);
      svg += `<line x1="${leftM}" y1="${gy}" x2="${W - rightM}" y2="${gy}" stroke="var(--grid-line)"/>`;
      svg += `<text x="${leftM - 8}" y="${gy + 4}" text-anchor="end" font-size="10" font-family="ui-monospace,monospace" fill="var(--text-muted)">${tp}</text>`;
    });
    svg += `<text x="${leftM + plotW / 2}" y="${H - 5}" text-anchor="middle" font-size="11" fill="var(--text-secondary)">Arithmetic Intensity (Ops / Byte of Weight)</text>`;
    svg += `<text x="15" y="${topM + plotH / 2}" transform="rotate(-90 15 ${topM + plotH / 2})" text-anchor="middle" font-size="11" fill="var(--text-secondary)">Compute (TOPS)</text>`;

    // 8 TB/s Mmem slope line: Perf = 8 * AI (TOPS)
    svg += `<line x1="${xPos(0.125)}" y1="${yPos(1.0)}" x2="${xPos(8)}" y2="${yPos(64)}" stroke="#38bdf8" stroke-width="2" stroke-dasharray="5,4" opacity="0.7"/>`;
    svg += `<text x="${xPos(0.45)}" y="${yPos(4.5)}" transform="rotate(-33 ${xPos(0.45)} ${yPos(4.5)})" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#38bdf8">Mmem 8 TB/s</text>`;

    const modeMeta = [
      { key: "W16A16", color: "#a78bfa", aiRidge: 1.0, peak: modes.W16A16.peak_tops },
      { key: "W8A8", color: "#34d399", aiRidge: 2.0, peak: modes.W8A8.peak_tops },
      { key: "W4A8", color: "#fbbf24", aiRidge: 4.0, peak: modes.W4A8.peak_tops },
    ];

    modeMeta.forEach((mm) => {
      const isSel = mm.key === sel;
      const rx = xPos(mm.aiRidge);
      const ry = yPos(mm.peak);
      const path = `M${xPos(0.125)},${yPos(1.0)} L${rx},${ry} L${xPos(32)},${ry}`;
      svg += `<path d="${path}" fill="none" stroke="${mm.color}" stroke-width="${isSel ? 3.4 : 1.6}" opacity="${isSel ? 1 : 0.4}"/>`;
      const tt = escHtml(
        `<div class="tt-title">MU ${mm.key} Batch=1 Ridge</div>` +
        `<div class="tt-row"><span>Peak Compute:</span><span class="mono">${mm.peak.toFixed(2)} TOPS</span></div>` +
        `<div class="tt-row"><span>AI_ridge (Batch=1):</span><span class="mono">${mm.aiRidge.toFixed(1)} Ops/Byte</span></div>` +
        `<div class="tt-row"><span>Required Weight BW:</span><span class="mono">8,192 B/T (8 TB/s)</span></div>` +
        `<div class="tt-row"><span>Batch=1 Utilization:</span><span class="mono" style="color:#34d399">100.0% Exact Match</span></div>`
      );
      svg += `<circle cx="${rx}" cy="${ry}" r="${isSel ? 6.5 : 4.2}" fill="${mm.color}" stroke="var(--surface)" stroke-width="2" data-tt="${tt}" style="cursor:pointer"/>`;
      svg += `<text x="${xPos(31)}" y="${ry - 6}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" font-weight="${isSel ? 700 : 500}" fill="${mm.color}">${mm.key}: ${mm.peak.toFixed(1)} TOPS</text>`;
      if (isSel) {
        svg += `<line x1="${rx}" y1="${ry}" x2="${rx}" y2="${topM + plotH}" stroke="${mm.color}" stroke-width="1.4" stroke-dasharray="3,3"/>`;
        svg += `<text x="${rx}" y="${topM + 14}" text-anchor="middle" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="${mm.color}">Batch=1 Ridge @ AI=${mm.aiRidge}</text>`;
      }
    });
    svg += `</svg>`;
    $("#mu-roofline-svg", panel).innerHTML = svg;

    // Right chart: SRAM vs Non-SRAM Logic breakdown
    const W2 = 540;
    const H2 = 310;
    const barX = 140;
    const barW = 340;
    const sramLef = bd.a_sram_lef_um2;
    const sramPhys = bd.a_sram_phys_um2;
    const logDc = bd.a_logic_dc_um2;
    const logArch = bd.a_logic_arch_um2;
    const logPhys = bd.a_logic_phys_um2;
    const fpBound = m.area.a_fp_bound_um2;
    const maxA = fpBound * 1.05;
    const wOf = (v) => (v / maxA) * barW;

    let svg2 = `<svg viewBox="0 0 ${W2} ${H2}" xmlns="http://www.w3.org/2000/svg">`;
    svg2 += `<text x="16" y="22" font-size="12.5" font-weight="700" fill="var(--text)">MU 面积结构拆解：36 MiB SRAM vs 非 SRAM 逻辑</text>`;

    const items = [
      { y: 54, label: "FP Bound (52.7%)", val: fpBound, color: "#a78bfa", sub: "70.56 mm² (Macro 填充下界)" },
      { y: 108, label: "Mmem SRAM LEF", val: sramLef, color: "#38bdf8", sub: `37.21 mm² (η_phys=${fmtPct(bd.eta_sram_phys)})`, inner: sramPhys, innerColor: "#10b981" },
      { y: 162, label: "非 SRAM 逻辑 DC", val: logDc, color: "#f59e0b", sub: `7.67 mm² (η_logic_total=${fmtPct(bd.eta_logic_total)}, DW_fifo~42%)`, inner: logArch, innerColor: "#fbbf24" },
      { y: 216, label: "逻辑 Tier-0 物理下界", val: logPhys, color: "#34d399", sub: "2.91 mm² (MAC + 最小流水)" },
    ];

    items.forEach((it) => {
      svg2 += `<text x="${barX - 10}" y="${it.y + 15}" text-anchor="end" font-size="11.5" font-weight="600" fill="var(--text-secondary)">${it.label}</text>`;
      svg2 += `<rect x="${barX}" y="${it.y}" width="${barW}" height="22" rx="5" fill="var(--bg-subtle)" stroke="var(--border)"/>`;
      svg2 += `<rect x="${barX}" y="${it.y}" width="${Math.max(6, wOf(it.val))}" height="22" rx="5" fill="${it.color}" opacity="0.82"/>`;
      if (it.inner) {
        svg2 += `<rect x="${barX}" y="${it.y + 4}" width="${Math.max(4, wOf(it.inner))}" height="14" rx="3" fill="${it.innerColor}" opacity="0.95"/>`;
      }
      svg2 += `<text x="${barX + 6}" y="${it.y + 37}" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-muted)">${it.sub}</text>`;
    });

    // Logic efficiency callout box
    svg2 += `<rect x="16" y="264" width="${W2 - 32}" height="34" rx="8" fill="var(--opt-bg)" stroke="var(--opt-bd)"/>`;
    svg2 += `<text x="28" y="285" font-size="11.5" font-weight="600" fill="var(--opt-fg)">优化结论：整块 MU 受 36MiB SRAM 掩盖 (η=77.2%)，但剥离后非 SRAM 逻辑仅 37.9%，DW_fifo 是头号压缩目标。</text>`;
    svg2 += `</svg>`;
    $("#mu-logic-svg", panel).innerHTML = svg2;
    bindTooltipTargets(panel);
  }

  // ---- VU: Log-Log Compute-vs-Cmem Roofline + LLM Kernels + 6T vs 9T ----
  function renderVuVisual(panel, m, cfgMod) {
    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>VU Cmem 带宽 vs 向量算力 Roofline (含 LLM 典型算子) &amp; 6T vs 9T 权衡</h2>
          <p class="card-desc">128 GB/s Cmem 单向带宽 vs 32 GOPS (FP32) / 64 GOPS (BF16)，脊点 AI_ridge = 0.25–0.50 Ops/Byte</p>
        </div>
      </div>
      <div class="grid-2">
        <div class="svg-stage" id="vu-roofline-svg"></div>
        <div class="svg-stage" id="vu-6t9t-svg"></div>
      </div>
    `;

    // Log-Log VU Roofline: AI 0.03125..4, Perf 4..128 GOPS
    const W = 560;
    const H = 310;
    const leftM = 58;
    const rightM = 24;
    const topM = 26;
    const botM = 46;
    const plotW = W - leftM - rightM;
    const plotH = H - topM - botM;
    const minX = Math.log2(0.03125);
    const maxX = Math.log2(4);
    const minY = Math.log2(4);
    const maxY = Math.log2(128);
    const xPos = (ai) => leftM + ((Math.log2(ai) - minX) / (maxX - minX)) * plotW;
    const yPos = (gops) => topM + plotH - ((Math.log2(gops) - minY) / (maxY - minY)) * plotH;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    [0.0625, 0.125, 0.25, 0.5, 1, 2, 4].forEach((ai) => {
      const gx = xPos(ai);
      svg += `<line x1="${gx}" y1="${topM}" x2="${gx}" y2="${topM + plotH}" stroke="var(--grid-line)"/>`;
      svg += `<text x="${gx}" y="${H - 22}" text-anchor="middle" font-size="10" font-family="ui-monospace,monospace" fill="var(--text-muted)">${ai}</text>`;
    });
    [4, 8, 16, 32, 64, 128].forEach((g) => {
      const gy = yPos(g);
      svg += `<line x1="${leftM}" y1="${gy}" x2="${W - rightM}" y2="${gy}" stroke="var(--grid-line)"/>`;
      svg += `<text x="${leftM - 8}" y="${gy + 4}" text-anchor="end" font-size="10" font-family="ui-monospace,monospace" fill="var(--text-muted)">${g}</text>`;
    });
    svg += `<text x="${leftM + plotW / 2}" y="${H - 5}" text-anchor="middle" font-size="11" fill="var(--text-secondary)">Arithmetic Intensity (Ops / Byte)</text>`;
    svg += `<text x="15" y="${topM + plotH / 2}" transform="rotate(-90 15 ${topM + plotH / 2})" text-anchor="middle" font-size="11" fill="var(--text-secondary)">Performance (GOPS)</text>`;

    // BF16 roof (64 GOPS, ridge 0.5) & FP32 roof (32 GOPS, ridge 0.25)
    svg += `<path d="M${xPos(0.03125)},${yPos(4)} L${xPos(0.5)},${yPos(64)} L${xPos(4)},${yPos(64)}" fill="none" stroke="#38bdf8" stroke-width="2.8"/>`;
    svg += `<path d="M${xPos(0.03125)},${yPos(4)} L${xPos(0.25)},${yPos(32)} L${xPos(4)},${yPos(32)}" fill="none" stroke="#a78bfa" stroke-width="2.4" stroke-dasharray="6,3"/>`;
    svg += `<text x="${xPos(3.8)}" y="${yPos(64) - 6}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#38bdf8">BF16 Peak: 64 GOPS (AI_ridge=0.50)</text>`;
    svg += `<text x="${xPos(3.8)}" y="${yPos(32) - 6}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#a78bfa">FP32 Peak: 32 GOPS (AI_ridge=0.25)</text>`;
    svg += `<text x="${xPos(0.09)}" y="${yPos(15)}" transform="rotate(-36 ${xPos(0.09)} ${yPos(15)})" font-size="10.5" font-family="ui-monospace,monospace" fill="#38bdf8">Cmem 128 GB/s</text>`;

    // LLM Kernel Markers
    const kernels = [
      { name: "VecADD", ai: 0.083, perf: 10.6, regime: "Memory-Bound (Cmem)", color: "#fb7185" },
      { name: "TopK", ai: 0.16, perf: 20.5, regime: "Memory-Bound (Cmem)", color: "#f59e0b" },
      { name: "RMSNorm", ai: 0.30, perf: 32.0, regime: "FP32 Compute / BF16 Mem", color: "#34d399" },
      { name: "SwiGLU", ai: 0.42, perf: 53.8, regime: "Near BF16 Ridge", color: "#22d3ee" },
      { name: "Softmax", ai: 0.85, perf: 64.0, regime: "Compute-Bound (VSFU)", color: "#a78bfa" },
    ];
    kernels.forEach((k) => {
      const cx = xPos(k.ai);
      const cy = yPos(k.perf);
      const tt = escHtml(
        `<div class="tt-title">LLM Kernel: ${k.name}</div>` +
        `<div class="tt-row"><span>AI:</span><span class="mono">${k.ai.toFixed(3)} Ops/Byte</span></div>` +
        `<div class="tt-row"><span>Roofline Ceiling:</span><span class="mono">${k.perf.toFixed(1)} GOPS</span></div>` +
        `<div class="tt-row"><span>Regime:</span><span>${k.regime}</span></div>`
      );
      svg += `<circle cx="${cx}" cy="${cy}" r="6" fill="${k.color}" stroke="var(--surface)" stroke-width="2" data-tt="${tt}" style="cursor:pointer"/>`;
      svg += `<text x="${cx}" y="${cy + 16}" text-anchor="middle" font-size="10" font-family="ui-monospace,monospace" font-weight="700" fill="${k.color}">${k.name}</text>`;
    });
    svg += `</svg>`;
    $("#vu-roofline-svg", panel).innerHTML = svg;

    // 6T SS vs 9T TT Comparison
    const area6t = cfgMod.actuals.dc_area_um2;
    const area9t = cfgMod.actuals.dc_area_alt?.["9t_tt_tight_um2"] || 1360000;
    const wns6t = cfgMod.actuals.wns_ps;
    const wns9t = cfgMod.actuals.wns_alt?.["9t_tt_inc_wns_ps"] ?? -67.8;
    const W2 = 520;
    const H2 = 310;
    let svg2 = `<svg viewBox="0 0 ${W2} ${H2}" xmlns="http://www.w3.org/2000/svg">`;
    svg2 += `<text x="16" y="22" font-size="12.5" font-weight="700" fill="var(--text)">VU 6T SS vs 9T TT 时序-面积代价对比</text>`;

    // Cards inside SVG
    const cols = [
      { x: 20, title: "6T SS_cold (当前基线)", area: area6t, wns: wns6t, etaRtl: m.area.eta_rtl, color: "#f43f5e", note: "时序未收敛 (-392ps)，需切流水" },
      { x: 270, title: "9T TT Tight (收敛方案)", area: area9t, wns: wns9t, etaRtl: m.area.breakdown.eta_rtl_9t_tight, color: "#10b981", note: "时序收敛 (-67.8ps)，但面积 +35%" },
    ];
    cols.forEach((c) => {
      svg2 += `<rect x="${c.x}" y="42" width="230" height="248" rx="11" fill="var(--bg-subtle)" stroke="${c.color}" stroke-opacity="0.55"/>`;
      svg2 += `<text x="${c.x + 14}" y="66" font-size="12.5" font-weight="700" fill="${c.color}">${c.title}</text>`;
      // Area bar
      const aw = (c.area / 1500000) * 196;
      svg2 += `<text x="${c.x + 14}" y="94" font-size="11" fill="var(--text-secondary)">DC 面积: <tspan font-family="ui-monospace,monospace" font-weight="700" fill="var(--text)">${fmtArea(c.area)}</tspan></text>`;
      svg2 += `<rect x="${c.x + 14}" y="102" width="196" height="16" rx="4" fill="var(--surface-2)"/>`;
      svg2 += `<rect x="${c.x + 14}" y="102" width="${aw.toFixed(1)}" height="16" rx="4" fill="#38bdf8"/>`;
      // WNS bar
      const ww = (Math.abs(c.wns) / 450) * 196;
      svg2 += `<text x="${c.x + 14}" y="146" font-size="11" fill="var(--text-secondary)">WNS: <tspan font-family="ui-monospace,monospace" font-weight="700" fill="${c.color}">${c.wns.toFixed(1)} ps</tspan></text>`;
      svg2 += `<rect x="${c.x + 14}" y="154" width="196" height="16" rx="4" fill="var(--surface-2)"/>`;
      svg2 += `<rect x="${c.x + 14}" y="154" width="${Math.min(196, ww).toFixed(1)}" height="16" rx="4" fill="${c.color}"/>`;
      // eta_RTL
      svg2 += `<text x="${c.x + 14}" y="198" font-size="11" fill="var(--text-secondary)">微架构效率 η_RTL: <tspan font-family="ui-monospace,monospace" font-weight="700" fill="var(--text)">${fmtPct(c.etaRtl)}</tspan></text>`;
      svg2 += `<text x="${c.x + 14}" y="226" font-size="11" fill="var(--text-muted)">A_arch 下界: ${fmtArea(m.area.a_arch_um2)}</text>`;
      svg2 += `<text x="${c.x + 14}" y="268" font-size="11" font-weight="600" fill="${c.color}">${c.note}</text>`;
    });
    svg2 += `</svg>`;
    $("#vu-6t9t-svg", panel).innerHTML = svg2;
    bindTooltipTargets(panel);
  }

  // ---- TS: State FF (15.3 kb) + Base Comb + Contention vs Bloat & R2R vs Boundary Timing ----
  function renderTsVisual(panel, m, cfgMod) {
    const sb = cfgMod.spec.state_breakdown_bits;
    const totalBits = Object.values(sb).reduce((s, v) => s + v, 0);
    const bd = m.area.breakdown;
    const seqUm2 = bd.a_seq_min_um2;
    const baseCombArchUm2 = bd.a_comb_base_arch_um2 ?? bd.a_comb_arch_um2;
    const contArchUm2 = bd.a_comb_contention_arch_um2 ?? 0;
    const sameCont = bd.same_cycle_contention !== false;
    const excessUm2 = Math.max(0, m.area.a_dc_um2 - m.area.a_arch_um2);
    const combActualUm2 = Math.max(0, m.area.a_dc_um2 - seqUm2);
    const combPct = (combActualUm2 / m.area.a_dc_um2) * 100;

    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>TS 状态 FF + 基础译码 + 同拍并发竞争 vs 实测冗余 &amp; R2R/边界时序仪</h2>
          <p class="card-desc">计入 16 流×4 口同拍竞争 (${fmtArea(contArchUm2)}) 后，A_arch 抬升至 ${fmtArea(m.area.a_arch_um2)}；DC 实测 ${fmtArea(m.area.a_dc_um2)} 仍有 ${fmtArea(excessUm2)} 冗余</p>
        </div>
        <button type="button" class="toggle-chip ${sameCont ? "active" : ""}" id="ts-contention-toggle">
          ${sameCont ? "✓ 计入同拍并发竞争 (+16.5k)" : "关闭同拍并发竞争 (旧版 41.3k)"}
        </button>
      </div>
      <div class="grid-2">
        <div class="svg-stage" id="ts-area-svg"></div>
        <div class="svg-stage" id="ts-timing-svg"></div>
      </div>
    `;

    $("#ts-contention-toggle", panel).addEventListener("click", () => {
      applyDeepDiveOverride("TS", { same_cycle_contention: !sameCont });
    });

    // Left: 4-Segment Stacked Area Split + State bits breakdown
    const W = 560;
    const H = 300;
    const barW = 490;
    const wOf = (v) => (v / m.area.a_dc_um2) * barW;
    const seqW = wOf(seqUm2);
    const baseW = wOf(baseCombArchUm2);
    const contW = wOf(contArchUm2);
    const excessW = Math.max(0, barW - seqW - baseW - contW);

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    svg += `<text x="20" y="22" font-size="12.5" font-weight="700" fill="var(--text)">DC 面积组成 (${fmtArea(m.area.a_dc_um2)})：合法微架构底线 vs 实测冗余 (${combPct.toFixed(1)}% 组合)</text>`;
    let curX = 20;
    svg += `<rect x="${curX.toFixed(1)}" y="38" width="${seqW.toFixed(1)}" height="32" rx="4" fill="#10b981"/>`;
    if (seqW > 46) svg += `<text x="${(curX + seqW / 2).toFixed(1)}" y="58" text-anchor="middle" font-size="10" font-weight="700" fill="#080d1a">FF ${fmtArea(seqUm2).replace(" µm²", "")}</text>`;
    curX += seqW;
    svg += `<rect x="${curX.toFixed(1)}" y="38" width="${baseW.toFixed(1)}" height="32" fill="#38bdf8"/>`;
    if (baseW > 54) svg += `<text x="${(curX + baseW / 2).toFixed(1)}" y="58" text-anchor="middle" font-size="10" font-weight="700" fill="#080d1a">基础 ${fmtArea(baseCombArchUm2).replace(" µm²", "")}</text>`;
    curX += baseW;
    if (contW > 1) {
      svg += `<rect x="${curX.toFixed(1)}" y="38" width="${contW.toFixed(1)}" height="32" fill="#a78bfa"/>`;
      if (contW > 44) svg += `<text x="${(curX + contW / 2).toFixed(1)}" y="58" text-anchor="middle" font-size="10" font-weight="700" fill="#080d1a">竞争 ${fmtArea(contArchUm2).replace(" µm²", "")}</text>`;
      curX += contW;
    }
    svg += `<rect x="${curX.toFixed(1)}" y="38" width="${excessW.toFixed(1)}" height="32" rx="4" fill="#f59e0b" opacity="0.85"/>`;
    if (excessW > 70) svg += `<text x="${(curX + excessW / 2).toFixed(1)}" y="58" text-anchor="middle" font-size="10.5" font-weight="700" fill="#080d1a">DC 冗余 ${fmtArea(excessUm2)}</text>`;

    // Tier-1 target marker
    const archX = 20 + seqW + baseW + contW;
    svg += `<line x1="${archX.toFixed(1)}" y1="30" x2="${archX.toFixed(1)}" y2="82" stroke="#38bdf8" stroke-width="2.2" stroke-dasharray="4,3"/>`;
    svg += `<text x="${archX.toFixed(1)}" y="96" text-anchor="middle" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#38bdf8">A_arch = ${fmtArea(m.area.a_arch_um2)} (η_RTL = ${fmtPct(m.area.eta_rtl)})</text>`;
    svg += `<text x="20" y="114" font-size="10.5" fill="var(--text-muted)">绿: 状态FF (${fmtArea(seqUm2)}) · 蓝: 基础译码 (${fmtArea(baseCombArchUm2)}) · 紫: 同拍竞争 (${fmtArea(contArchUm2)}) · 橙: 实测可砍冗余</text>`;

    // State breakdown horizontal mini bars
    svg += `<text x="20" y="138" font-size="12" font-weight="700" fill="var(--text-secondary)">最小语义状态 FF 分解 (总计 ${totalBits.toLocaleString()} bits · 护栏 ≥ 12,000 bits)</text>`;
    const entries = Object.entries(sb);
    const colors = ["#38bdf8", "#818cf8", "#34d399", "#fbbf24", "#22d3ee", "#a78bfa"];
    entries.forEach(([k, bits], idx) => {
      const y = 152 + idx * 22;
      const bw = (bits / 4500) * 320;
      svg += `<text x="122" y="${y + 12}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-secondary)">${k}</text>`;
      svg += `<rect x="130" y="${y + 2}" width="${bw.toFixed(1)}" height="12" rx="3" fill="${colors[idx % colors.length]}"/>`;
      svg += `<text x="${(138 + bw).toFixed(1)}" y="${y + 12}" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text)">${bits.toLocaleString()} b</text>`;
    });
    svg += `</svg>`;
    $("#ts-area-svg", panel).innerHTML = svg;

    // Right: R2R vs Boundary Timing Gauge (dynamic with VT & signoff margin!)
    const W2 = 540;
    const H2 = 300;
    const maxL = 55;
    const safeL = m.timing.l_max_safe;
    const actL = m.timing.logic_levels;
    const minL = m.timing.l_min_info ?? 16;
    const bloatR = m.timing.depth_bloat_ratio ?? +(actL / minL).toFixed(2);
    const gx = (l) => 28 + (Math.min(maxL, Math.max(0, l)) / maxL) * 470;
    let svg2 = `<svg viewBox="0 0 ${W2} ${H2}" xmlns="http://www.w3.org/2000/svg">`;
    svg2 += `<text x="20" y="22" font-size="12.5" font-weight="700" fill="var(--text)">逻辑深度与 R2R vs 全局 WNS 仪 (${m.timing.vt_tier} · ${m.timing.t_eff_ps.toFixed(0)}ps → ${safeL.toFixed(1)}L)</text>`;

    svg2 += `<rect x="28" y="64" width="${(gx(safeL) - 28).toFixed(1)}" height="28" rx="6" fill="var(--pass-bg)" stroke="var(--pass-bd)"/>`;
    svg2 += `<rect x="${gx(safeL).toFixed(1)}" y="64" width="${(gx(maxL) - gx(safeL)).toFixed(1)}" height="28" rx="6" fill="var(--cheat-bg)" stroke="var(--cheat-bd)"/>`;
    svg2 += `<text x="${((28 + gx(safeL)) / 2).toFixed(1)}" y="82" text-anchor="middle" font-size="11" font-weight="700" fill="var(--pass-fg)">安全区 ≤ ${safeL.toFixed(1)}L (${m.timing.t_eff_ps.toFixed(0)}ps)</text>`;
    svg2 += `<text x="${((gx(safeL) + gx(maxL)) / 2).toFixed(1)}" y="82" text-anchor="middle" font-size="11" font-weight="700" fill="var(--cheat-fg)">时序违例区 (>${safeL.toFixed(0)}L)</text>`;

    const minX = gx(minL);
    svg2 += `<line x1="${minX.toFixed(1)}" y1="46" x2="${minX.toFixed(1)}" y2="114" stroke="#38bdf8" stroke-width="2.2" stroke-dasharray="4,2"/>`;
    svg2 += `<circle cx="${minX.toFixed(1)}" cy="78" r="5" fill="#38bdf8" stroke="var(--surface)" stroke-width="1.5"/>`;
    svg2 += `<text x="${minX.toFixed(1)}" y="41" text-anchor="middle" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#38bdf8">L_min,info ${minL}L (${m.timing.t_min_phys_ss_ps != null ? `${m.timing.t_min_phys_ss_ps.toFixed(0)}ps` : "—"})</text>`;

    const ax = gx(actL);
    svg2 += `<line x1="${ax.toFixed(1)}" y1="48" x2="${ax.toFixed(1)}" y2="118" stroke="#f43f5e" stroke-width="3"/>`;
    svg2 += `<circle cx="${ax.toFixed(1)}" cy="78" r="6" fill="#f43f5e" stroke="var(--surface)" stroke-width="2"/>`;
    svg2 += `<text x="${(ax - 8).toFixed(1)}" y="134" text-anchor="end" font-size="11.5" font-family="ui-monospace,monospace" font-weight="700" fill="#f43f5e">85p 实测: ${actL}L vs ${minL}L (${bloatR.toFixed(2)}× 膨胀) · R2R ${m.timing.r2r_wns_ps ?? -100}ps</text>`;

    svg2 += `<line x1="${gx(safeL).toFixed(1)}" y1="48" x2="${gx(safeL).toFixed(1)}" y2="108" stroke="#10b981" stroke-width="2" stroke-dasharray="4,3"/>`;

    svg2 += `<rect x="24" y="160" width="234" height="114" rx="10" fill="var(--bg-subtle)" stroke="var(--border)"/>`;
    svg2 += `<text x="38" y="184" font-size="12" font-weight="700" fill="var(--opt-fg)">12-05 合法优化参照</text>`;
    svg2 += `<text x="38" y="206" font-size="11.5" fill="var(--text-secondary)">stream_map cells: <tspan font-family="ui-monospace,monospace" fill="var(--text)">121k → 48k (-60%)</tspan></text>`;
    svg2 += `<text x="38" y="226" font-size="11.5" fill="var(--text-secondary)">状态 FF 留存: <tspan font-family="ui-monospace,monospace" fill="var(--pass-fg)">13,148b ≥ 12,000b</tspan></text>`;
    svg2 += `<text x="38" y="246" font-size="11.5" fill="var(--text-secondary)">含竞争 η_RTL: <tspan font-family="ui-monospace,monospace" fill="var(--pass-fg)">49.0% → 81.6% (PASS)</tspan></text>`;
    svg2 += `<text x="38" y="264" font-size="10.5" fill="var(--text-muted)">48 seeds / 0 mismatch</text>`;

    svg2 += `<rect x="274" y="160" width="242" height="114" rx="10" fill="var(--bg-subtle)" stroke="var(--border)"/>`;
    svg2 += `<text x="288" y="184" font-size="12" font-weight="700" fill="var(--accent)">鲁一实测：R2R vs 边界拆分</text>`;
    svg2 += `<text x="288" y="206" font-size="11.5" fill="var(--text-secondary)">R2R 内部路径: <tspan font-family="ui-monospace,monospace" fill="var(--opt-fg)">WNS -100.0 ps</tspan></text>`;
    svg2 += `<text x="288" y="226" font-size="11.5" fill="var(--text-secondary)">全局 / 边界路径: <tspan font-family="ui-monospace,monospace" fill="var(--cheat-fg)">WNS -310.0 ps</tspan></text>`;
    svg2 += `<text x="288" y="246" font-size="11.5" fill="var(--text-secondary)">当前 ${m.timing.vt_tier} (${m.timing.effective_gate_delay_ps}ps): <tspan font-family="ui-monospace,monospace" fill="var(--pass-fg)">${m.timing.r2r_t_eff_ps.toFixed(0)}ps / ${m.timing.r2r_l_max_safe.toFixed(1)}L</tspan></text>`;
    svg2 += `<text x="288" y="264" font-size="10.5" fill="var(--text-muted)">扣300ps余量对照: ${m.timing.r2r_t_eff_with_margin_ps.toFixed(0)}ps / ${m.timing.r2r_l_max_with_margin.toFixed(1)}L</text>`;
    svg2 += `</svg>`;
    $("#ts-timing-svg", panel).innerHTML = svg2;
  }

  // ---- RVCore: Boundary IO Timing Budget Bar + Live RV Dispatch Calculator ----
  function renderRvVisual(panel, _m, _cfgMod) {
    const mode = state.rvIoMode;
    const rc = state.rvCalc;

    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>RVCore IO 边界时序悬崖 (-65ps → -692ps) &amp; 实时 DSAW 派发带宽计算器</h2>
          <p class="card-desc">切换 IO 约束对比时序窗口坍塌，并实时测算单线程 DSAW 派发是否能喂饱 DTE 256 B/T 端口</p>
        </div>
        <div class="segmented" id="rv-io-toggle">
          <button type="button" class="seg-btn ${mode === "relaxed" ? "active" : ""}" data-io="relaxed">IO 0.20 / SU 0.05 (-65ps)</button>
          <button type="button" class="seg-btn ${mode === "tight" ? "active" : ""}" data-io="tight">IO 0.50 / SU 0.10 (-692ps)</button>
        </div>
      </div>
      <div class="grid-2">
        <div class="svg-stage" id="rv-budget-svg"></div>
        <div class="control-panel" id="rv-calc-box"></div>
      </div>
    `;

    $$("#rv-io-toggle .seg-btn", panel).forEach((btn) => {
      btn.addEventListener("click", () => {
        state.rvIoMode = btn.dataset.io;
        renderRvVisual(panel, _m, _cfgMod);
      });
    });

    // Draw IO Budget SVG
    const ioPs = mode === "tight" ? 500 : 200;
    const suPs = mode === "tight" ? 100 : 50;
    const tEff = 1000 - ioPs - suPs;
    const wns = mode === "tight" ? -692.4 : -65.0;
    const lMax = tEff / 30.0;
    const W = 560;
    const H = 265;
    const bx = 24;
    const bw = 510;
    const scale = bw / 1000;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    svg += `<text x="${bx}" y="22" font-size="12.5" font-weight="700" fill="var(--text)">1000 ps 时钟周期分配：${mode === "tight" ? "严格 IO 边界悬崖" : "宽松 IO 边界参考"}</text>`;

    // Budget stacked bar
    const ioW = ioPs * scale;
    const suW = suPs * scale;
    const effW = tEff * scale;
    svg += `<rect x="${bx}" y="42" width="${ioW}" height="38" rx="5" fill="#f43f5e" opacity="0.86"/>`;
    svg += `<rect x="${bx + ioW + 2}" y="42" width="${suW}" height="38" rx="5" fill="#f59e0b" opacity="0.86"/>`;
    svg += `<rect x="${bx + ioW + suW + 4}" y="42" width="${effW - 4}" height="38" rx="5" fill="#10b981" opacity="0.86"/>`;

    svg += `<text x="${bx + ioW / 2}" y="65" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">IO ${ioPs}ps</text>`;
    svg += `<text x="${bx + ioW + suW / 2 + 2}" y="65" text-anchor="middle" font-size="10" font-weight="700" fill="#080d1a">SU ${suPs}</text>`;
    svg += `<text x="${bx + ioW + suW + effW / 2}" y="65" text-anchor="middle" font-size="11.5" font-weight="700" fill="#080d1a">T_eff = ${tEff} ps (${lMax.toFixed(1)}L)</text>`;

    // Actual path 36 levels (~1092ps) vs T_eff & T_min_phys
    const tMinPhys = _m.timing.t_min_phys_ss_ps ?? 546.1;
    const lMinInfo = _m.timing.l_min_info ?? 16;
    svg += `<text x="${bx}" y="114" font-size="11.5" font-weight="600" fill="var(--text-secondary)">实测 36 级关键路径 vs 物理下界 T_min,phys (${tMinPhys.toFixed(0)}ps @ ${lMinInfo}L) vs 可用 T_eff</text>`;
    const reqPs = tEff + Math.abs(wns);
    const reqBarW = Math.min(bw, (reqPs / 1200) * bw);
    const effBarW = (tEff / 1200) * bw;
    const physBarW = (tMinPhys / 1200) * bw;
    svg += `<rect x="${bx}" y="126" width="${bw}" height="24" rx="5" fill="var(--bg-subtle)" stroke="var(--border)"/>`;
    svg += `<rect x="${bx}" y="126" width="${reqBarW.toFixed(1)}" height="24" rx="5" fill="${wns < -300 ? "#f43f5e" : "#f59e0b"}" opacity="0.85"/>`;
    svg += `<line x1="${(bx + physBarW).toFixed(1)}" y1="118" x2="${(bx + physBarW).toFixed(1)}" y2="158" stroke="#38bdf8" stroke-width="2.2" stroke-dasharray="4,2"/>`;
    svg += `<text x="${(bx + physBarW + 5).toFixed(1)}" y="170" font-size="10.5" font-family="ui-monospace,monospace" font-weight="700" fill="#38bdf8">T_min,phys ${tMinPhys.toFixed(0)}ps (${tMinPhys > tEff ? "> T_eff 必违例!" : "< T_eff 可行"})</text>`;
    svg += `<line x1="${(bx + effBarW).toFixed(1)}" y1="118" x2="${(bx + effBarW).toFixed(1)}" y2="158" stroke="#10b981" stroke-width="2.5"/>`;
    svg += `<text x="${(bx + effBarW + 6).toFixed(1)}" y="142" font-size="11" font-family="ui-monospace,monospace" font-weight="700" fill="#fff">WNS = ${wns.toFixed(1)} ps</text>`;

    // Cliff callout
    svg += `<rect x="${bx}" y="180" width="${bw}" height="74" rx="10" fill="${mode === "tight" ? "var(--cheat-bg)" : "var(--pass-bg)"}" stroke="${mode === "tight" ? "var(--cheat-bd)" : "var(--pass-bd)"}"/>`;
    svg += `<text x="${bx + 14}" y="204" font-size="12" font-weight="700" fill="${mode === "tight" ? "var(--cheat-fg)" : "var(--pass-fg)"}">${mode === "tight" ? `物理下界 ${tMinPhys.toFixed(0)}ps > IO 剩余窗口 400ps → 不切边界必违例！` : "宽松 IO 边界：T_eff 保持 750ps (高于物理下界 ~546ps，可容 25 级)"}</text>`;
    svg += `<text x="${bx + 14}" y="226" font-size="11.5" fill="var(--text-secondary)">单核 ${fmtArea(_m.area.a_dc_um2)} (3 核 ${fmtArea(_m.area.breakdown?.all_instances_dc_um2 ?? _m.area.a_dc_um2 * 3)})，面积非主瓶颈；建议对边界接口做 Register Slicing。</text>`;
    svg += `<text x="${bx + 14}" y="244" font-size="11" font-family="ui-monospace,monospace" fill="var(--text-muted)">LVTR SRAM 组合参考 WNS: -93.2 ps · 36 级 vs L_min,info 16 级 (2.25× 膨胀)</text>`;
    svg += `</svg>`;
    $("#rv-budget-svg", panel).innerHTML = svg;

    // Right: Live RV Dispatch Calculator
    const renderCalc = () => {
      const cpw = rc.wbBypass ? 1.0 : 3.2;
      const totalCyc = rc.setupCycles + cpw * rc.nWrites;
      const bw = rc.packetBytes / totalCyc;
      const maxCyc = rc.packetBytes / 256.0;
      const saturated = bw >= 256.0;
      const pct = Math.min(100, (bw / 256.0) * 100);

      $("#rv-calc-box", panel).innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center">
          <strong style="font-size:13.5px">单线程 DSAW 派发带宽计算器</strong>
          <button type="button" class="btn btn-sm ${rc.wbBypass ? "btn-primary" : "btn-ghost"}" id="btn-rv-bypass">
            WB Bypass: ${rc.wbBypass ? "ON (1.0T/wr)" : "OFF (3.2T/wr)"}
          </button>
        </div>
        <div class="slider-row">
          <div class="slider-head"><span>Packet Bytes</span><span class="mono">${rc.packetBytes} B (${(rc.packetBytes / 1024).toFixed(1)} KB)</span></div>
          <input type="range" min="1024" max="16384" step="512" value="${rc.packetBytes}" id="rv-sl-pkt" />
        </div>
        <div class="slider-row">
          <div class="slider-head"><span>DSAW Writes (n_writes)</span><span class="mono">${rc.nWrites}</span></div>
          <input type="range" min="1" max="32" step="1" value="${rc.nWrites}" id="rv-sl-nwr" />
        </div>
        <div class="slider-row">
          <div class="slider-head"><span>Setup Overhead Cycles</span><span class="mono">${rc.setupCycles}T</span></div>
          <input type="range" min="1" max="12" step="1" value="${rc.setupCycles}" id="rv-sl-setup" />
        </div>
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">单包派发周期</div><div class="kv-val mono">${totalCyc.toFixed(1)} T <span style="font-size:11px;color:var(--text-muted)">(需 ≤ ${maxCyc.toFixed(0)}T)</span></div></div>
          <div class="kv-item"><div class="kv-label">派发带宽上限</div><div class="kv-val mono" style="color:${saturated ? "var(--pass-fg)" : "var(--cheat-fg)"}">${bw.toFixed(1)} B/T</div></div>
        </div>
        <div>
          <div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:4px">
            <span>相对 DTE 256 B/T 饱和度</span>
            <span class="mono" style="color:${saturated ? "var(--pass-fg)" : "var(--opt-fg)"}">${pct.toFixed(1)}% ${saturated ? "(可打满 DTE)" : "(RVCore 拖慢 DTE)"}</span>
          </div>
          <div style="height:10px;border-radius:999px;background:var(--surface-2);overflow:hidden">
            <div style="height:100%;width:${pct.toFixed(1)}%;background:${saturated ? "var(--pass-fg)" : "var(--cheat-fg)"}"></div>
          </div>
        </div>
      `;
      $("#btn-rv-bypass", panel).addEventListener("click", () => {
        rc.wbBypass = !rc.wbBypass;
        renderCalc();
      });
      $("#rv-sl-pkt", panel).addEventListener("input", (e) => { rc.packetBytes = Number(e.target.value); renderCalc(); });
      $("#rv-sl-nwr", panel).addEventListener("input", (e) => { rc.nWrites = Number(e.target.value); renderCalc(); });
      $("#rv-sl-setup", panel).addEventListener("input", (e) => { rc.setupCycles = Number(e.target.value); renderCalc(); });
    };
    renderCalc();
  }

  // ---- Cmem: 9R9W Multi-Port Scale Comparison (1RW 57.7k vs 9R9W 2PRF 519k vs FF 1.054 mm²) + 1 MiB Data SRAM ----
  function renderCmemVisual(panel, m) {
    const bd = m.area.breakdown || {};
    const dataSram = Number(bd.data_sram_lef_um2 ?? m.area.a_sram_lef_um2 ?? 1259456);
    const scaleFf = Number(bd.scale_ff_actual_um2 ?? 1053818.88);
    const scale1rw = Number(bd.scale_sram_1rw_ideal_um2 ?? 57671.68);
    const scaleMulti = Number(bd.scale_sram_multiport_um2 ?? bd.scale_sram_phys_um2 ?? 519045.12);
    const ratio1rw = Number(bd.scale_ff_over_sram_1rw_ratio ?? (scaleFf / Math.max(scale1rw, 1)));
    const ratioMulti = Number(bd.scale_ff_over_sram_multiport_ratio ?? bd.scale_ff_over_sram_ratio ?? (scaleFf / Math.max(scaleMulti, 1)));
    const rPorts = bd.scale_read_ports ?? 9;
    const wPorts = bd.scale_write_ports ?? 9;
    const repl = bd.scale_multibank_replication ?? 9;
    const portType = bd.scale_sram_port_type || "2PRF_ERW";

    panel.innerHTML = `
      <div class="card-header">
        <div>
          <h2>Cmem 32 KiB Scale 阵列三档对比：单口 1RW vs ${rPorts}R${wPorts}W 多口 2PRF vs 实测 FF</h2>
          <p class="card-desc">计入 ${rPorts}R${wPorts}W 并发端口约束后，FF 与多口 SRAM 的真实面积差距从 ${ratio1rw.toFixed(1)}× 收窄至 <strong>${ratioMulti.toFixed(2)}×</strong>（对照 1 MiB Data SRAM ${fmtArea(dataSram)}）</p>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          <span class="badge badge-PASS">${rPorts}R${wPorts}W 真实差距 ${ratioMulti.toFixed(2)}×</span>
          <span class="badge badge-INFO">忽略端口 1RW ${ratio1rw.toFixed(1)}×</span>
        </div>
      </div>
      <div class="svg-stage" id="cmem-compare-svg"></div>
    `;

    const W = 980;
    const H = 315;
    const maxUm2 = Math.max(dataSram, scaleFf, scaleMulti) * 1.18;
    const leftM = 278;
    const barMaxW = 540;
    const wOf = (v) => (v / maxUm2) * barMaxW;

    const bars = [
      {
        y: 26,
        label: "1 MiB Data SRAM (参考基准)",
        val: dataSram,
        color: "#38bdf8",
        tag: "64× 1024×138b · 1,024 KiB · 0.15 µm²/b",
        note: "1.26 mm²",
      },
      {
        y: 90,
        label: "32 KiB Scale FF 实测 (当前方案)",
        val: scaleFf,
        color: "#f43f5e",
        tag: `8× 1024×32b · 4.02 µm²/b (${ratioMulti.toFixed(2)}× 多口 / ${ratio1rw.toFixed(1)}× 1RW)`,
        note: fmtArea(scaleFf),
      },
      {
        y: 154,
        label: `32 KiB ${rPorts}R${wPorts}W 多Bank ${portType} 物理可行`,
        val: scaleMulti,
        color: "#f59e0b",
        tag: `${repl}× 复制支撑 9 路并发读 · 乐观多口下界 (${ratioMulti.toFixed(2)}× 差距)`,
        note: fmtArea(scaleMulti),
      },
      {
        y: 218,
        label: "32 KiB 单口 1RW 理论极限 (忽略 9R9W)",
        val: scale1rw,
        color: "#10b981",
        tag: `0.22 µm²/b · 未计入多口冲突 (${ratio1rw.toFixed(1)}× 不公平对比)`,
        note: fmtArea(scale1rw),
      },
    ];

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    bars.forEach((b) => {
      const bw = Math.max(10, wOf(b.val));
      svg += `<text x="${leftM - 14}" y="${b.y + 16}" text-anchor="end" font-size="12" font-weight="700" fill="var(--text)">${escHtml(b.label)}</text>`;
      svg += `<text x="${leftM - 14}" y="${b.y + 33}" text-anchor="end" font-size="10.2" font-family="ui-monospace,monospace" fill="var(--text-muted)">${escHtml(b.tag)}</text>`;
      svg += `<rect x="${leftM}" y="${b.y + 4}" width="${barMaxW}" height="28" rx="6" fill="var(--bg-subtle)" stroke="var(--border)"/>`;
      svg += `<rect x="${leftM}" y="${b.y + 4}" width="${bw.toFixed(1)}" height="28" rx="6" fill="${b.color}" opacity="0.88"/>`;
      svg += `<text x="${(leftM + bw + 10).toFixed(1)}" y="${b.y + 23}" font-size="12.5" font-family="ui-monospace,monospace" font-weight="700" fill="${b.color}">${escHtml(b.note)}</text>`;
    });

    svg += `<rect x="20" y="270" width="${W - 40}" height="32" rx="8" fill="var(--opt-bg)" stroke="var(--opt-bd)"/>`;
    svg += `<text x="34" y="290" font-size="11.5" font-weight="600" fill="var(--opt-fg)">结论：忽略端口拿 1RW (57.7k) 对比 FF (1.05 mm²) 存在 18.3× 假象；满足 ${rPorts}R${wPorts}W 需 ${repl}× ${portType} (${fmtArea(scaleMulti)})，真实差距 ${ratioMulti.toFixed(2)}×，先降端口再换 SRAM。</text>`;
    svg += `</svg>`;
    $("#cmem-compare-svg", panel).innerHTML = svg;
  }

  // -------------------------------------------------------------------------
  // TAB 3: GUARDRAIL & WHAT-IF SANDBOX (防作弊体检台)
  // -------------------------------------------------------------------------
  function renderGuardrailTab() {
    renderScenarioCards();
    initSandboxSelect();
    populateSandboxForm(state.sandboxModule);
    runSandboxCheck();
  }

  function renderScenarioCards() {
    const order = state.metadata?.scenario_order || Object.keys(state.scenarios);
    const container = $("#guardrail-scenario-cards");
    container.innerHTML = order
      .map((sid) => {
        const s = state.scenarios[sid];
        if (!s) return "";
        return `
          <article class="scenario-card">
            <div class="scenario-top">
              <div>
                <h3 class="scenario-title">${escHtml(s.name)}</h3>
                <div class="mono" style="font-size:11.5px;color:var(--text-muted);margin-top:2px">${escHtml(s.scenario_id)} · Target: <strong>${escHtml(s.target_module)}</strong></div>
              </div>
              ${statusBadge(s.status)}
            </div>
            <p class="scenario-desc">${escHtml(s.description)}</p>
            <div class="scenario-metrics">
              <div class="sm-cell">
                <span>Area Δ</span>
                <strong class="mono">${fmtSigned(s.area_delta_pct, "%", 1)}</strong>
              </div>
              <div class="sm-cell">
                <span>η_total</span>
                <strong class="mono">${fmtPct(s.eta_total_before)} → ${fmtPct(s.eta_total_after)}</strong>
              </div>
              <div class="sm-cell">
                <span>η_RTL</span>
                <strong class="mono">${fmtPct(s.eta_rtl_before)} → ${fmtPct(s.eta_rtl_after)}</strong>
              </div>
            </div>
            <button type="button" class="btn btn-ghost btn-sm" data-load-scenario="${escHtml(sid)}">载入体检台复现 →</button>
          </article>
        `;
      })
      .join("");

    $$("[data-load-scenario]", container).forEach((btn) => {
      btn.addEventListener("click", () => loadScenarioIntoSandbox(btn.dataset.loadScenario));
    });
  }

  function initSandboxSelect() {
    const sel = $("#sb-module");
    const mods = getOrderedModules();
    sel.innerHTML = mods
      .map((m) => `<option value="${escHtml(m.module_id)}">${escHtml(m.module_id)} — ${escHtml(m.name)}</option>`)
      .join("");
    sel.value = state.sandboxModule;
  }

  function populateSandboxForm(moduleId, overrides = null) {
    state.sandboxModule = moduleId;
    $("#sb-module").value = moduleId;
    const modCfg = state.config.modules[moduleId];
    const baseEval = state.report.modules[moduleId];

    $("#sb-area").value = overrides?.dc_area_um2 ?? modCfg.actuals.dc_area_um2;
    $("#sb-wns").value = overrides?.wns_ps !== undefined ? (overrides.wns_ps ?? "") : (modCfg.actuals.wns_ps ?? "");
    $("#sb-levels").value = overrides?.logic_levels !== undefined ? (overrides.logic_levels ?? "") : (modCfg.actuals.logic_levels ?? "");
    $("#sb-vt").value = overrides?.vt_tier ?? modCfg.actuals.vt_tier ?? "SVT";
    $("#sb-margin").value = String(overrides?.use_signoff_margin ?? modCfg.actuals.use_signoff_margin ?? false);
    const sbUlvtWarn = $("#sb-ulvt-warning");
    if (sbUlvtWarn) sbUlvtWarn.hidden = $("#sb-vt").value !== "ULVT";

    $("#sb-baseline-hint").textContent = `Baseline A_DC=${fmtArea(baseEval.area.a_dc_um2)} · A_arch=${fmtArea(baseEval.area.a_arch_um2)}`;

    const invBox = $("#sb-module-invariants");
    if (moduleId === "DTE") {
      const inD = overrides?.in_buf_depth ?? modCfg.spec.in_buf_depth;
      const outD = overrides?.out_buf_depth ?? modCfg.spec.out_buf_depth;
      const st = overrides?.payload_storage_type ?? modCfg.spec.payload_storage_type;
      invBox.innerHTML = `
        <div class="invariant-box-title">DTE 微架构不变量覆写 (Optional Spec Overrides)</div>
        <div class="form-grid-3">
          <div class="form-row">
            <label for="sb-dte-in">InCh Buffer Depth (≥24)</label>
            <input id="sb-dte-in" type="number" min="1" step="1" class="input mono" value="${inD}" />
          </div>
          <div class="form-row">
            <label for="sb-dte-out">OutCh Buffer Depth (≥32/33)</label>
            <input id="sb-dte-out" type="number" min="1" step="1" class="input mono" value="${outD}" />
          </div>
          <div class="form-row">
            <label for="sb-dte-storage">Payload Storage</label>
            <select id="sb-dte-storage" class="input">
              <option value="ff_gated_32" ${st === "ff_gated_32" ? "selected" : ""}>ff_gated_32 (1.08 µm²/b)</option>
              <option value="ff_ungated_32" ${st === "ff_ungated_32" ? "selected" : ""}>ff_ungated_32 (1.42 µm²/b)</option>
              <option value="sram" ${st === "sram" ? "selected" : ""}>sram (0.22 µm²/b)</option>
            </select>
          </div>
        </div>
      `;
    } else if (moduleId === "TS") {
      const baseBits = Object.values(modCfg.spec.state_breakdown_bits || {}).reduce((s, v) => s + v, 0);
      const ffBits = overrides?.state_ff_bits ?? baseBits;
      const sameCont = overrides?.same_cycle_contention ?? (modCfg.spec.same_cycle_contention !== false);
      invBox.innerHTML = `
        <div class="invariant-box-title">TS 状态与同拍并发竞争不变量 (State FF ≥ 12,000 bits)</div>
        <div class="form-grid-2">
          <div class="form-row">
            <label for="sb-ts-ff">State FF Bits (spec.state_ff_bits)</label>
            <input id="sb-ts-ff" type="number" min="0" step="100" class="input mono" value="${ffBits}" />
          </div>
          <div class="form-row">
            <label for="sb-ts-cont">同拍并发竞争 (16流×4口+6ACK)</label>
            <select id="sb-ts-cont" class="input">
              <option value="true" ${sameCont ? "selected" : ""}>开启 (A_arch = 57.8k µm²)</option>
              <option value="false" ${!sameCont ? "selected" : ""}>关闭 (退化 41.3k µm²)</option>
            </select>
          </div>
        </div>
      `;
    } else if (moduleId === "RVCore") {
      const wb = overrides?.wb_bypass ?? modCfg.spec.wb_bypass;
      invBox.innerHTML = `
        <div class="invariant-box-title">RVCore 参数覆写</div>
        <div class="form-row">
          <label for="sb-rv-wb">WB Bypass</label>
          <select id="sb-rv-wb" class="input">
            <option value="false" ${!wb ? "selected" : ""}>Disabled (3.2T / write)</option>
            <option value="true" ${wb ? "selected" : ""}>Enabled (1.0T / write)</option>
          </select>
        </div>
      `;
    } else {
      invBox.innerHTML = `
        <div class="invariant-box-title">模块不变量说明</div>
        <div class="hint-text">${escHtml(modCfg.guardrails?.description || "检查 Tier-1 A_arch 防作弊壁垒与时序门禁。")}</div>
      `;
    }
  }

  function loadScenarioIntoSandbox(scenarioId) {
    const rawSc = state.config.scenarios[scenarioId];
    if (!rawSc) return;
    populateSandboxForm(rawSc.target_module, rawSc.overrides || {});
    // Keep channel_buf_depths if present on scenario
    $("#sandbox-form").dataset.extraOverrides = JSON.stringify(rawSc.overrides?.channel_buf_depths ? { channel_buf_depths: rawSc.overrides.channel_buf_depths } : {});
    runSandboxCheck();
    $("#sandbox-result-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function runSandboxCheck() {
    const moduleId = $("#sb-module").value;
    const areaVal = $("#sb-area").value.trim();
    const wnsVal = $("#sb-wns").value.trim();
    const lvlVal = $("#sb-levels").value.trim();

    const specOverrides = {};
    try {
      const extra = JSON.parse($("#sandbox-form").dataset.extraOverrides || "{}");
      Object.assign(specOverrides, extra);
    } catch (_e) { /* ignore */ }

    if (moduleId === "DTE") {
      specOverrides.in_buf_depth = Number($("#sb-dte-in").value);
      specOverrides.out_buf_depth = Number($("#sb-dte-out").value);
      specOverrides.pbuf_storage = $("#sb-dte-storage").value;
    } else if (moduleId === "TS") {
      specOverrides.state_ff_bits = Number($("#sb-ts-ff").value);
      specOverrides.same_cycle_contention = $("#sb-ts-cont").value === "true";
    } else if (moduleId === "RVCore") {
      specOverrides.wb_bypass = $("#sb-rv-wb").value === "true";
    }

    const actualsOverrides = {
      vt_tier: $("#sb-vt").value,
      use_signoff_margin: $("#sb-margin").value === "true",
    };

    const payload = {
      module: moduleId,
      area_um2: areaVal === "" ? null : Number(areaVal),
      wns_ps: wnsVal === "" ? null : Number(wnsVal),
      logic_levels: lvlVal === "" ? null : Number(lvlVal),
      spec_overrides: Object.keys(specOverrides).length ? specOverrides : null,
      actuals_overrides: actualsOverrides,
      guardrail_overrides: null,
    };

    const body = $("#sandbox-result-body");
    try {
      const data = await apiEvaluateCandidate(payload);
      state.sandboxResult = data;
      renderSandboxResult(data);
    } catch (err) {
      body.innerHTML = `<div class="alert-banner">评估失败：${escHtml(err.message)}</div>`;
    }
  }

  function renderSandboxResult(data) {
    const { baseline, candidate, delta } = data;
    const st = candidate.guardrail.status;
    const rtlAfterPct = candidate.area.eta_rtl * 100;
    const rtlBeforePct = baseline.area.eta_rtl * 100;
    const totAfterPct = candidate.area.eta_total * 100;
    const totBeforePct = baseline.area.eta_total * 100;

    // Mini SVG before/after efficiency bar
    const maxX = Math.max(120, Math.ceil(Math.max(rtlAfterPct, rtlBeforePct) / 20) * 20);
    const xP = (v) => 96 + (Math.min(maxX, Math.max(0, v)) / maxX) * 350;
    const wallX = xP(100);
    const barSvg = `
      <svg viewBox="0 0 490 102" xmlns="http://www.w3.org/2000/svg" style="margin-bottom:12px">
        <rect x="${wallX}" y="12" width="${xP(maxX) - wallX}" height="64" fill="var(--danger-zone)"/>
        <line x1="${wallX}" y1="10" x2="${wallX}" y2="82" stroke="#f43f5e" stroke-width="2" stroke-dasharray="4,3"/>
        <text x="${wallX}" y="96" text-anchor="middle" font-size="10" font-family="ui-monospace,monospace" font-weight="700" fill="#f43f5e">100% Anti-Cheat Wall</text>

        <text x="86" y="34" text-anchor="end" font-size="11.5" font-weight="600" fill="var(--text-secondary)">Baseline</text>
        <rect x="96" y="20" width="${Math.max(3, xP(totBeforePct) - 96)}" height="12" rx="3" fill="#3b82f6" opacity="0.5"/>
        <circle cx="${xP(rtlBeforePct)}" cy="26" r="5" fill="var(--text-secondary)"/>
        <text x="${xP(rtlBeforePct) + 9}" y="30" font-size="10.5" font-family="ui-monospace,monospace" fill="var(--text-secondary)">η_RTL ${rtlBeforePct.toFixed(1)}%</text>

        <text x="86" y="64" text-anchor="end" font-size="11.5" font-weight="700" fill="var(--text)">Candidate</text>
        <rect x="96" y="50" width="${Math.max(3, xP(totAfterPct) - 96)}" height="14" rx="3" fill="${st === "CHEAT_ALERT" ? "#f43f5e" : "#10b981"}"/>
        <circle cx="${xP(rtlAfterPct)}" cy="57" r="5.5" fill="${rtlAfterPct > 100 ? "#f43f5e" : "var(--accent)"}" stroke="var(--surface)" stroke-width="1.5"/>
        <text x="${xP(rtlAfterPct) + 9}" y="61" font-size="11" font-family="ui-monospace,monospace" font-weight="700" fill="${rtlAfterPct > 100 ? "#f43f5e" : "var(--accent)"}">η_RTL ${rtlAfterPct.toFixed(1)}%</text>
      </svg>
    `;

    $("#sandbox-result-body").innerHTML = `
      <div class="verdict-banner v-${escHtml(st)}">
        <div>
          <div style="font-size:12px;opacity:0.8">Guardrail Verdict · ${escHtml(candidate.module_id)}</div>
          <div style="font-size:17px;font-weight:700;margin-top:2px">${escHtml(statusLabelZh(st))} (${candidate.guardrail.is_legal ? "LEGAL" : "ILLEGAL"})</div>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          ${statusBadge(delta.status_before)} → ${statusBadge(delta.status_after)}
        </div>
      </div>

      <div class="delta-strip">
        <div class="delta-card">
          <div class="d-lbl">DC 面积 (A_DC)</div>
          <div class="d-val mono">${fmtArea(candidate.area.a_dc_um2)}</div>
          <div class="d-sub mono">${fmtSigned(delta.area_pct, "%", 1)} (${fmtSigned(delta.area_um2 / 1e3, "k µm²", 1)})</div>
        </div>
        <div class="delta-card">
          <div class="d-lbl">Tier-1 下界 (A_arch)</div>
          <div class="d-val mono">${fmtArea(candidate.area.a_arch_um2)}</div>
          <div class="d-sub mono">Δ ${fmtSigned(delta.a_arch_um2 / 1e3, "k µm²", 1)}</div>
        </div>
        <div class="delta-card">
          <div class="d-lbl">η_RTL (MFU)</div>
          <div class="d-val mono" style="color:${candidate.area.eta_rtl > 1 ? "var(--cheat-fg)" : "var(--accent)"}">${fmtPct(candidate.area.eta_rtl)}</div>
          <div class="d-sub mono">${fmtSigned(delta.eta_rtl * 100, "%", 1)}</div>
        </div>
        <div class="delta-card">
          <div class="d-lbl">η_total (物理效率)</div>
          <div class="d-val mono">${fmtPct(candidate.area.eta_total)}</div>
          <div class="d-sub mono">${fmtSigned(delta.eta_total * 100, "%", 1)}</div>
        </div>
      </div>

      ${barSvg}

      <div style="font-size:13px">
        <strong>护栏核查清单 (Invariant Checklist)：</strong>
        <div class="hint-text" style="margin-top:4px">时序包络：<code>${escHtml(candidate.timing.vt_tier)}</code> (${candidate.timing.effective_gate_delay_ps}ps/L) · T_eff = <strong class="mono">${candidate.timing.t_eff_ps.toFixed(0)} ps</strong> · L_max = <strong class="mono">${candidate.timing.l_max_safe.toFixed(1)} L</strong>${candidate.timing.t_min_phys_ss_ps != null ? ` · T_min,phys = <strong class="mono">${candidate.timing.t_min_phys_ss_ps.toFixed(1)} ps SS</strong> (${candidate.timing.l_min_info}L${candidate.timing.depth_bloat_ratio ? `, ${candidate.timing.depth_bloat_ratio.toFixed(2)}×膨胀` : ""})` : ""}</div>
        <ul class="flag-list">
          ${candidate.guardrail.reasons.map((r) => `<li style="color:${st === "CHEAT_ALERT" ? "var(--cheat-fg)" : "var(--text)"}">${escHtml(r)}</li>`).join("")}
          ${(candidate.guardrail.warnings || []).map((w) => `<li style="color:var(--opt-fg)">⚠ ${escHtml(w)}</li>`).join("")}
        </ul>
      </div>

      <details class="calc-drawer" style="margin-top:14px;border:1px solid var(--border);border-radius:10px">
        <summary class="calc-drawer-summary" style="padding:10px 14px">
          <span class="calc-drawer-title" style="font-size:13px">📐 点开看候选方案的白话计算拆解</span>
          <span class="calc-toggle-pill">展开 / 收起</span>
        </summary>
        <div class="calc-drawer-body" style="padding:0 14px 14px">
          ${renderCalculationsHtml(candidate.calculations || [])}
        </div>
      </details>
    `;
  }

  // -------------------------------------------------------------------------
  // TAB 4: CUSTOM MODULE BUILDER (自定义模块)
  // -------------------------------------------------------------------------
  const CUSTOM_TEMPLATES = {
    control: {
      module_id: "CreditArb",
      name: "Credit Arbiter & Queue (Generic Control)",
      instance_name: "u_credit_arb",
      archetype: "generic",
      spec: {
        sram_macros: [],
        ff_bits: 16384,
        comb_cells_phys: 28000,
        comb_cells_arch: 45000,
        datapath_phys_um2: 0,
        datapath_arch_um2: 0,
      },
      actuals: {
        dc_area_um2: 42000.0,
        wns_ps: -45.0,
        logic_levels: 19,
        io_delay_ps: 0.0,
        su_delay_ps: 300.0,
        corner: "ss_cold",
      },
      guardrails: {
        min_ff_bits: 12000,
      },
    },
    compute: {
      module_id: "SFULite",
      name: "SFU-Lite Accelerator (Generic Compute)",
      instance_name: "u_sfu_lite",
      archetype: "generic",
      spec: {
        sram_macros: [
          { name: "SFU_LUT_512x64b", count: 4, depth: 512, width_data: 64, area_um2: 5000.0 },
        ],
        ff_bits: 8192,
        comb_cells_phys: 20000,
        comb_cells_arch: 30000,
        datapath_phys_um2: 15000.0,
        datapath_arch_um2: 20000.0,
        peak_ops_per_cycle: 64.0,
        mem_bw_bytes_per_cycle: 128.0,
      },
      actuals: {
        dc_area_um2: 80000.0,
        wns_ps: -40.0,
        logic_levels: 20,
        corner: "ss_cold",
      },
      guardrails: {
        min_ff_bits: 4096,
        min_sram_bytes: 16384,
      },
    },
    dma: {
      module_id: "MiniDMA",
      name: "2-Ch 128B/T SRAM-Buffered DMA",
      instance_name: "u_mini_dma",
      archetype: "dma",
      spec: {
        num_inch: 2,
        num_outch: 2,
        beat_bytes: 128,
        payload_storage_type: "sram",
        in_buf_depth: 28,
        out_buf_depth: 33,
        inch_taskq_depth: 4,
        wostd_depth: 32,
        tx_credit_per_vc: 16,
        mmem_rd_lat: 30,
        mmem_wr_lat: 30,
        cmem_wr_lat: 10,
        inch_base_lat: 23,
        n_rv_writes_min: 1,
        ctrl_ff_bits: 24000,
        xbar_ctrl_phys_um2: 38000.0,
        xbar_ctrl_arch_um2: 46000.0,
        sram_macros: [],
      },
      actuals: {
        dc_area_um2: 125000.0,
        wns_ps: -20.0,
        logic_levels: 18,
        corner: "ss_cold",
      },
      guardrails: {
        require_inch_latency_hiding: true,
        require_outch_latency_hiding: true,
      },
    },
  };

  function initCustomBuilder() {
    loadCustomTemplate("compute");
    $$("[data-template]").forEach((btn) => {
      btn.addEventListener("click", () => loadCustomTemplate(btn.dataset.template));
    });
    $("#btn-format-json").addEventListener("click", () => {
      try {
        const parsed = JSON.parse($("#custom-json-editor").value);
        $("#custom-json-editor").value = JSON.stringify(parsed, null, 2);
        updateJsonStatus(true, "Valid JSON (formatted)");
      } catch (err) {
        updateJsonStatus(false, `Syntax error: ${err.message}`);
      }
    });
    $("#custom-json-editor").addEventListener("input", () => {
      try {
        JSON.parse($("#custom-json-editor").value);
        updateJsonStatus(true, "Valid JSON");
      } catch (err) {
        updateJsonStatus(false, `Syntax error: ${err.message}`);
      }
    });
    $("#btn-eval-custom").addEventListener("click", runCustomModuleEval);
  }

  function updateJsonStatus(ok, msg) {
    const el = $("#custom-json-status");
    el.className = `json-status ${ok ? "ok" : "err"}`;
    el.textContent = msg;
  }

  function loadCustomTemplate(key) {
    const tpl = CUSTOM_TEMPLATES[key];
    if (!tpl) return;
    $("#custom-json-editor").value = JSON.stringify(tpl, null, 2);
    updateJsonStatus(true, `Loaded template: ${key}`);
    runCustomModuleEval();
  }

  async function runCustomModuleEval() {
    const out = $("#custom-result-body");
    let parsed;
    try {
      parsed = JSON.parse($("#custom-json-editor").value);
      updateJsonStatus(true, "Valid JSON");
    } catch (err) {
      updateJsonStatus(false, `Syntax error: ${err.message}`);
      out.innerHTML = `<div class="alert-banner">JSON 解析失败：${escHtml(err.message)}</div>`;
      return;
    }
    try {
      const res = await apiCustomModule(parsed);
      const ev = res.evaluation;
      const a = ev.area;
      const t = ev.timing;
      const g = ev.guardrail;
      out.innerHTML = `
        <div class="verdict-banner v-${escHtml(g.status)}">
          <div>
            <div style="font-size:12px;opacity:0.8">${escHtml(ev.name)} (<code>${escHtml(ev.archetype)}</code>)</div>
            <div style="font-size:16px;font-weight:700;margin-top:2px">${escHtml(statusLabelZh(g.status))}</div>
          </div>
          ${statusBadge(g.status)}
        </div>
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">Tier-0 A_phys</div><div class="kv-val mono">${fmtArea(a.a_phys_um2)}</div></div>
          <div class="kv-item"><div class="kv-label">Tier-1 A_arch</div><div class="kv-val mono">${fmtArea(a.a_arch_um2)}</div></div>
          <div class="kv-item"><div class="kv-label">Tier-2 A_DC</div><div class="kv-val mono">${fmtArea(a.a_dc_um2)}</div></div>
          <div class="kv-item"><div class="kv-label">Tier-3 A_FP_bound</div><div class="kv-val mono">${fmtArea(a.a_fp_bound_um2)}</div></div>
          <div class="kv-item"><div class="kv-label">η_arch / η_RTL / η_total</div><div class="kv-val mono" style="font-size:14px">${fmtPct(a.eta_arch)} / ${fmtPct(a.eta_rtl)} / ${fmtPct(a.eta_total)}</div></div>
          <div class="kv-item"><div class="kv-label">Timing (T_eff / L_max / f_max)</div><div class="kv-val mono" style="font-size:14px">${t.t_eff_ps}ps / ${t.l_max_safe}L / ${t.f_max_ghz ?? "—"} GHz</div></div>
        </div>
        <div class="kv-item" style="margin-top:10px">
          <div class="kv-label">Throughput / Ridge Summary</div>
          <div style="margin-top:4px;font-size:13px">${escHtml(ev.throughput.summary)}</div>
        </div>
        <div style="margin-top:12px;font-size:13px">
          <strong>护栏明细：</strong>
          <ul class="flag-list">
            ${g.reasons.map((r) => `<li>${escHtml(r)}</li>`).join("")}
            ${(g.warnings || []).map((w) => `<li style="color:var(--opt-fg)">⚠ ${escHtml(w)}</li>`).join("")}
          </ul>
        </div>
        <details class="calc-drawer" style="margin-top:14px;border:1px solid var(--border);border-radius:10px">
          <summary class="calc-drawer-summary" style="padding:10px 14px">
            <span class="calc-drawer-title" style="font-size:13px">📐 点开看自定义模块白话计算拆解</span>
            <span class="calc-toggle-pill">展开 / 收起</span>
          </summary>
          <div class="calc-drawer-body" style="padding:0 14px 14px">
            ${renderCalculationsHtml(ev.calculations || [])}
          </div>
        </details>
      `;
    } catch (err) {
      out.innerHTML = `<div class="alert-banner">评估失败：${escHtml(err.message)}</div>`;
    }
  }

  // -------------------------------------------------------------------------
  // TAB 5: 12nm TECH CONSTANTS (工艺基元)
  // -------------------------------------------------------------------------
  const TECH_CATALOG = [
    {
      group: "SRAM 面积密度基元 (µm² / bit)",
      items: [
        ["a_sram_large", "µm²/bit", "大容量单口 SRAM Macro (如 Mmem 4096×137b)"],
        ["a_sram_phys_floor", "µm²/bit", "TSMC 12nm SRAM 理想物理下界 (去除 ECC/外围开销)"],
        ["a_sram_med", "µm²/bit", "中容量 SRAM Macro (如 Cmem 1024×138b / VU VRF)"],
        ["a_sram_sm64k", "µm²/bit", "64KB 级 ShareMem SRAM 密度参考"],
        ["a_sram_small", "µm²/bit", "小容量高频 SRAM (如 256×39b ITCM)"],
        ["a_sram_dte_pbuf", "µm²/bit", "DTE Payload Buffer 替换为紧凑 SRAM 的校准密度"],
        ["a_sram_tcm_merged", "µm²/bit", "RVCore ITCM/DTCM 合并后物理密度下界"],
      ],
    },
    {
      group: "FF / FIFO / 组合逻辑面积基元 (µm²)",
      items: [
        ["a_ff_gated", "µm²/bit", "带时钟门控标准寄存器位面积 (98.8% CG 校准)"],
        ["a_ff_compact", "µm²/bit", "紧凑型寄存器位物理下界"],
        ["a_fifo32_gated", "µm²/bit", "32-entry 门控 FF FIFO 含读写多路树实测密度"],
        ["a_fifo32_ungated", "µm²/bit", "32-entry 无门控 FF FIFO 密度"],
        ["a_ff1024_array", "µm²/bit", "1024-deep FF 阵列实测密度 (Cmem Scale 实证)"],
        ["a_ff1024_arch", "µm²/bit", "1024-deep FF 阵列微架构下界密度"],
        ["a_comb", "µm²/cell", "12nm 标准单元平均组合逻辑门面积"],
      ],
    },
    {
      group: "时序窗口与工艺角缩放 (ps / ratio)",
      items: [
        ["clk_period_ps", "ps", "目标主频 1 GHz 对应时钟周期"],
        ["signoff_su_ps", "ps", "默认 Signoff Setup + Clock Uncertainty 预算"],
        ["r2r_signoff_margin_ps", "ps", "可选 R2R 寄存器间 Signoff 余量对照值（默认不扣，纯 1000ps；开启则按 700ps 算）"],
        ["signoff_io_ps", "ps", "严格边界 IO Delay 参考预算"],
        ["ss_gate_delay_ps", "ps/level", "SS_cold 工艺角单级逻辑门平均延迟 (用于估算 L_max)"],
        ["t_clkq_setup_ss_ps", "ps", "SS_cold 下触发器 clk-to-q + setup 固定时序开销"],
        ["t_clkq_setup_tt_ps", "ps", "TT 下触发器 clk-to-q + setup 固定时序开销"],
        ["t_fo4_tt_ps", "ps/level", "TT 下标准 FO4 单级门延迟 (17.5 × 1.71 ≈ 30 ps SS)"],
        ["t_wire_ps_per_mm_ss", "ps/mm", "SS_cold 下块内单位跨度互连 RC 延迟 (按 √A_arch 估算)"],
        ["t_wire_ps_per_mm_tt", "ps/mm", "TT 下块内单位跨度互连 RC 延迟"],
        ["sram_access_floor_ss_ps", "ps", "SS_cold 下单拍未隔离 SRAM 宏读访问物理下界"],
        ["sram_access_floor_tt_ps", "ps", "TT 下单拍未隔离 SRAM 宏读访问物理下界"],
        ["corner_tmin_ss_over_tt", "×", "28 模块 9T 实测 TT → SS_cold 关键路径延迟缩放倍数"],
        ["corner_area_ss_over_tt", "×", "28 模块 9T 实测 TT → SS_cold 综合面积缩放倍数"],
      ],
    },
    {
      group: "Floorplan 分层 PR 与工程红线锚点",
      items: [
        ["fp_inflation", "×", "旧版 DC 综合面积到 Floorplan 面积的统一经验膨胀下界"],
        ["sram_lef_fill_max", "ratio", "单 tile 内 SRAM LEF Macro 最大可布放填充率"],
        ["pr_util_sram_regular", "ratio", "常规 SRAM 宏后端 PR 利用率折算（/0.70 = 1.43×）"],
        ["pr_util_sram_strip", "ratio", "浅窄条状 SRAM 宏（如 VU/RVCore）后端 PR 利用率折算（/0.60 = 1.67×）"],
        ["pr_util_logic_ff", "ratio", "标准单元逻辑 + FF + Buffer Tree 后端 PR 利用率折算（/0.55 = 1.82×）"],
        ["fanout_buffer_tree_threshold", "fanout", "后端单级驱动推荐 < 24；扇出超过该阈值将插入多级 Buffer 树引发面积膨胀"],
        ["ulvt_policy", "policy", "12-10 周会工艺策略：ULVT 禁用（FORBIDDEN），仅作理论极限参考"],
        ["dte_power_anchor_mw", "mW", "DTE 85p 实测功耗锚点 (93.54mW 动态 + 0.096mW 静态)"],
      ],
    },
  ];

  function renderTechTab(filter = "") {
    const tech = state.config.tech_lib;
    const policyCard = $("#tech-policy-strip");
    if (policyCard) {
      policyCard.innerHTML = renderPolicyStripHtml(false);
    }
    const q = filter.trim().toLowerCase();
    const container = $("#tech-tables-container");
    const groupsHtml = TECH_CATALOG.map((g) => {
      const matched = g.items.filter(
        ([k, unit, desc]) =>
          !q ||
          k.toLowerCase().includes(q) ||
          desc.toLowerCase().includes(q) ||
          g.group.toLowerCase().includes(q) ||
          unit.toLowerCase().includes(q)
      );
      if (!matched.length) return "";
      return `
        <div class="tech-group">
          <h3>${escHtml(g.group)}</h3>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th style="width:240px">Parameter Key</th>
                  <th class="num" style="width:130px">Value</th>
                  <th style="width:110px">Unit</th>
                  <th>Engineering Calibration Meaning</th>
                </tr>
              </thead>
              <tbody>
                ${matched
                  .map(
                    ([k, unit, desc]) => `
                    <tr>
                      <td><code>${escHtml(k)}</code></td>
                      <td class="num"><strong>${tech[k] != null ? escHtml(String(tech[k])) : "—"}</strong></td>
                      <td class="mono" style="color:var(--text-muted)">${escHtml(unit)}</td>
                      <td style="white-space:normal;color:var(--text-secondary)">${escHtml(desc)}</td>
                    </tr>
                  `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    }).join("");
    container.innerHTML = groupsHtml || `<p class="card-desc">无匹配的工艺参数。</p>`;

    const vtMap = tech.vt_tiers || {};
    const vtEntries = Object.entries(vtMap);
    const vtBox = $("#tech-vt-tiers");
    if (vtBox && vtEntries.length) {
      vtBox.innerHTML = `
        <div class="tech-group">
          <h3>VT 工艺阈值档位表 (VT Tiers: SVT / LVT / ULVT)</h3>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th style="width:140px">VT Tier</th>
                  <th class="num" style="width:150px">Gate Delay SS (ps/L)</th>
                  <th class="num" style="width:150px">Gate Delay TT (ps/L)</th>
                  <th class="num" style="width:130px">Area Scale</th>
                  <th>Engineering Note</th>
                </tr>
              </thead>
              <tbody>
                ${vtEntries
                  .map(
                    ([k, v]) => `
                    <tr>
                      <td><span class="vt-pill">${escHtml(k)}</span></td>
                      <td class="num"><strong>${escHtml(String(v.gate_delay_ps))} ps</strong></td>
                      <td class="num">${v.gate_delay_tt_ps != null ? `${escHtml(String(v.gate_delay_tt_ps))} ps` : "—"}</td>
                      <td class="num">${escHtml(String(v.area_scale))}×</td>
                      <td style="white-space:normal;color:var(--text-secondary)">${escHtml(v.note || "")}</td>
                    </tr>
                  `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    }

    $("#tech-sources-list").innerHTML = (state.config.calibration_sources || [])
      .map((s) => `<li>${escHtml(s)}</li>`)
      .join("");
  }

  // -------------------------------------------------------------------------
  // Theme Toggle & Event Wiring
  // -------------------------------------------------------------------------
  function initTheme() {
    const saved = localStorage.getItem("bachcore_theme") || "dark";
    applyTheme(saved);
    $("#btn-theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
      localStorage.setItem("bachcore_theme", next);
    });
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    $("#theme-icon").textContent = theme === "dark" ? "☀" : "☾";
    $("#theme-label").textContent = theme === "dark" ? "Light" : "Dark";
  }

  function wireGlobalEvents() {
    $$(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTab(btn.dataset.tab);
        if (btn.dataset.tab === "deepdive") renderDeepDive();
      });
    });

    $$("#ladder-mode-toggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ladderMode = btn.dataset.mode;
        $$("#ladder-mode-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderAreaLadderChart();
      });
    });

    $("#btn-export-md").addEventListener("click", exportMarkdown);
    $("#btn-export-svg").addEventListener("click", exportSvg);

    $("#sb-module").addEventListener("change", (e) => {
      $("#sandbox-form").dataset.extraOverrides = "{}";
      populateSandboxForm(e.target.value);
      runSandboxCheck();
    });
    $("#sb-vt").addEventListener("change", (e) => {
      const warn = $("#sb-ulvt-warning");
      if (warn) warn.hidden = e.target.value !== "ULVT";
    });
    $("#btn-sandbox-reset").addEventListener("click", () => {
      $("#sandbox-form").dataset.extraOverrides = "{}";
      populateSandboxForm($("#sb-module").value);
      runSandboxCheck();
    });
    $("#sandbox-form").addEventListener("submit", (e) => {
      e.preventDefault();
      runSandboxCheck();
    });

    $("#tech-search").addEventListener("input", (e) => renderTechTab(e.target.value));
  }

  // -------------------------------------------------------------------------
  // App Init
  // -------------------------------------------------------------------------
  async function init() {
    initTheme();
    wireGlobalEvents();
    try {
      await loadBootstrap();
      $("#header-subtitle").textContent = `${state.config.tech_lib.process_node} · 85p · ${(1000 / state.config.tech_lib.clk_period_ps).toFixed(0)} GHz`;
      $("#footer-meta").textContent = `${state.config.design} · Schema v${state.config.schema_version}`;
      renderOverview();
      renderDeepDive();
      renderGuardrailTab();
      initCustomBuilder();
      renderTechTab();
    } catch (err) {
      $("#overview-kpis").innerHTML = `<div class="alert-banner" style="grid-column:1/-1">初始化加载失败：${escHtml(err.message)}</div>`;
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
