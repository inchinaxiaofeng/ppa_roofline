#!/usr/bin/env python3
"""Zero-dependency local HTTP + JSON API server for BachCore PPA Roofline Web UI.

Serves static assets from ./web/ and exposes live evaluation endpoints powered by
ppa_roofline.py using Python 3 standard library only (ThreadingHTTPServer).
"""

from __future__ import annotations

import argparse
import copy
import json
import mimetypes
import threading
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import ppa_roofline as pr


ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"
STATIC_BOOTSTRAP_PATH = WEB_DIR / "static_bootstrap.json"
DEFAULT_SWEEP_PACKETS = [512, 1024, 2048, 4096, 8192, 16384, 32768]


# ---------------------------------------------------------------------------
# Pure API Logic Helpers (reused by HTTP handlers & static bootstrap builder)
# ---------------------------------------------------------------------------

def deep_merge(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge dict src into dst in-place and return dst."""
    for key, val in src.items():
        if isinstance(val, dict) and isinstance(dst.get(key), dict):
            deep_merge(dst[key], val)
        else:
            dst[key] = copy.deepcopy(val)
    return dst


def _normalize_override_dict(overrides: Optional[Dict[str, Any]], strip_prefix: str) -> Dict[str, Any]:
    """Normalize flat/dotted keys (e.g. 'spec.in_buf_depth' -> 'in_buf_depth') and aliases."""
    if not overrides:
        return {}
    out: Dict[str, Any] = {}
    alias_map = {
        "pbuf_storage": "payload_storage_type",
    }
    for raw_k, val in overrides.items():
        if not isinstance(raw_k, str):
            continue
        k = raw_k[len(strip_prefix):] if raw_k.startswith(strip_prefix) else raw_k
        if "." in k:
            parts = k.split(".")
            cur = out
            for part in parts[:-1]:
                part = alias_map.get(part, part)
                if part not in cur or not isinstance(cur[part], dict):
                    cur[part] = {}
                cur = cur[part]
            leaf = alias_map.get(parts[-1], parts[-1])
            cur[leaf] = val
        else:
            mapped = alias_map.get(k, k)
            out[mapped] = val
    return out


def build_bootstrap_payload(config: Dict[str, Any], engine: str = "python") -> Dict[str, Any]:
    """Evaluate all modules & scenarios and return the unified bootstrap JSON dict."""
    mods, scens = pr.evaluate_all(config, scenario_ids=["all"])
    report_dict = json.loads(pr.render_json(config, mods, scens))
    scenarios_dict = {s.scenario_id: asdict(s) for s in scens}
    return {
        "config": config,
        "report": report_dict,
        "scenarios": scenarios_dict,
        "metadata": {
            "engine": engine,
            "design": config.get("design", "BachCore 85p"),
            "schema_version": config.get("schema_version", "1.0.0"),
            "process_node": config.get("tech_lib", {}).get("process_node", "TSMC 12nm"),
            "clk_period_ps": config.get("tech_lib", {}).get("clk_period_ps", 1000.0),
            "module_order": list(config.get("modules", {}).keys()),
            "scenario_order": list(config.get("scenarios", {}).keys()),
        },
    }


def write_static_bootstrap(
    config_path: Path = pr.DEFAULT_CONFIG_PATH,
    output_path: Path = STATIC_BOOTSTRAP_PATH,
) -> Path:
    """Generate web/static_bootstrap.json so web/index.html works without web_server.py."""
    config = pr.load_config(config_path)
    payload = build_bootstrap_payload(config, engine="static")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return output_path


def handle_evaluate_request(config: Dict[str, Any], body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Run baseline vs candidate evaluation for a module with DC/spec/guardrail overrides."""
    module_id = body.get("module")
    if not module_id or not isinstance(module_id, str):
        return HTTPStatus.BAD_REQUEST, {"error": "Missing or invalid 'module' field."}
    if module_id not in config.get("modules", {}):
        return HTTPStatus.NOT_FOUND, {
            "error": f"Unknown module '{module_id}'.",
            "available_modules": list(config.get("modules", {}).keys()),
        }

    tech = config["tech_lib"]
    base_cfg = copy.deepcopy(config["modules"][module_id])
    cand_config = copy.deepcopy(config)
    cand_cfg = cand_config["modules"][module_id]

    spec_overrides = body.get("spec_overrides")
    if spec_overrides is not None:
        if not isinstance(spec_overrides, dict):
            return HTTPStatus.BAD_REQUEST, {"error": "'spec_overrides' must be a JSON object."}
        normalized_spec = _normalize_override_dict(spec_overrides, "spec.")
        deep_merge(cand_cfg.setdefault("spec", {}), normalized_spec)

    guardrail_overrides = body.get("guardrail_overrides")
    if guardrail_overrides is not None:
        if not isinstance(guardrail_overrides, dict):
            return HTTPStatus.BAD_REQUEST, {"error": "'guardrail_overrides' must be a JSON object."}
        normalized_guard = _normalize_override_dict(guardrail_overrides, "guardrails.")
        deep_merge(cand_cfg.setdefault("guardrails", {}), normalized_guard)

    actuals_overrides = body.get("actuals_overrides")
    if actuals_overrides is not None:
        if not isinstance(actuals_overrides, dict):
            return HTTPStatus.BAD_REQUEST, {"error": "'actuals_overrides' must be a JSON object."}
        normalized_actuals = _normalize_override_dict(actuals_overrides, "actuals.")
        if "dc_area_um2" in normalized_actuals and normalized_actuals["dc_area_um2"] is not None:
            try:
                if float(normalized_actuals["dc_area_um2"]) <= 0:
                    return HTTPStatus.BAD_REQUEST, {"error": "'actuals_overrides.dc_area_um2' must be > 0."}
                normalized_actuals["dc_area_um2"] = float(normalized_actuals["dc_area_um2"])
            except (ValueError, TypeError) as exc:
                return HTTPStatus.BAD_REQUEST, {"error": f"Invalid numeric override in actuals_overrides: {exc}"}
        deep_merge(cand_cfg.setdefault("actuals", {}), normalized_actuals)

    area_um2 = body.get("area_um2")
    wns_ps = body.get("wns_ps")
    logic_levels = body.get("logic_levels")

    try:
        if area_um2 is not None:
            area_f = float(area_um2)
            if area_f <= 0:
                return HTTPStatus.BAD_REQUEST, {"error": "'area_um2' must be > 0."}
            wns_str = "" if wns_ps is None else str(float(wns_ps))
            lvl_str = "" if logic_levels is None else str(int(logic_levels))
            override_str = f"{module_id}:{area_f}"
            if wns_str != "" or lvl_str != "":
                override_str += f":{wns_str}"
            if lvl_str != "":
                override_str += f":{lvl_str}"
            pr.apply_dc_override(cand_config, override_str)
        else:
            if wns_ps is not None:
                cand_cfg["actuals"]["wns_ps"] = float(wns_ps)
            if logic_levels is not None:
                cand_cfg["actuals"]["logic_levels"] = int(logic_levels)
    except (ValueError, TypeError) as exc:
        return HTTPStatus.BAD_REQUEST, {"error": f"Invalid numeric override: {exc}"}

    baseline_eval = pr.evaluate_module(module_id, base_cfg, tech)
    cand_eval = pr.evaluate_module(module_id, cand_cfg, tech)

    area_delta = cand_eval.area.a_dc_um2 - baseline_eval.area.a_dc_um2
    area_pct = (area_delta / baseline_eval.area.a_dc_um2 * 100.0) if baseline_eval.area.a_dc_um2 > 0 else 0.0
    wns_delta = (
        round(cand_eval.timing.wns_ps - baseline_eval.timing.wns_ps, 2)
        if (cand_eval.timing.wns_ps is not None and baseline_eval.timing.wns_ps is not None)
        else None
    )
    lvl_delta = (
        cand_eval.timing.logic_levels - baseline_eval.timing.logic_levels
        if (cand_eval.timing.logic_levels is not None and baseline_eval.timing.logic_levels is not None)
        else None
    )

    delta = {
        "area_um2": round(area_delta, 2),
        "area_pct": round(area_pct, 2),
        "a_phys_um2": round(cand_eval.area.a_phys_um2 - baseline_eval.area.a_phys_um2, 2),
        "a_arch_um2": round(cand_eval.area.a_arch_um2 - baseline_eval.area.a_arch_um2, 2),
        "a_fp_bound_um2": round(cand_eval.area.a_fp_bound_um2 - baseline_eval.area.a_fp_bound_um2, 2),
        "eta_arch": round(cand_eval.area.eta_arch - baseline_eval.area.eta_arch, 4),
        "eta_rtl": round(cand_eval.area.eta_rtl - baseline_eval.area.eta_rtl, 4),
        "eta_total": round(cand_eval.area.eta_total - baseline_eval.area.eta_total, 4),
        "wns_ps": wns_delta,
        "logic_levels": lvl_delta,
        "t_eff_ps": round(cand_eval.timing.t_eff_ps - baseline_eval.timing.t_eff_ps, 2),
        "l_max_safe": round(cand_eval.timing.l_max_safe - baseline_eval.timing.l_max_safe, 2),
        "r2r_l_max_safe": round(cand_eval.timing.r2r_l_max_safe - baseline_eval.timing.r2r_l_max_safe, 2),
        "l_min_info": (
            cand_eval.timing.l_min_info - baseline_eval.timing.l_min_info
            if (cand_eval.timing.l_min_info is not None and baseline_eval.timing.l_min_info is not None)
            else None
        ),
        "t_min_phys_ss_ps": (
            round(cand_eval.timing.t_min_phys_ss_ps - baseline_eval.timing.t_min_phys_ss_ps, 2)
            if (cand_eval.timing.t_min_phys_ss_ps is not None and baseline_eval.timing.t_min_phys_ss_ps is not None)
            else None
        ),
        "status_before": baseline_eval.guardrail.status,
        "status_after": cand_eval.guardrail.status,
        "status_changed": baseline_eval.guardrail.status != cand_eval.guardrail.status,
    }

    return HTTPStatus.OK, {
        "module": module_id,
        "baseline": asdict(baseline_eval),
        "candidate": asdict(cand_eval),
        "delta": delta,
    }


def handle_dte_sweep_request(config: Dict[str, Any], body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Sweep DTE 6-ceiling bandwidth roofline across packet sizes 512B..32KB."""
    dte_spec = config.get("modules", {}).get("DTE", {}).get("spec", {})

    target = str(body.get("target", "mmem")).lower()
    if target not in ("cmem", "mmem"):
        return HTTPStatus.BAD_REQUEST, {"error": "Invalid 'target': expected 'cmem' or 'mmem'."}

    try:
        n_rv_writes = float(body.get("n_rv_writes", dte_spec.get("n_rv_writes_min", 1)))
        rv_setup_cycles = float(body.get("rv_setup_cycles", dte_spec.get("rv_setup_cycles", 5)))
        rv_cycles_per_write = float(body.get("rv_cycles_per_write", 1.0))
        taskq_in = float(body.get("taskq_in", dte_spec.get("inch_taskq_depth", 2)))
        wostd = float(body.get("wostd", dte_spec.get("wostd_depth", 32)))
        outch_pbuf = float(body.get("outch_pbuf", dte_spec.get("out_buf_depth", 32)))
        tx_credit = float(body.get("tx_credit", dte_spec.get("tx_credit_per_vc", 16)))
        credit_return_d = float(body.get("credit_return_d", dte_spec.get("tx_credit_rtt_nominal", 6)))
        in_buf_depth = float(body.get("in_buf_depth", dte_spec.get("in_buf_depth", 32)))
        packet_bytes_sel = float(body.get("packet_bytes", 4096))
        header_beats = float(body.get("header_beats", 0.0))
    except (ValueError, TypeError) as exc:
        return HTTPStatus.BAD_REQUEST, {"error": f"Invalid numeric parameter: {exc}"}

    if min(taskq_in, wostd, outch_pbuf, tx_credit, in_buf_depth, packet_bytes_sel) <= 0:
        return HTTPStatus.BAD_REQUEST, {"error": "Buffer depths, credits, and packet_bytes must be > 0."}
    if n_rv_writes < 0 or credit_return_d < 0 or header_beats < 0 or rv_cycles_per_write <= 0:
        return HTTPStatus.BAD_REQUEST, {"error": "Negative latency/write count or invalid cycles_per_write."}

    beat_bytes = float(dte_spec.get("beat_bytes", 256))
    inch_base_lat = float(dte_spec.get("inch_base_lat", 23))
    wostd_oh = float(dte_spec.get("wostd_overhead", 3))
    outch_oh = float(dte_spec.get("outch_pbuf_overhead", 3))
    inch_tocc_oh = float(dte_spec.get("inch_tocc_overhead", 10))

    if target == "cmem":
        wr_lat = float(dte_spec.get("cmem_wr_lat", 10))
        rd_lat = float(dte_spec.get("cmem_rd_lat", 13))
    else:
        wr_lat = float(dte_spec.get("mmem_wr_lat", 30))
        rd_lat = float(dte_spec.get("mmem_rd_lat", 30))

    d_in_min = inch_base_lat + n_rv_writes
    d_out_min = rd_lat + outch_oh

    in_buf_cheat = in_buf_depth < d_in_min
    out_buf_cheat = outch_pbuf < (32.0 if target == "mmem" else d_out_min)
    out_buf_warning = (not out_buf_cheat) and (outch_pbuf < d_out_min)
    cheat_alert = bool(in_buf_cheat or out_buf_cheat)

    cheat_reasons: List[str] = []
    if in_buf_cheat:
        cheat_reasons.append(
            f"in_buf_depth={in_buf_depth:g} < Little's Law floor d_in_min={d_in_min:g} (23 + {n_rv_writes:g} RV writes)"
        )
    if out_buf_cheat:
        floor_lbl = 32.0 if target == "mmem" else d_out_min
        cheat_reasons.append(
            f"outch_pbuf={outch_pbuf:g} < read-hiding floor {floor_lbl:g} (R_mem={rd_lat:g} + {outch_oh:g})"
        )

    def eval_point(pkt_bytes: float) -> Dict[str, Any]:
        pkt_beats = pkt_bytes / beat_bytes
        t_occ = pkt_beats + wr_lat + inch_tocc_oh
        bw = pr.evaluate_dte_bandwidth(
            beat_bytes=beat_bytes,
            packet_beats=pkt_beats,
            header_beats=header_beats,
            taskq_depth=taskq_in,
            t_occ=t_occ,
            wostd_depth=wostd,
            wr_lat=wr_lat,
            wostd_overhead=wostd_oh,
            out_pbuf_depth=outch_pbuf,
            rd_lat=rd_lat,
            outch_overhead=outch_oh,
            tx_credit=tx_credit,
            credit_rtt=credit_return_d,
            rv_setup_cycles=rv_setup_cycles,
            rv_writes=n_rv_writes,
            rv_cycles_per_write=rv_cycles_per_write,
        )
        rv_disp = pr.evaluate_rv_dispatch(
            packet_bytes=pkt_bytes,
            setup_cycles=rv_setup_cycles,
            cycles_per_write=rv_cycles_per_write,
            n_writes=n_rv_writes,
        )
        return {
            "packet_bytes": int(pkt_bytes),
            "packet_beats": round(pkt_beats, 4),
            "t_occ": round(t_occ, 4),
            "effective_bw_bpc": round(bw["effective_bw_bpc"], 4),
            "active_bottleneck": bw["active_bottleneck"],
            "ceilings_bpc": bw["ceilings_bpc"],
            "rv_dispatch": rv_disp,
        }

    points = [eval_point(float(sz)) for sz in DEFAULT_SWEEP_PACKETS]
    selected_point = eval_point(packet_bytes_sel)

    return HTTPStatus.OK, {
        "params": {
            "target": target,
            "wr_lat": wr_lat,
            "rd_lat": rd_lat,
            "n_rv_writes": n_rv_writes,
            "rv_setup_cycles": rv_setup_cycles,
            "rv_cycles_per_write": rv_cycles_per_write,
            "taskq_in": taskq_in,
            "wostd": wostd,
            "outch_pbuf": outch_pbuf,
            "tx_credit": tx_credit,
            "credit_return_d": credit_return_d,
            "in_buf_depth": in_buf_depth,
            "packet_bytes": int(packet_bytes_sel),
            "header_beats": header_beats,
        },
        "d_in_min": d_in_min,
        "d_out_min": d_out_min,
        "cheat_alert": cheat_alert,
        "in_buf_violation": in_buf_cheat,
        "out_buf_violation": out_buf_cheat,
        "out_buf_warning": out_buf_warning,
        "cheat_reasons": cheat_reasons,
        "points": points,
        "selected_point": selected_point,
    }


def handle_custom_module_request(config: Dict[str, Any], body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """Evaluate an arbitrary user-supplied module JSON spec against tech_lib."""
    module_spec = body.get("module_spec")
    if not isinstance(module_spec, dict):
        return HTTPStatus.BAD_REQUEST, {"error": "Missing or invalid 'module_spec' JSON object."}

    actuals = module_spec.get("actuals")
    if not isinstance(actuals, dict) or "dc_area_um2" not in actuals:
        return HTTPStatus.BAD_REQUEST, {"error": "'module_spec.actuals.dc_area_um2' is required."}
    try:
        dc_area = float(actuals["dc_area_um2"])
        if dc_area <= 0:
            return HTTPStatus.BAD_REQUEST, {"error": "'dc_area_um2' must be > 0."}
    except (TypeError, ValueError):
        return HTTPStatus.BAD_REQUEST, {"error": "'dc_area_um2' must be a valid number."}

    module_id = str(body.get("module_id") or module_spec.get("module_id") or module_spec.get("name") or "CustomMod")
    try:
        ev = pr.evaluate_module(module_id, copy.deepcopy(module_spec), config["tech_lib"])
    except (KeyError, ValueError, TypeError, ZeroDivisionError) as exc:
        return HTTPStatus.BAD_REQUEST, {"error": f"Failed to evaluate module_spec: {exc}"}

    return HTTPStatus.OK, {
        "module_id": ev.module_id,
        "evaluation": asdict(ev),
    }


# ---------------------------------------------------------------------------
# HTTP Server & Request Handler
# ---------------------------------------------------------------------------

class RooflineHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        config_path: Path = pr.DEFAULT_CONFIG_PATH,
        web_dir: Path = WEB_DIR,
    ) -> None:
        self.config_path = Path(config_path).resolve()
        self.web_dir = Path(web_dir).resolve()
        self.config = pr.load_config(self.config_path)
        self._lock = threading.Lock()
        super().__init__(server_address, RooflineRequestHandler)

    def get_config_copy(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.config)


class RooflineRequestHandler(BaseHTTPRequestHandler):
    server: RooflineHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress noisy logs during automated tests unless desired
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: Any) -> None:
        raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _read_json_body(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None, "Invalid Content-Length header."
        if length < 0 or length > 2 * 1024 * 1024:
            return None, "Request body too large or invalid."
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return None, f"Malformed JSON body: {exc}"
        if not isinstance(parsed, dict):
            return None, "JSON request body must be an object."
        return parsed, None

    def _serve_static(self, rel_path: str) -> None:
        clean_rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        candidate = (self.server.web_dir / clean_rel).resolve()
        try:
            candidate.relative_to(self.server.web_dir)
        except ValueError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path."})
            return
        if not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Static asset '{clean_rel}' not found."})
            return

        ext_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml; charset=utf-8",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }
        ctype = ext_types.get(candidate.suffix.lower())
        if not ctype:
            guessed, _ = mimetypes.guess_type(str(candidate))
            ctype = guessed or "application/octet-stream"
        self._send_bytes(HTTPStatus.OK, candidate.read_bytes(), ctype)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        config = self.server.get_config_copy()

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "engine": "python",
                    "design": config.get("design"),
                    "schema_version": config.get("schema_version"),
                    "modules": list(config.get("modules", {}).keys()),
                    "scenarios": list(config.get("scenarios", {}).keys()),
                },
            )
            return

        if path == "/api/bootstrap":
            payload = build_bootstrap_payload(config, engine="python")
            self._send_json(HTTPStatus.OK, payload)
            return

        if path == "/data/config.json":
            self._send_json(HTTPStatus.OK, config)
            return

        if path == "/data/report.json":
            mods, scens = pr.evaluate_all(config, scenario_ids=["all"])
            raw = pr.render_json(config, mods, scens).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, raw, "application/json; charset=utf-8")
            return

        if path == "/api/export/md":
            mods, scens = pr.evaluate_all(config, scenario_ids=["all"])
            md_text = pr.render_markdown(config, mods, scens)
            self._send_bytes(
                HTTPStatus.OK,
                md_text.encode("utf-8"),
                "text/markdown; charset=utf-8",
                {"Content-Disposition": 'inline; filename="bach_core_roofline_report.md"'},
            )
            return

        if path == "/api/export/svg":
            mods, scens = pr.evaluate_all(config, scenario_ids=["all"])
            svg_text = pr.render_svg(config, mods, scens)
            self._send_bytes(
                HTTPStatus.OK,
                svg_text.encode("utf-8"),
                "image/svg+xml; charset=utf-8",
                {"Content-Disposition": 'inline; filename="bach_core_roofline.svg"'},
            )
            return

        if path.startswith("/api/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown API endpoint '{path}'."})
            return

        self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        body, err = self._read_json_body()
        if err is not None or body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": err or "Invalid request body."})
            return

        config = self.server.get_config_copy()

        if path == "/api/evaluate":
            status, payload = handle_evaluate_request(config, body)
            self._send_json(status, payload)
            return

        if path == "/api/dte-sweep":
            status, payload = handle_dte_sweep_request(config, body)
            self._send_json(status, payload)
            return

        if path == "/api/custom-module":
            status, payload = handle_custom_module_request(config, body)
            self._send_json(status, payload)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown API endpoint '{path}'."})


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="BachCore PPA Roofline Web Dashboard & Local Python API Server."
    )
    p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p.add_argument(
        "--config",
        type=Path,
        default=pr.DEFAULT_CONFIG_PATH,
        help=f"Path to JSON config (default: {pr.DEFAULT_CONFIG_PATH.name})",
    )
    p.add_argument(
        "--open",
        action="store_true",
        help="Open the dashboard automatically in the default web browser.",
    )
    p.add_argument(
        "--write-static-bootstrap",
        action="store_true",
        help="Generate web/static_bootstrap.json and exit without starting the server.",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if args.write_static_bootstrap:
        out = write_static_bootstrap(args.config, STATIC_BOOTSTRAP_PATH)
        print(f"Wrote static bootstrap JSON to {out}")
        return 0

    server = RooflineHTTPServer((args.host, args.port), config_path=args.config)
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    print(f"BachCore PPA Roofline Server running at {url}")
    print(f"Config: {server.config_path}")
    print("Press Ctrl+C to stop.")

    if args.open:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
