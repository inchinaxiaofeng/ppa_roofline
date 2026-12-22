#!/usr/bin/env python3
"""Comprehensive unittest suite for BachCore PPA Roofline Calculator."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import ppa_roofline as pr


class TestBachCoreCalibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        cls.mods, cls.scens = pr.evaluate_all(cls.cfg, scenario_ids=["all"])
        cls.by_id = {m.module_id: m for m in cls.mods}
        cls.scen_by_id = {s.scenario_id: s for s in cls.scens}

    def test_ts_calibration(self) -> None:
        ts = self.by_id["TS"]
        self.assertAlmostEqual(ts.area.a_phys_um2 / 1e3, 34.17, places=1)
        self.assertAlmostEqual(ts.area.a_arch_um2 / 1e3, 57.81, places=1)
        self.assertAlmostEqual(ts.area.a_dc_um2 / 1e3, 118.1, places=1)
        self.assertAlmostEqual(ts.area.eta_arch, 0.5911, places=3)
        self.assertAlmostEqual(ts.area.eta_rtl, 0.4895, places=3)
        self.assertAlmostEqual(ts.area.eta_total, 0.2893, places=3)
        self.assertTrue(ts.area.breakdown["same_cycle_contention"])
        self.assertAlmostEqual(ts.area.breakdown["a_comb_contention_arch_um2"] / 1e3, 16.53, places=2)
        self.assertEqual(ts.guardrail.status, "OPTIMIZE_HIGH")
        self.assertTrue(ts.guardrail.is_legal)
        self.assertEqual(ts.timing.r2r_wns_ps, -100.0)
        self.assertEqual(ts.timing.io_wns_ps, -310.0)
        self.assertTrue(any("DEEP_LOGIC_LEVELS" in f for f in ts.timing.bottleneck_flags))
        self.assertTrue(any("SEVERE_WNS" in f for f in ts.timing.bottleneck_flags))
        self.assertTrue(any("R2R_vs_BOUNDARY_GAP" in f for f in ts.timing.bottleneck_flags))

    def test_dte_calibration(self) -> None:
        dte = self.by_id["DTE"]
        self.assertAlmostEqual(dte.area.a_phys_um2 / 1e3, 246.23, places=1)
        self.assertAlmostEqual(dte.area.a_arch_um2 / 1e3, 724.73, places=1)
        self.assertAlmostEqual(dte.area.breakdown["a_arch_min_depth_um2"] / 1e3, 662.80, places=1)
        self.assertAlmostEqual(dte.area.a_dc_um2 / 1e3, 777.4, places=1)
        self.assertAlmostEqual(dte.area.eta_arch, 0.3398, places=3)
        self.assertAlmostEqual(dte.area.eta_rtl, 0.9323, places=3)
        self.assertAlmostEqual(dte.area.eta_total, 0.3167, places=3)
        self.assertEqual(dte.guardrail.status, "ARCH_MISMATCH")
        self.assertTrue(dte.guardrail.is_legal)
        self.assertAlmostEqual(dte.power_mw, 93.61, places=2)

    def test_rvcore_calibration(self) -> None:
        rv = self.by_id["RVCore"]
        self.assertAlmostEqual(rv.area.a_phys_um2 / 1e3, 33.69, places=1)
        self.assertAlmostEqual(rv.area.a_arch_um2 / 1e3, 47.90, places=1)
        self.assertAlmostEqual(rv.area.a_dc_um2 / 1e3, 53.8, places=1)
        self.assertAlmostEqual(rv.area.eta_arch, 0.7034, places=3)
        self.assertAlmostEqual(rv.area.eta_rtl, 0.8904, places=3)
        self.assertAlmostEqual(rv.area.eta_total, 0.6263, places=3)
        self.assertEqual(rv.guardrail.status, "PASS")
        self.assertEqual(rv.timing.t_eff_ps, 400.0)
        self.assertTrue(any("IO_BOUNDARY_CLIFF" in f for f in rv.timing.bottleneck_flags))
        # Dispatch ceiling check (7KB packet, 5 setup + 3.2 * 20 = 69 cycles)
        fw_disp = rv.throughput.ceilings["firmware_no_wb_bypass"]
        self.assertAlmostEqual(fw_disp["total_cycles"], 69.0, places=2)
        self.assertAlmostEqual(fw_disp["dispatch_bw_bpc"], 7168.0 / 69.0, places=2)

    def test_vu_calibration(self) -> None:
        vu = self.by_id["VU"]
        self.assertAlmostEqual(vu.area.a_phys_um2 / 1e3, 445.96, places=1)
        self.assertAlmostEqual(vu.area.a_arch_um2 / 1e3, 658.20, places=1)
        self.assertAlmostEqual(vu.area.a_dc_um2 / 1e3, 1010.4, places=1)
        self.assertAlmostEqual(vu.area.eta_arch, 0.6775, places=3)
        self.assertAlmostEqual(vu.area.eta_rtl, 0.6514, places=3)
        self.assertAlmostEqual(vu.area.eta_total, 0.4414, places=3)
        self.assertAlmostEqual(vu.area.breakdown["eta_rtl_9t_tight"], 0.4840, places=3)
        self.assertAlmostEqual(vu.throughput.metrics["ai_ridge_fp32_ops_per_byte"], 0.25, places=3)
        self.assertAlmostEqual(vu.throughput.metrics["ai_ridge_bf16_ops_per_byte"], 0.50, places=3)
        self.assertTrue(any("VU_6T_UNCONVERGED" in f for f in vu.timing.bottleneck_flags))

    def test_mu_calibration_and_fp_bound(self) -> None:
        mu = self.by_id["MU"]
        self.assertAlmostEqual(mu.area.a_phys_um2 / 1e6, 34.62, places=2)
        self.assertAlmostEqual(mu.area.a_arch_um2 / 1e6, 42.58, places=2)
        self.assertAlmostEqual(mu.area.a_dc_um2 / 1e6, 44.87, places=2)
        self.assertAlmostEqual(mu.area.a_sram_lef_um2 / 1e6, 37.205, places=3)
        self.assertAlmostEqual(mu.area.a_fp_bound_um2 / 1e6, 70.56, places=2)
        self.assertAlmostEqual(mu.area.eta_arch, 0.8129, places=3)
        self.assertAlmostEqual(mu.area.eta_rtl, 0.9490, places=3)
        self.assertAlmostEqual(mu.area.eta_total, 0.7715, places=3)
        # Non-SRAM logic split
        bd = mu.area.breakdown
        self.assertAlmostEqual(bd["eta_sram_phys"], 0.8523, places=3)
        self.assertAlmostEqual(bd["eta_logic_total"], 0.3794, places=3)
        self.assertAlmostEqual(bd["eta_logic_rtl"], 0.7014, places=3)

    def test_cmem_validation_reference(self) -> None:
        cm = self.by_id["Cmem"]
        self.assertTrue(cm.is_reference)
        self.assertAlmostEqual(cm.area.a_phys_um2 / 1e6, 1.52, places=2)
        self.assertAlmostEqual(cm.area.a_arch_um2 / 1e6, 2.31, places=2)
        self.assertAlmostEqual(cm.area.a_dc_um2 / 1e6, 2.55, places=2)
        self.assertAlmostEqual(cm.area.eta_arch, 0.655, places=2)
        self.assertAlmostEqual(cm.area.eta_rtl, 0.907, places=2)
        self.assertAlmostEqual(cm.area.eta_total, 0.595, places=2)
        self.assertAlmostEqual(cm.area.breakdown["scale_ff_over_sram_ratio"], 18.27, places=1)
        self.assertEqual(cm.guardrail.status, "ARCH_MISMATCH")


class TestDTEBandwidthAndMURidge(unittest.TestCase):
    def test_dte_exact_six_ceilings(self) -> None:
        # wostd=32, D_w=30 -> 256 * 32 / 33 = 248.2424 B/T
        r_wostd = pr.evaluate_dte_bandwidth(
            packet_beats=64, header_beats=0, wostd_depth=32, wr_lat=30
        )
        self.assertAlmostEqual(r_wostd["effective_bw_bpc"], 248.2424, places=2)
        self.assertEqual(r_wostd["active_bottleneck"], "wostd")

        # outch_pbuf=32, R=30 -> 256 * 32 / 33 = 248.2424 B/T
        r_pbuf = pr.evaluate_dte_bandwidth(
            packet_beats=64, header_beats=0, out_pbuf_depth=32, rd_lat=30
        )
        self.assertAlmostEqual(r_pbuf["effective_bw_bpc"], 248.2424, places=2)
        self.assertEqual(r_pbuf["active_bottleneck"], "outch_pbuf")

        # tx_credit=16, d=24 -> 256 * 16 / (24 + 2) = 157.5385 B/T
        r_tx = pr.evaluate_dte_bandwidth(
            packet_beats=64, header_beats=0, tx_credit=16, credit_rtt=24
        )
        self.assertAlmostEqual(r_tx["effective_bw_bpc"], 157.5385, places=2)
        self.assertEqual(r_tx["active_bottleneck"], "tx_credit")

        # InCh TaskQ=2, 4KB (N=16, h=0), Cmem D_w=10 -> T_occ=36 -> 227.56 B/T
        r_cmem = pr.evaluate_dte_bandwidth(
            packet_beats=16, header_beats=0, taskq_depth=2, t_occ=16 + 10 + 10
        )
        self.assertAlmostEqual(r_cmem["effective_bw_bpc"], 227.5556, places=2)
        self.assertEqual(r_cmem["active_bottleneck"], "taskq_pipe")

        # InCh TaskQ=2, 4KB (N=16, h=0), Mmem D_w=30 -> T_occ=56 -> 146.29 B/T
        r_mmem = pr.evaluate_dte_bandwidth(
            packet_beats=16, header_beats=0, taskq_depth=2, t_occ=16 + 30 + 10
        )
        self.assertAlmostEqual(r_mmem["effective_bw_bpc"], 146.2857, places=2)
        self.assertEqual(r_mmem["active_bottleneck"], "taskq_pipe")

        # RVCore single-thread dispatch bottleneck (small packet 4KB, 20 writes * 3.2 + 5 = 69T -> 59.36 B/T)
        r_rv = pr.evaluate_dte_bandwidth(
            packet_beats=16, header_beats=0, rv_setup_cycles=5, rv_writes=20, rv_cycles_per_write=3.2
        )
        self.assertAlmostEqual(r_rv["effective_bw_bpc"], 4096.0 / 69.0, places=2)
        self.assertEqual(r_rv["active_bottleneck"], "rv_dispatch")

    def test_mu_batch1_exact_ridge_all_precisions(self) -> None:
        cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        mu = pr.evaluate_module("MU", cfg["modules"]["MU"], cfg["tech_lib"])
        for mode, expected_tops in [("W16A16", 8.192), ("W8A8", 16.384), ("W4A8", 32.768)]:
            m = mu.throughput.ceilings[mode]
            self.assertEqual(m["required_weight_bw_bpc"], 8192.0)
            self.assertEqual(m["mmem_bw_bpc"], 8192.0)
            self.assertAlmostEqual(m["batch1_util_ceiling"], 1.0, places=4)
            self.assertTrue(m["exact_ridge_match"])
            self.assertAlmostEqual(m["peak_tops"], expected_tops, places=2)
        # Cmem minimal tile 1xK128xN64 takes 0.5T rd / 0.5T wr (not Cmem-bound)
        self.assertAlmostEqual(mu.throughput.metrics["cmem_min_tile_rd_cycles"], 0.5, places=3)
        self.assertAlmostEqual(mu.throughput.metrics["cmem_min_tile_wr_cycles"], 0.5, places=3)
        self.assertFalse(mu.throughput.metrics["cmem_bound_min_tile"])


class TestGuardrailScenariosAndOverrides(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)

    def test_dte_hack_1205_triggers_cheat_alert(self) -> None:
        sc = pr.evaluate_scenario("dte_hack_1205", self.cfg)
        self.assertEqual(sc.status, "CHEAT_ALERT")
        self.assertFalse(sc.candidate.guardrail.is_legal)
        self.assertTrue(sc.matches_expected)
        self.assertLess(sc.area_delta_pct, -40.0)
        self.assertGreater(sc.eta_rtl_after, 1.0)
        joined = " ".join(sc.candidate.guardrail.reasons)
        self.assertIn("in_buf_depth", joined)
        self.assertIn("channel_buf_depths", joined)

    def test_ts_opt_1205_returns_pass(self) -> None:
        sc = pr.evaluate_scenario("ts_opt_1205", self.cfg)
        self.assertEqual(sc.status, "PASS")
        self.assertTrue(sc.candidate.guardrail.is_legal)
        self.assertTrue(sc.matches_expected)
        self.assertAlmostEqual(sc.area_delta_pct, -40.0, places=1)
        self.assertGreater(sc.eta_rtl_after, 0.55)
        self.assertLess(sc.eta_rtl_after, 1.0)

    def test_dte_sram_upgrade_efficiency_jump_no_cheat(self) -> None:
        sc = pr.evaluate_scenario("dte_sram_upgrade", self.cfg)
        self.assertEqual(sc.status, "PASS")
        self.assertTrue(sc.candidate.guardrail.is_legal)
        self.assertTrue(sc.matches_expected)
        self.assertAlmostEqual(sc.eta_total_before, 0.3167, places=2)
        self.assertGreaterEqual(sc.eta_total_after, 0.80)
        self.assertLessEqual(sc.eta_rtl_after, 1.0)

    def test_dc_override_detects_cheat_and_timing(self) -> None:
        cfg = copy.deepcopy(self.cfg)
        pr.apply_dc_override(cfg, "TS:30000:-120:18")
        ts = pr.evaluate_module("TS", cfg["modules"]["TS"], cfg["tech_lib"])
        self.assertEqual(ts.guardrail.status, "CHEAT_ALERT")
        self.assertFalse(ts.guardrail.is_legal)
        self.assertEqual(ts.timing.wns_ps, -120.0)
        self.assertEqual(ts.timing.logic_levels, 18)


class TestGenericModuleAndOutputs(unittest.TestCase):
    def test_generic_new_module_pure_json(self) -> None:
        cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        new_mod = {
            "name": "SFU-Lite Accelerator",
            "instance_name": "u_sfu_lite",
            "archetype": "generic",
            "spec": {
                "sram_macros": [[4, 512, 64, 5000.0]],
                "ff_bits": 8192,
                "comb_cells_phys": 20000,
                "comb_cells_arch": 30000,
                "datapath_phys_um2": 15000.0,
                "datapath_arch_um2": 20000.0,
                "peak_ops_per_cycle": 64.0,
                "mem_bw_bytes_per_cycle": 128.0,
            },
            "actuals": {
                "dc_area_um2": 80000.0,
                "wns_ps": -40.0,
                "logic_levels": 20,
                "corner": "ss_cold",
            },
            "guardrails": {
                "min_ff_bits": 4096,
                "min_sram_bytes": 16384,
            },
        }
        ev = pr.evaluate_module("SFULite", new_mod, cfg["tech_lib"])
        self.assertEqual(ev.archetype, "generic")
        self.assertEqual(ev.guardrail.status, "PASS")
        self.assertTrue(ev.guardrail.is_legal)
        self.assertAlmostEqual(ev.throughput.metrics["ai_ridge_ops_per_byte"], 0.5, places=3)
        self.assertLess(ev.area.a_phys_um2, ev.area.a_arch_um2)
        self.assertLess(ev.area.a_arch_um2, ev.area.a_dc_um2)
        self.assertTrue(len(ev.calculations) >= 4)
        self.assertEqual({c["group"] for c in ev.calculations}, {"area", "throughput", "timing", "guardrail"})

    def test_r2r_vs_io_timing_vt_and_signoff_margin(self) -> None:
        cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        tech = cfg["tech_lib"]
        ts_mod = copy.deepcopy(cfg["modules"]["TS"])

        # Default: SVT (30 ps), pure 1000 ps R2R, 700 ps margin comparison
        ev_def = pr.evaluate_module("TS", ts_mod, tech)
        self.assertEqual(ev_def.timing.vt_tier, "SVT")
        self.assertEqual(ev_def.timing.effective_gate_delay_ps, 30.0)
        self.assertFalse(ev_def.timing.use_signoff_margin)
        self.assertEqual(ev_def.timing.r2r_t_eff_ps, 1000.0)
        self.assertAlmostEqual(ev_def.timing.r2r_l_max_safe, 33.33, places=2)
        self.assertEqual(ev_def.timing.r2r_t_eff_with_margin_ps, 700.0)
        self.assertAlmostEqual(ev_def.timing.r2r_l_max_with_margin, 23.33, places=2)
        self.assertEqual(ev_def.timing.r2r_wns_ps, -100.0)
        self.assertEqual(ev_def.timing.io_wns_ps, -310.0)

        # Toggle signoff margin ON + LVT (24 ps)
        ts_mod["actuals"]["use_signoff_margin"] = True
        ts_mod["actuals"]["vt_tier"] = "LVT"
        ev_lvt = pr.evaluate_module("TS", ts_mod, tech)
        self.assertEqual(ev_lvt.timing.vt_tier, "LVT")
        self.assertEqual(ev_lvt.timing.effective_gate_delay_ps, 24.0)
        self.assertTrue(ev_lvt.timing.use_signoff_margin)
        self.assertEqual(ev_lvt.timing.signoff_margin_ps, 300.0)
        self.assertEqual(ev_lvt.timing.r2r_t_eff_ps, 700.0)
        self.assertEqual(ev_lvt.timing.t_eff_ps, 700.0)
        self.assertAlmostEqual(ev_lvt.timing.l_max_safe, 700.0 / 24.0, places=2)

        # RVCore IO vs R2R preservation
        rv_ev = pr.evaluate_module("RVCore", cfg["modules"]["RVCore"], tech)
        self.assertEqual(rv_ev.timing.io_delay_ps, 500.0)
        self.assertEqual(rv_ev.timing.io_su_delay_ps, 100.0)
        self.assertEqual(rv_ev.timing.t_eff_ps, 400.0)
        self.assertEqual(rv_ev.timing.r2r_t_eff_ps, 1000.0)
        self.assertEqual(rv_ev.timing.r2r_wns_ps, -65.0)
        self.assertEqual(rv_ev.timing.io_wns_ps, -692.4)

    def test_ts_same_cycle_contention_toggle(self) -> None:
        cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        ts_no_cont = copy.deepcopy(cfg["modules"]["TS"])
        ts_no_cont["spec"]["same_cycle_contention"] = False
        ev = pr.evaluate_module("TS", ts_no_cont, cfg["tech_lib"])
        self.assertAlmostEqual(ev.area.a_phys_um2 / 1e3, 28.23, places=1)
        self.assertAlmostEqual(ev.area.a_arch_um2 / 1e3, 41.28, places=1)
        self.assertEqual(ev.area.breakdown["a_comb_contention_arch_um2"], 0.0)
        self.assertFalse(ev.area.breakdown["same_cycle_contention"])

    def test_calculations_present_all_modules(self) -> None:
        cfg = pr.load_config(pr.DEFAULT_CONFIG_PATH)
        mods, _ = pr.evaluate_all(cfg)
        for m in mods:
            self.assertGreaterEqual(len(m.calculations), 4, msg=f"{m.module_id} missing calculations")
            groups = {c["group"] for c in m.calculations}
            self.assertEqual(groups, {"area", "throughput", "timing", "guardrail"}, msg=m.module_id)
            for c in m.calculations:
                for key in ("group", "title", "formula", "inputs", "result", "explain"):
                    self.assertTrue(bool(c.get(key)), msg=f"{m.module_id} calc missing {key}")

    def test_cli_md_json_svg_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            md_path = tmp_dir / "report.md"
            json_path = tmp_dir / "report.json"
            svg_path = tmp_dir / "chart.svg"

            rc1 = pr.main(["--check-scenario", "all", "--format", "md", "--output", str(md_path), "--svg", str(svg_path)])
            rc2 = pr.main(["--check-scenario", "all", "--format", "json", "--output", str(json_path)])
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)

            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("Module Efficiency & Guardrail Summary", md_text)
            self.assertIn("dte_hack_1205", md_text)
            self.assertIn("CHEAT_ALERT", md_text)

            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(set(data["modules"].keys()), {"TS", "DTE", "RVCore", "VU", "MU", "Cmem"})
            self.assertEqual(set(data["scenarios"].keys()), {"dte_hack_1205", "ts_opt_1205", "dte_sram_upgrade"})

            svg_text = svg_path.read_text(encoding="utf-8")
            root = ET.fromstring(svg_text)
            self.assertTrue(root.tag.endswith("svg"))
            self.assertIn("CHEAT ALERT", svg_text)
            self.assertIn("ARCH MISMATCH", svg_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
