#!/usr/bin/env python3
"""Comprehensive unittest suite for BachCore PPA Roofline Web API Server."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, Tuple

import web_server as ws


class TestWebServerAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ws.RooflineHTTPServer(("127.0.0.1", 0))
        cls.server.quiet = True
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        raw_bytes: bytes | None = None,
    ) -> Tuple[int, Dict[str, str], bytes]:
        url = f"{self.base_url}{path}"
        data = raw_bytes
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers.items()), err.read()

    # -- Static Assets & Data Endpoints --------------------------------------

    def test_static_assets_and_data(self) -> None:
        status, hdrs, raw = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))
        self.assertIn(b"BachCore PPA Roofline", raw)
        self.assertIn(b"sb-ulvt-warning", raw)
        self.assertIn(b"tech-policy-strip", raw)

        status, hdrs, raw = self._request("GET", "/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", hdrs.get("Content-Type", ""))
        self.assertIn(b"--accent", raw)
        self.assertIn(b".tiered-fp-box", raw)
        self.assertIn(b".calc-filter-tabs", raw)

        status, hdrs, raw = self._request("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("Content-Type", ""))
        self.assertIn(b"apiDteSweep", raw)
        self.assertIn(b"BREAKDOWN_LABELS", raw)
        self.assertIn(b"jsCalcTieredFpBound", raw)

        status, hdrs, raw = self._request("GET", "/static_bootstrap.json")
        self.assertEqual(status, 200)
        static_boot = json.loads(raw.decode("utf-8"))
        self.assertEqual(static_boot["metadata"]["engine"], "static")

        status, _, raw = self._request("GET", "/data/config.json")
        self.assertEqual(status, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertIn("tech_lib", cfg)

        status, _, raw = self._request("GET", "/data/report.json")
        self.assertEqual(status, 200)
        rep = json.loads(raw.decode("utf-8"))
        self.assertEqual(set(rep["modules"].keys()), {"TS", "DTE", "RVCore", "VU", "MU", "Cmem"})

    def test_health_and_bootstrap(self) -> None:
        status, hdrs, raw = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "*")
        health = json.loads(raw.decode("utf-8"))
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["engine"], "python")
        self.assertEqual(len(health["modules"]), 6)

        status, _, raw = self._request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        boot = json.loads(raw.decode("utf-8"))
        self.assertIn("config", boot)
        self.assertIn("report", boot)
        self.assertIn("scenarios", boot)
        self.assertIn("metadata", boot)
        self.assertEqual(boot["metadata"]["engine"], "python")
        self.assertEqual(set(boot["scenarios"].keys()), {"dte_hack_1205", "ts_opt_1205", "dte_sram_upgrade"})

    # -- POST /api/evaluate --------------------------------------------------

    def test_evaluate_dte_normal_and_cheat_and_sram_upgrade(self) -> None:
        # 1. DTE normal baseline evaluation
        status, _, raw = self._request("POST", "/api/evaluate", {"module": "DTE"})
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["baseline"]["guardrail"]["status"], "ARCH_MISMATCH")
        self.assertEqual(data["candidate"]["guardrail"]["status"], "ARCH_MISMATCH")
        self.assertAlmostEqual(data["delta"]["area_pct"], 0.0, places=2)

        # 2. DTE cheat below floor -> CHEAT_ALERT
        status, _, raw = self._request(
            "POST",
            "/api/evaluate",
            {
                "module": "DTE",
                "area_um2": 458666.0,
                "spec_overrides": {"spec.in_buf_depth": 8, "out_buf_depth": 11},
            },
        )
        self.assertEqual(status, 200)
        cheat = json.loads(raw.decode("utf-8"))
        self.assertEqual(cheat["candidate"]["guardrail"]["status"], "CHEAT_ALERT")
        self.assertFalse(cheat["candidate"]["guardrail"]["is_legal"])
        self.assertLess(cheat["delta"]["area_pct"], -40.0)

        # 3. DTE SRAM upgrade using alias spec.pbuf_storage -> PASS
        status, _, raw = self._request(
            "POST",
            "/api/evaluate",
            {
                "module": "DTE",
                "area_um2": 295000.0,
                "spec_overrides": {
                    "spec.pbuf_storage": "sram",
                    "spec.in_buf_depth": 32,
                    "out_buf_depth": 33,
                },
            },
        )
        self.assertEqual(status, 200)
        up = json.loads(raw.decode("utf-8"))
        self.assertEqual(up["candidate"]["guardrail"]["status"], "PASS")
        self.assertTrue(up["candidate"]["guardrail"]["is_legal"])
        self.assertGreater(up["candidate"]["area"]["eta_total"], 0.80)

    def test_evaluate_ts_opt_and_errors(self) -> None:
        status, _, raw = self._request(
            "POST",
            "/api/evaluate",
            {
                "module": "TS",
                "area_um2": 70860.0,
                "wns_ps": -180.0,
                "logic_levels": 22,
                "spec_overrides": {"spec.state_ff_bits": 13148},
            },
        )
        self.assertEqual(status, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertEqual(res["candidate"]["guardrail"]["status"], "PASS")
        self.assertEqual(res["candidate"]["timing"]["wns_ps"], -180.0)
        self.assertEqual(res["candidate"]["timing"]["logic_levels"], 22)

        # Unknown module -> 404
        status, _, _ = self._request("POST", "/api/evaluate", {"module": "NO_SUCH_MOD"})
        self.assertEqual(status, 404)

        # Missing module -> 400
        status, _, _ = self._request("POST", "/api/evaluate", {"area_um2": 50000})
        self.assertEqual(status, 400)

    def test_evaluate_actuals_overrides_and_ts_contention(self) -> None:
        status, _, raw = self._request(
            "POST",
            "/api/evaluate",
            {
                "module": "TS",
                "actuals_overrides": {"vt_tier": "LVT", "use_signoff_margin": True},
                "spec_overrides": {"same_cycle_contention": False},
            },
        )
        self.assertEqual(status, 200)
        res = json.loads(raw.decode("utf-8"))
        cand = res["candidate"]
        self.assertEqual(cand["timing"]["vt_tier"], "LVT")
        self.assertEqual(cand["timing"]["effective_gate_delay_ps"], 24.0)
        self.assertTrue(cand["timing"]["use_signoff_margin"])
        self.assertEqual(cand["timing"]["t_eff_ps"], 700.0)
        self.assertAlmostEqual(cand["timing"]["l_max_safe"], 700.0 / 24.0, places=2)
        self.assertAlmostEqual(cand["area"]["a_arch_um2"] / 1e3, 41.28, places=1)
        self.assertGreaterEqual(len(cand["calculations"]), 5)
        self.assertEqual(res["delta"]["t_eff_ps"], -300.0)
        self.assertEqual(cand["timing"]["l_min_info"], 13)
        self.assertIsNotNone(cand["timing"]["t_min_phys_ss_ps"])

        # RVCore first-principles timing proves IO boundary registering is mandatory
        status, _, raw = self._request("POST", "/api/evaluate", {"module": "RVCore"})
        self.assertEqual(status, 200)
        rv_res = json.loads(raw.decode("utf-8"))
        rv_t = rv_res["candidate"]["timing"]
        self.assertEqual(rv_t["l_min_info"], 16)
        self.assertAlmostEqual(rv_t["t_min_phys_ss_ps"], 546.13, places=1)
        self.assertAlmostEqual(rv_t["depth_bloat_ratio"], 2.25, places=2)
        self.assertTrue(any("PHYS_TIMING_EXCEEDS_IO_WINDOW" in f for f in rv_t["bottleneck_flags"]))

        # Invalid actuals_overrides type -> 400
        status, _, _ = self._request(
            "POST",
            "/api/evaluate",
            {"module": "TS", "actuals_overrides": ["bad"]},
        )
        self.assertEqual(status, 400)

        # Invalid dc_area_um2 inside actuals_overrides -> 400
        status, _, _ = self._request(
            "POST",
            "/api/evaluate",
            {"module": "TS", "actuals_overrides": {"dc_area_um2": -10}},
        )
        self.assertEqual(status, 400)

    # -- POST /api/dte-sweep -------------------------------------------------

    def test_dte_sweep_mmem_cmem_and_cheat_alert(self) -> None:
        # Mmem default sweep: verify 248.24 B/T wostd ceiling & no cheat
        status, _, raw = self._request(
            "POST",
            "/api/dte-sweep",
            {
                "target": "mmem",
                "n_rv_writes": 1,
                "taskq_in": 2,
                "wostd": 32,
                "outch_pbuf": 32,
                "tx_credit": 16,
                "credit_return_d": 6,
                "in_buf_depth": 32,
                "packet_bytes": 4096,
            },
        )
        self.assertEqual(status, 200)
        mm = json.loads(raw.decode("utf-8"))
        self.assertEqual(mm["d_in_min"], 24)
        self.assertEqual(mm["d_out_min"], 33)
        self.assertFalse(mm["cheat_alert"])
        self.assertEqual([p["packet_bytes"] for p in mm["points"]], [512, 1024, 2048, 4096, 8192, 16384, 32768])
        pt_16k = next(p for p in mm["points"] if p["packet_bytes"] == 16384)
        self.assertAlmostEqual(pt_16k["ceilings_bpc"]["wostd"], 248.2424, places=2)
        self.assertAlmostEqual(pt_16k["ceilings_bpc"]["outch_pbuf"], 248.2424, places=2)

        # Cmem sweep: higher 4KB effective BW than Mmem (227.56 vs 146.29)
        status, _, raw = self._request(
            "POST",
            "/api/dte-sweep",
            {
                "target": "cmem",
                "n_rv_writes": 1,
                "taskq_in": 2,
                "wostd": 32,
                "outch_pbuf": 32,
                "tx_credit": 16,
                "credit_return_d": 6,
                "in_buf_depth": 32,
            },
        )
        self.assertEqual(status, 200)
        cm = json.loads(raw.decode("utf-8"))
        self.assertEqual(cm["d_out_min"], 16)
        cm_4k = next(p for p in cm["points"] if p["packet_bytes"] == 4096)
        mm_4k = next(p for p in mm["points"] if p["packet_bytes"] == 4096)
        self.assertAlmostEqual(cm_4k["effective_bw_bpc"], 227.5556, places=2)
        self.assertAlmostEqual(mm_4k["effective_bw_bpc"], 146.2857, places=2)
        self.assertGreater(cm_4k["effective_bw_bpc"], mm_4k["effective_bw_bpc"])

        # Cheat alert when in_buf_depth=11 (< 23 + 1 = 24)
        status, _, raw = self._request(
            "POST",
            "/api/dte-sweep",
            {"target": "mmem", "n_rv_writes": 1, "in_buf_depth": 11, "outch_pbuf": 32},
        )
        self.assertEqual(status, 200)
        ch = json.loads(raw.decode("utf-8"))
        self.assertTrue(ch["cheat_alert"])
        self.assertTrue(ch["in_buf_violation"])

    # -- POST /api/custom-module ---------------------------------------------

    def test_custom_module_valid_and_malformed(self) -> None:
        valid_spec = {
            "module_spec": {
                "name": "SFU-Lite Test",
                "instance_name": "u_sfu_test",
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
                "guardrails": {"min_ff_bits": 4096, "min_sram_bytes": 16384},
            }
        }
        status, _, raw = self._request("POST", "/api/custom-module", valid_spec)
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        ev = data["evaluation"]
        self.assertEqual(ev["guardrail"]["status"], "PASS")
        self.assertLess(ev["area"]["a_phys_um2"], ev["area"]["a_arch_um2"])
        self.assertLess(ev["area"]["a_arch_um2"], ev["area"]["a_dc_um2"])
        self.assertAlmostEqual(ev["throughput"]["metrics"]["ai_ridge_ops_per_byte"], 0.5, places=3)

        # Malformed JSON -> 400
        status, _, _ = self._request("POST", "/api/custom-module", raw_bytes=b"{not-valid-json")
        self.assertEqual(status, 400)

        # Missing dc_area_um2 -> 400
        status, _, _ = self._request("POST", "/api/custom-module", {"module_spec": {"actuals": {}}})
        self.assertEqual(status, 400)

    # -- Exports -------------------------------------------------------------

    def test_export_md_and_svg(self) -> None:
        status, hdrs, raw = self._request("GET", "/api/export/md")
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", hdrs.get("Content-Type", ""))
        md_text = raw.decode("utf-8")
        self.assertIn("Module Efficiency & Guardrail Summary", md_text)
        self.assertIn("dte_hack_1205", md_text)
        self.assertIn("CHEAT_ALERT", md_text)

        status, hdrs, raw = self._request("GET", "/api/export/svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", hdrs.get("Content-Type", ""))
        svg_text = raw.decode("utf-8")
        root = ET.fromstring(svg_text)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("CHEAT ALERT", svg_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
