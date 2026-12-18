#!/usr/bin/env python3

import argparse
import base64
from contextlib import nullcontext
from copy import deepcopy
import fcntl
import hashlib
import ipaddress
import os
import sys
import html
import json
import logging
import re
import tempfile
import time
import threading
import traceback
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

LOGGER = logging.getLogger(__name__)

from ai.ai_packet import build_ai_packet, load_json
from ai.design_pipeline import create_confirmed_ai_packet
from ai.design_requirements import empty_design_requirements, requirements_summary, validate_design_requirements
from ai.envelope import (
    apply_reviewed_envelope_to_hourly_model,
    apply_reviewed_envelope_to_requirements,
    empty_envelope_library,
    empty_envelope_model,
    envelope_summary,
    migrate_legacy_envelope,
    validate_envelope_library,
    validate_envelope_model,
)
from ai.site_design_conditions import empty_site_design_conditions, site_design_conditions_summary, validate_site_design_conditions
from ai.hourly_loads import (
    build_hourly_load_model,
    calculate_hourly_load_report,
    design_day_summary,
    empty_design_day_scenarios,
    empty_hourly_load_model,
    empty_schedule_library,
    hourly_model_summary,
    schedule_library_summary,
    validate_design_day_scenarios,
    validate_hourly_load_model,
    validate_schedule_library,
)
from ai.cooling_readiness import assess_cooling_readiness
from ai.infiltration_gate import empty_infiltration_method_gate, gate_is_approved, validate_infiltration_method_gate
from ai.glazing_gate import empty_glazing_method_gate, gate_is_approved as glazing_gate_is_approved, validate_glazing_method_gate
from ai.shading_gate import empty_shading_method_gate, gate_is_approved as shading_gate_is_approved, validate_shading_method_gate
from ai.envelope_method_gates import (
    empty_ground_contact_method_gate,
    ground_contact_gate_is_approved,
    validate_ground_contact_method_gate,
    empty_dynamic_thermal_mass_method_gate,
    dynamic_thermal_mass_gate_is_approved,
    empty_solar_radiation_method_gate,
    solar_radiation_gate_is_approved,
)
from ai.solar_radiation import empty_solar_radiation_source
from ai.site_orientation import validate_site_orientation
from ai.room_coupling import (empty_room_coupling_method_gate, room_coupling_gate_fingerprint,
    room_coupling_gate_is_approved)
from ai.heating_gate import empty_heating_method_gate, heating_gate_fingerprint, heating_gate_is_approved, validate_heating_method_gate
from ai.moisture_loads import empty_moisture_method_gate, moisture_method_gate_is_approved, validate_moisture_method_gate
from ai import safety_factor_resolution
from ai.calculator_inputs import (
    assemble_calculator_inputs,
    empty_overrides,
    empty_project_context,
    materialize_cooling_payload,
    upsert_override,
    validate_overrides,
    validate_project_context,
)
from ai.research_cache import empty_research_cache, validate_cache, upsert_record
from ai.drawing_coverage import build_drawing_coverage
from ai.building_evidence import build_building_evidence
from ai.calculation_extraction import extract_calculation_input_evidence, normalise_for_hourly_model
from ai.evidence_fusion import build_evidence_fusion
from ai.calculator_draft import build_calculator_draft
from ai import component_interpretations
from ai import model_input_resolution as shared_model_inputs
from ai.benchmark_acceptance import engine_fingerprint as benchmark_engine_fingerprint
from backend import benchmark_service
from ai.benchmark_reporting import render_html as render_benchmark_html, render_csv as render_benchmark_csv
from ai.parity_harness import archie_results_from_heat_report, archie_results_from_hourly_load_report, render_markdown, validate_benchmark_case
from ai.thermal_model import build_thermal_evidence, build_thermal_model
from backend import draft_service
from backend import calculation_extraction_service
from backend import (drawing_tasks_service, room_use_resolution_service, room_inference_service,
    reviewer_room_geometry_service, ai_preliminary_service, au_ventilation_rules_service, job_service,
    calculation_service, page_inventory_service, page_extraction_service, ai_provider,
    result_status_service)
from backend import productization, skill_workflow_service
from backend import security
from ai.ahu_airside import (
    empty_ahu_systems,
    empty_air_side_method_gate,
    empty_air_side_model,
    air_side_gate_is_approved,
    validate_air_side_method_gate,
    validate_air_side_model,
    validate_ahu_systems,
)
from ai.plant_hydraulics import (
    empty_hydraulic_circuits,
    empty_plant_method_gate,
    empty_plant_systems,
    plant_gate_is_approved,
    validate_hydraulic_circuits,
    validate_plant_method_gate,
    validate_plant_systems,
)
from ai.annual_energy import (
    annual_gate_is_approved,
    empty_annual_calendar,
    empty_annual_method_gate,
    empty_annual_radiation,
    empty_annual_weather,
    validate_annual_calendar,
    validate_annual_method_gate,
    validate_annual_radiation,
    validate_annual_weather,
)
from ai.geometry_review import normalise_vision
from ai.reasoning_packet import create_reasoning_packet_from_vision
from pdf_pipeline.extractors import count_pdf_pages
from pdf_pipeline.review import create_review_packet, safe_folder_name
from pdf_pipeline.spatial_ocr import create_spatial_ocr


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
UPLOADS = ROOT / "output" / "uploads"
WEB_REVIEW = ROOT / "output" / "web_review"
PROJECTS_FILE = ROOT / "output" / "web_projects.json"
SERVER_HOST = "127.0.0.1"
ANALYSIS_VERSION = "drawing_set_coverage_v7"
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 250 * 1024 * 1024
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
PUBLIC_ASSET_SUFFIXES = {".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".woff", ".woff2", ".ttf", ".ico", ".html"}
ARTIFACT_CONTENT_TYPES = {
    ".pdf": "application/pdf", ".html": "text/html; charset=utf-8",
    ".json": "application/json", ".jsonl": "application/x-ndjson",
    ".zip": "application/zip", ".csv": "text/csv; charset=utf-8",
    ".txt": "text/plain; charset=utf-8", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
    ".webp": "image/webp", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


class CalculatorInputConflict(Exception):
    """Raised when a browser submits against a changed input revision."""

    def __init__(self, message, changed_sources=None):
        super().__init__(message)
        self.changed_sources = list(changed_sources or [])


# The browser closed the connection before the answer was sent.
CLIENT_GONE_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class ArchieHTTPServer(ThreadingHTTPServer):
    """The web server, quiet about browsers that leave before their answer is sent (a static file cut short)."""

    # A page load opens ~20 connections at once; the default queue of 5 dropped some on a busy machine (2026-11-27).
    request_queue_size = 128

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], CLIENT_GONE_ERRORS):
            return
        super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    """Explicit Archie routes only; never expose the repository as a web root."""

    def end_headers(self):
        if self.path == "/" or self.path.startswith("/frontend/"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self'; connect-src 'self'")
        super().end_headers()

    def _public_asset_path(self, path):
        requested = unquote(urlparse(path).path)
        if requested == "/":
            candidate = FRONTEND / "index.html"
        elif requested.startswith("/frontend/"):
            relative_path = requested.removeprefix("/frontend/")
            if not relative_path or "\x00" in relative_path:
                return None
            candidate = FRONTEND / relative_path
        else:
            return None
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(FRONTEND.resolve())
        except (OSError, ValueError):
            return None
        if not resolved.is_file() or resolved.suffix.lower() not in PUBLIC_ASSET_SUFFIXES:
            return None
        return resolved

    def _identity(self):
        identity = getattr(self, "_archie_identity", None)
        if identity is None:
            identity = security.identity_from_headers(
                self.headers, client_host=self.client_address[0], configuration=security.config(),
            )
            self._archie_identity = identity
        return identity

    def _request_payload_for_auth(self):
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            return {}
        try:
            return read_json_body(self)
        except Exception:
            return {}

    def _project_id_for_request(self):
        member_route = re.fullmatch(r"/api/projects/([^/]+)/members", urlparse(self.path).path)
        if member_route:
            return unquote(member_route.group(1))
        query = parse_qs(urlparse(self.path).query)
        project_id = query.get("project_id", query.get("id", [""]))[0]
        if project_id:
            return project_id
        payload = self._request_payload_for_auth()
        return str(payload.get("project_id") or payload.get("id") or "")

    def _require_api_access(self, *, write=False):
        identity = self._identity()
        if write:
            security.require_allowed_origin(self.headers, host=self.headers.get("Host", ""), configuration=security.config())
        project_id = self._project_id_for_request()
        if not project_id:
            return identity
        try:
            project = project_by_id(project_id)
        except ValueError as error:
            raise security.SecurityError("Project access denied.") from error
        required_role = "editor" if write else "viewer"
        if (self.path.startswith("/api/project-export") or urlparse(self.path).path == "/api/job-delete"
                or re.fullmatch(r"/api/projects/[^/]+/members", urlparse(self.path).path)):
            required_role = "owner"
        security.require_project_role(project, identity, required_role)
        return identity

    def _send_security_error(self, error, status=403):
        self.send_json({"error": "Request denied.", "code": "access_denied"}, status)

    def do_HEAD(self):
        if not self._public_asset_path(self.path):
            return self.send_error(404, "Not found")
        return super().do_HEAD()

    def send_head(self):
        # WebKit requires byte ranges to seek through a scroll-driven video.
        self._video_bytes_remaining = None
        path = Path(self.translate_path(self.path))
        if path.suffix.lower() != ".mp4" or not path.is_file():
            return super().send_head()

        source = path.open("rb")
        size = path.stat().st_size
        start, end = 0, size - 1
        range_header = self.headers.get("Range")
        partial = False
        # Ignore unsupported/malformed ranges; serve the full representation.
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header or "")
        if match and any(match.groups()):
            first, last = match.groups()
            if first:
                start = int(first)
                end = min(int(last), size - 1) if last else size - 1
            else:
                start = max(0, size - int(last))
            if start >= size or end < start:
                source.close()
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            partial = True

        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Last-Modified", self.date_time_string(path.stat().st_mtime))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        source.seek(start)
        self._video_bytes_remaining = end - start + 1
        return source

    def copyfile(self, source, outputfile):
        remaining = getattr(self, "_video_bytes_remaining", None)
        if remaining is None:
            return super().copyfile(source, outputfile)
        while remaining > 0:
            chunk = source.read(min(64 * 1024, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)

    def do_GET(self):
        if self.path == "/":
            return self.send_file(FRONTEND / "index.html", "text/html")
        if self.path == "/api/me":
            try:
                identity = self._require_api_access()
            except security.SecurityError as error:
                return self._send_security_error(error, 401)
            return self.send_json({"subject": identity.subject, "email": identity.email, "development": identity.development})
        if self.path == "/api/projects":
            try:
                identity = self._require_api_access()
            except security.SecurityError as error:
                return self._send_security_error(error, 401)
            return self.send_json(project_list(identity=identity))
        if re.fullmatch(r"/api/projects/[^/]+/members", urlparse(self.path).path):
            try:
                self._require_api_access()
                return self.send_json(api_project_members(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
        if self.path.startswith("/api/artifact"):
            try:
                self._require_api_access()
                return self.send_artifact()
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception:
                return self.send_json({"error": "Artifact is unavailable.", "code": "artifact_unavailable"}, 404)
        if self.path.startswith("/api/"):
            try:
                self._require_api_access()
            except security.SecurityError as error:
                return self._send_security_error(error, 401)
        if urlparse(self.path).path == "/api/job-calculation":
            try:
                return self.send_json(api_calculation_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/thermal-audit":
            try:
                from backend.thermal_audit_service import read_audit
                query = parse_qs(urlparse(self.path).query)
                project = project_by_id(query.get("project_id", [""])[0])
                return self.send_json(read_audit(project["review_dir"], int(query.get("month", ["1"])[0]),
                                                 int(query.get("hour", ["15"])[0])))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except (ValueError, KeyError, TypeError):
                return self.send_json({"error": "Thermal audit unavailable or invalid month/hour.", "code": "thermal_audit_unavailable"}, 400)
            except Exception:
                LOGGER.exception("Thermal audit read failed")
                return self.send_json({"error": "Thermal audit is unavailable.", "code": "thermal_audit_failed"}, 500)
        if urlparse(self.path).path == "/api/quick-fix":
            try:
                return self.send_json(api_quick_fix(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/result-status":
            try:
                return self.send_json(api_result_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/ai-usage":
            try:
                return self.send_json(api_ai_usage(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/phase1-supervisor":
            try:
                return self.send_json(api_phase1_supervisor(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/drawing-tasks":
            try:
                return self.send_json(api_drawing_tasks_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/page-extraction":
            try:
                return self.send_json(api_page_extraction_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/page-reading":
            try:
                return self.send_json(api_page_reading_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/job-status":
            try:
                with ai_preliminary_service.status_poll():
                    return self.send_json(api_job_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/new-job":
            try:
                return self.send_json(api_new_job_status(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/job-check":
            try:
                return self.send_json(api_job_check(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/page-thumbnail":
            try:
                return self.send_file(page_thumbnail(self), "image/png")
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception:
                return self.send_json({"error": "Page preview is unavailable.", "code": "page_thumbnail_unavailable"}, 404)
        if urlparse(self.path).path == "/api/job-plan":
            try:
                with ai_preliminary_service.status_poll():
                    return self.send_json(api_job_plan(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path in {"/api/setpoint-comparison", "/api/heating-summary", "/api/job-summary", "/api/result-label",
                                        "/api/ac-design-input", "/api/assumption-range", "/api/architect-questions", "/api/unit-sizes"}:
            try:
                handler = {"/api/setpoint-comparison": api_setpoint_comparison, "/api/heating-summary": api_heating_summary,
                           "/api/job-summary": api_job_summary, "/api/result-label": api_result_label, "/api/ac-design-input": api_ac_design_input,
                           "/api/assumption-range": api_assumption_range,
                           "/api/architect-questions": api_architect_questions, "/api/unit-sizes": api_unit_sizes}[urlparse(self.path).path]
                poll = urlparse(self.path).path in {"/api/job-summary", "/api/result-label"}
                with ai_preliminary_service.status_poll() if poll else nullcontext():
                    return self.send_json(handler(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path.startswith("/api/audit-log"):
            try:
                return self.send_json(api_audit_log(self))
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path.startswith("/api/report-package"):
            try:
                return self.send_json(api_report_package(self))
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path.startswith("/api/room-use-resolution"):
            try:
                return self.send_json(api_room_use_resolution(self))
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path.startswith("/api/reviewer-room-geometry"):
            try:
                return self.send_json(api_reviewer_room_geometry(self))
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path.startswith("/api/ai-preliminary-model"):
            try:
                return self.send_json(api_ai_preliminary_model(self))
            except Exception as error:
                return self.send_json({"error": str(error)}, 400)
        if self.path.startswith("/api/skill-workflow"):
            try:
                return self.send_json(api_skill_workflow(self))
            except Exception as error:
                LOGGER.exception("skill workflow GET failed")
                return self.send_json(product_error(error), 400)
        if self._public_asset_path(self.path):
            return super().do_GET()
        return self.send_error(404, "Not found")

    def do_POST(self):
        if self.path.startswith("/api/"):
            try:
                self._require_api_access(write=True)
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
        if urlparse(self.path).path == "/api/job-calculation":
            try:
                return self.send_json(api_start_calculation(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/phase1-supervisor":
            try:
                return self.send_json(api_phase1_supervisor(self, save=True))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/drawing-tasks":
            try:
                return self.send_json(api_drawing_tasks(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/page-extraction":
            try:
                return self.send_json(api_page_extraction(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/page-reading":
            try:
                return self.send_json(api_page_reading(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/new-job":
            try:
                return self.send_json(api_start_new_job(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/job-start":
            try:
                return self.send_json(api_job_start(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/architect-questions":
            try:
                return self.send_json(api_save_architect_questions(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/quick-fix":
            try:
                return self.send_json(api_save_quick_fix(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path in {"/api/job-setup", "/api/room-area-override", "/api/room-height-override"}:
            try:
                return self.send_json(api_save_job(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/room-join":
            try:
                return self.send_json(api_room_join(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/project-archive":
            try:
                return self.send_json(api_project_archive(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if urlparse(self.path).path == "/api/job-delete":
            try:
                return self.send_json(api_delete_job(self))
            except security.SecurityError as error:
                return self._send_security_error(error, 403)
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if re.fullmatch(r"/api/projects/[^/]+/members", urlparse(self.path).path):
            try:
                return self.send_json(api_save_project_members(self))
            except Exception:
                return self.send_json({"error": "Project members could not be updated.", "code": "membership_update_failed"}, 400)
        if self.path == "/api/upload":
            return self.upload_pdf()
        if self.path == "/api/room-use-resolution":
            return self.save_room_use_resolution()
        if self.path == "/api/reviewer-room-geometry":
            try:
                return self.send_json(api_save_reviewer_room_geometry(self))
            except Exception as error:
                return self.send_json(product_error(error), 400)
        if self.path == "/api/ai-preliminary-model":
            return self.save_ai_preliminary_model()
        if self.path == "/api/skill-workflow":
            try:
                return self.send_json(api_save_skill_workflow(self))
            except Exception as error:
                LOGGER.exception("skill workflow POST failed")
                return self.send_json(product_error(error), 400)
        if self.path == "/api/report-package":
            return self.save_report_package()
        if self.path == "/api/project-export":
            return self.save_project_export()
        if self.path == "/api/project-import":
            return self.save_project_import()
        if self.path == "/process" and not security.config().production:
            return self.process_pdf()
        return self.send_error(404, "Not found")

    def do_OPTIONS(self):
        if not self.path.startswith("/api/"):
            return self.send_error(404, "Not found")
        try:
            security.require_allowed_origin(self.headers, host=self.headers.get("Host", ""), configuration=security.config())
        except security.SecurityError as error:
            return self._send_security_error(error, 403)
        self.send_response(204)
        self.end_headers()

    def upload_pdf(self):
        try:
            result = api_upload(self)
        except Exception as error:
            return self.send_json({"error": str(error)}, 400)
        self.send_json(result)

    def analyse_pdf(self):
        try:
            result = api_analyse(self)
        except Exception as error:
            return self.send_json({"error": str(error)}, 400)
        self.send_json(result)

    def save_room_use_resolution(self):
        try:
            result = api_save_room_use_resolution(self)
        except Exception as error:
            return self.send_json(product_error(error), 400)
        self.send_json(result)

    def save_ai_preliminary_model(self):
        try:
            result = api_save_ai_preliminary_model(self)
        except Exception as error:
            return self.send_json({"error": str(error)}, 400)
        self.send_json(result)

    def save_report_package(self):
        try:
            result = api_save_report_package(self)
        except Exception as error:
            return self.send_json(product_error(error), 400)
        self.send_json(result)

    def save_project_export(self):
        try:
            result = api_save_project_export(self)
        except Exception as error:
            return self.send_json(product_error(error), 400)
        self.send_json(result)

    def save_project_import(self):
        try:
            result = api_save_project_import(self)
        except Exception as error:
            return self.send_json(product_error(error), 400)
        self.send_json(result)

    def process_pdf(self):
        try:
            result = process_upload(self)
        except Exception as error:
            return self.send_html(error_page(error), 500)

        self.send_html(result_page(result))

    def translate_path(self, path):
        asset = self._public_asset_path(path)
        return str(asset) if asset else str(FRONTEND / "__not_found__")

    def send_file(self, path, content_type):
        body = path.read_bytes()
        self._send_body(200, content_type, body)

    def send_artifact(self):
        query = parse_qs(urlparse(self.path).query)
        project_id = query.get("project_id", [""])[0]
        artifact = query.get("artifact", [""])[0]
        if not project_id or not artifact:
            raise ValueError("Artifact reference is incomplete.")
        project = project_by_id(project_id)
        identity = self._identity()
        review_base = WEB_REVIEW.resolve()
        root = Path(project.get("review_dir", "")).resolve()
        if project_id != Path(project_id).name or root != review_base / project_id or not root.is_dir():
            raise ValueError("Artifact is unavailable.")
        # Only a relative path made of ordinary components may be resolved.
        # This also keeps control characters out of filesystem names and responses.
        if ("\\" in artifact or any(ord(char) < 32 or ord(char) == 127 for char in artifact)
                or any(part in {"", ".", ".."} for part in artifact.split("/"))):
            raise security.SecurityError("Artifact path rejected.")
        candidate = (root / artifact).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as error:
            raise security.SecurityError("Artifact path rejected.") from error
        # Viewers may use immutable report packages only. Raw evidence and PDFs
        # remain editor-only even when their artifact identifier is known.
        is_package = "report_packages" in candidate.relative_to(root).parts
        security.require_project_role(project, identity, "viewer" if is_package else "editor")
        if not candidate.is_file():
            raise ValueError("Artifact is unavailable.")
        content_type = ARTIFACT_CONTENT_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        self.send_file(candidate, content_type)

    def send_html(self, body, status=200):
        self._send_body(status, "text/html; charset=utf-8", body.encode("utf-8"))

    def send_json(self, data, status=200):
        if security.config().production and isinstance(data, dict) and data.get("error"):
            data = {"error": "Request could not be completed.", "code": data.get("code", "request_failed")}
        self._send_body(status, "application/json; charset=utf-8", json.dumps(data, indent=2).encode("utf-8"))

    def _send_body(self, status, content_type, body):
        """Send one response. A browser that has already gone (the page was closed, or a newer poll replaced this
        request) is not an error: the answer is dropped quietly. Raising here made every route's error handler try to
        send a 400 down the same closed connection, which printed two Broken pipe tracebacks per dropped request
        (2026-11-20)."""
        if getattr(self, "_client_gone", False):
            return None
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_common_headers()
            self.end_headers()
            self.wfile.write(body)
        except CLIENT_GONE_ERRORS:
            self._client_gone = True
            self.close_connection = True
        return None

    def send_common_headers(self):
        # Archie is same-origin.  Deliberately do not grant cross-origin access.
        return None


def awaiting_start(project):
    """True only for a new upload held for the Start button; a project without the field is an older, started job."""
    return project.get("start_status") == "awaiting_start"


def require_started(project):
    """Refuse paid AI work for a job still waiting on the check screen (400): only Start begins it. Older and started
    jobs pass."""
    if awaiting_start(project):
        raise ValueError("Press Start on the check screen first.")


def api_upload(request):
    filename, content = read_pdf_upload(request)
    if not filename:
        raise ValueError("No PDF was uploaded.")
    if Path(filename).suffix.lower() != ".pdf":
        raise ValueError("Upload must be a PDF.")

    UPLOADS.mkdir(parents=True, exist_ok=True)
    project_id = unique_project_id(filename)
    pdf_path = UPLOADS / f"{project_id}.pdf"
    pdf_path.write_bytes(content)

    now = timestamp()
    project = {
        "id": project_id,
        "name": Path(filename).name,
        "pdf": str(pdf_path),
        "pages": pdf_page_count(pdf_path),
        "size_bytes": len(content),
        "analysed": False,
        "start_status": "awaiting_start",
        "created_at": now,
        "updated_at": now,
    }
    identity = getattr(request, "_archie_identity", None)
    if identity is not None:
        project["owner_id"] = identity.subject
        project["memberships"] = []
    update_project(project)
    return upload_response(project)


def api_analyse(request):
    project = project_by_id(read_json_body(request).get("id", ""))
    return analysis_response(analyse_project(project))


def _rebuild_evidence_chain(project):
    """Build all derived PDF-evidence artifacts in one deterministic pass.

    Analysis used to stop after page coverage and building evidence, leaving
    calculation-input evidence and the calculator draft to a separate manual
    action. This helper writes only derived artifacts; authored hourly,
    schedule, envelope, context, and override files are not touched.
    """
    review_dir = Path(project["review_dir"])
    ai_input = load_json(review_dir / "ai_input.json")
    if not ai_input:
        raise ValueError("The reviewed packet does not contain ai_input.json.")
    # Initial analysis and page confirmation deliberately precede the optional
    # vision-response and geometry-review stages.  Those downstream artifacts
    # must therefore be represented as absent evidence, not treated as files
    # that must already exist before a user can confirm their page selection.
    def optional_artifact(name):
        path = review_dir / name
        return load_json(path) if path.exists() else {}

    spatial_ocr = optional_artifact("spatial_ocr.json")
    vector_geometry = optional_artifact("vector_geometry.json")
    vision_response = optional_artifact("vision_response.json")
    dimension_matches = optional_artifact("dimension_wall_matches.json")
    geometry_confirmation = optional_artifact("geometry_confirmation.json")

    coverage_path = review_dir / "drawing_coverage.json"
    coverage = write_drawing_coverage(coverage_path, build_drawing_coverage(ai_input, spatial_ocr, vector_geometry))
    building = build_building_evidence(ai_input, coverage, spatial_ocr, vision_response)
    building_path = review_dir / "building_evidence.json"
    building_path.write_text(json.dumps(building, indent=2), encoding="utf-8")
    calculation_evidence = extract_calculation_input_evidence(
        ai_input, coverage, spatial_ocr, vector_geometry, vision_response,
        building, dimension_matches, geometry_confirmation,
        site_orientation=optional_artifact("site_orientation.json"),
        solar_radiation_source=optional_artifact("solar_radiation_source.json"),
        solar_scenario_id=optional_artifact("solar_radiation_source.json").get("scenario_id", ""),
    )
    calculation_path = review_dir / "calculation_input_evidence.json"
    calculation_path.write_text(json.dumps(calculation_evidence, indent=2), encoding="utf-8")

    fusion = build_evidence_fusion(
        ai_input, coverage, building, spatial_ocr, vector_geometry,
        vision_response, dimension_matches, geometry_confirmation,
    )
    fusion["calculation_input_evidence"] = calculation_evidence
    fusion["fingerprint"] = hashlib.sha256(json.dumps(
        {key: value for key, value in fusion.items() if key != "fingerprint"},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    fusion_path = review_dir / "architect_evidence_fusion.json"
    fusion_path.write_text(json.dumps(fusion, indent=2), encoding="utf-8")

    thermal_evidence = build_thermal_evidence(ai_input, spatial_ocr, vision_response, coverage, building)
    thermal_model = build_thermal_model(thermal_evidence)
    thermal_evidence_path = review_dir / "thermal_evidence.json"
    thermal_model_path = review_dir / "thermal_model.json"
    thermal_evidence_path.write_text(json.dumps(thermal_evidence, indent=2), encoding="utf-8")
    thermal_model_path.write_text(json.dumps(thermal_model, indent=2), encoding="utf-8")
    draft = build_calculator_draft(
        thermal_model, building, coverage,
        source_artifacts={
            name: str(review_dir / f"{name}.json")
            for name in ("thermal_model", "building_evidence", "drawing_coverage", "thermal_evidence")
        },
        thermal_evidence=thermal_evidence,
        evidence_fusion=fusion,
        calculation_input_evidence=calculation_evidence,
        room_registry=reviewer_room_geometry_service.current_artifact_input(review_dir),
    )
    draft_path = review_dir / "calculator_draft.json"
    draft_path.write_text(json.dumps(draft, indent=2), encoding="utf-8")
    interpretations_path = review_dir / "component_interpretations.json"
    interpretations = component_interpretations.build_artifact(
        load_json(interpretations_path) if interpretations_path.exists() else {}, fusion=fusion,
        calculation_evidence=calculation_evidence, calculator_draft=draft,
    )
    interpretations_path.write_text(json.dumps(interpretations, indent=2), encoding="utf-8")

    project.update({
        "drawing_coverage": str(coverage_path),
        "building_evidence": str(building_path),
        "calculation_input_evidence": str(calculation_path),
        "evidence_fusion": str(fusion_path),
        "architect_evidence_fusion": str(fusion_path),
        "thermal_evidence": str(thermal_evidence_path),
        "thermal_model": str(thermal_model_path),
        "calculator_draft": str(draft_path),
        "component_interpretations": str(interpretations_path),
    })
    return {"coverage": coverage, "building": building, "calculation_input_evidence": calculation_evidence,
            "fusion": fusion, "thermal_model": thermal_model, "calculator_draft": draft,
            "component_interpretations": interpretations}


def analyse_project(project, review_dir=None, *, app=None, persist_project=True, start_ai: bool = True):
    pdf_path = Path(project["pdf"])
    review_dir = Path(review_dir) if review_dir is not None else WEB_REVIEW / project["id"]
    result = create_review_packet(pdf_path, review_dir, include_structure=True)
    from backend.job_runner import checkpoint
    checkpoint()

    packet = load_json(result["packet"])
    ai_output = Path(result["review_dir"]) / "ai_input.json"
    # The derived evidence chain consumes spatial OCR immediately.  Create it
    # before rebuilding the chain, rather than waiting for a later page-review
    # action to produce it.
    spatial_path = create_spatial_ocr(result["packet"], review_dir / "spatial_ocr.json")
    spatial_ocr = dict(load_json(spatial_path), source=str(spatial_path))
    ai_input = build_ai_packet(packet, spatial_ocr=spatial_ocr)
    ai_output.write_text(json.dumps(ai_input, indent=2), encoding="utf-8")

    project.update(
        {
            "analysed": True,
            "review_dir": result["review_dir"],
            "packet": result["packet"],
            "html": result["html"],
            "ai_input": str(ai_output),
            "spatial_ocr": str(spatial_path),
            "pages": result["kept_count"],
            "relevant": result["primary_count"],
            "analysis_version": ANALYSIS_VERSION,
            "updated_at": timestamp(),
        }
    )
    _rebuild_evidence_chain(project)
    # The reviewed workflow remains unchanged. This only records an isolated
    # preliminary provider state when the project has explicitly opted in.
    app = app or sys.modules[__name__]
    checkpoint()
    # Positional, so the stand-ins tests put in its place keep working; False holds the provider until Start.
    ai_preliminary_service.after_pdf_analysis(app, project, start_ai)
    if persist_project:
        app.update_project(project)
    # The skills review is the normal AI-assisted PDF review path. It is
    # automatically started only when project-local consent already exists;
    # the consent endpoint starts it when consent is granted later.
    from backend import skill_workflow_service
    checkpoint()
    # start_ai=False is a new upload held until the user presses Start: the free local read is done, no AI starts.
    if start_ai:
        skill_workflow_service.start_after_analysis(app, project)
        # Pass 1 of the PDF review: every page read by the AI (switched off per job or by ARCHIE_PAGE_READING=off).
        page_inventory_service.start_after_analysis(app, project)
    return project


def selected_pages(project):
    """Pages in the saved page selection (reviewed_decisions.json), or None before any selection is saved."""
    path = Path(project.get("review_dir") or "") / "reviewed_decisions.json"
    if not project.get("review_dir") or not path.exists():
        return None
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("pages", [])
    except (OSError, ValueError, AttributeError):
        return None
    return sorted({row["page"] for row in rows if isinstance(row, dict) and isinstance(row.get("page"), int)})



def save_page_decisions(project, data):
    """Save the confirmed page choice and rebuild the evidence that depends on it (also run by page_preparation_service)."""
    if not project.get("packet"):
        raise ValueError("Analyse the PDF before saving page decisions.")

    review_dir = Path(project["review_dir"])
    decisions_path = review_dir / "reviewed_decisions.json"
    decisions = {
        "source_pdf": data.get("source_pdf", project["name"]),
        "reviewed_at": data.get("reviewed_at", timestamp()),
        "pages": data.get("pages", []),
    }
    decisions_path.write_text(json.dumps(decisions, indent=2), encoding="utf-8")
    requirements_path = review_dir / "design_requirements.json"
    if requirements_path.exists():
        requirements_path.unlink()

    pipeline = create_confirmed_ai_packet(
        project["packet"],
        decisions_path,
        review_dir / "ai_input.json",
    )

    project["decisions"] = str(decisions_path)
    stale_keys = [
        "page_triage", "page_triage_validation", "page_triage_ai_input", "page_triage_packet",
        "ai_input", "spatial_ocr", "vector_geometry",
        "wall_classification", "wall_classification_validation", "wall_classification_packet",
        "wall_classification_candidate_review", "dimension_wall_matches", "candidate_review",
        "dimension_review_packet", "vision_response", "vision_validation", "coordinate_review",
        "geometry_confirmation", "reasoning_packet", "design_requirements", "drawing_coverage",
        "thermal_evidence", "thermal_model", "building_evidence", "heat_load_report", "ventilation_report", "parity_report",
    ]
    for key in stale_keys:
        project.pop(key, None)
    project["ai_input"] = pipeline["ai_input"]
    coverage_path = review_dir / "drawing_coverage.json"
    write_drawing_coverage(coverage_path, build_drawing_coverage(
        load_json(pipeline["ai_input"]),
        load_json(review_dir / "spatial_ocr.json"),
        load_json(review_dir / "vector_geometry.json"),
    ))
    project["drawing_coverage"] = str(coverage_path)
    building_path = review_dir / "building_evidence.json"
    building_path.write_text(json.dumps(build_building_evidence(load_json(pipeline["ai_input"]), load_json(coverage_path)), indent=2), encoding="utf-8")
    project["building_evidence"] = str(building_path)
    project["spatial_ocr"] = pipeline["spatial_ocr"]
    project["vector_geometry"] = pipeline["vector_geometry"]
    project["dimension_wall_matches"] = pipeline["dimension_wall_matches"]
    project["candidate_review"] = pipeline["candidate_review"]
    project["chatgpt_packet"] = pipeline["chatgpt_packet"]
    _rebuild_evidence_chain(project)
    # Page confirmation changes the source fingerprint. Requeue local room
    # inference immediately so downstream coverage follows the selected
    # evidence without adding another required contractor action.
    try:
        room_inference_service.post(sys.modules[__name__], project, {"action": "start"})
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        pass
    project["updated_at"] = timestamp()
    update_project(project, removed=[key for key in stale_keys if key not in project])
    return {
        "id": project["id"],
        "decisions_url": safe_link(decisions_path),
        "ai_input_url": safe_link(pipeline["ai_input"]),
        "chatgpt_packet": link_pipeline_files(pipeline["chatgpt_packet"]),
    }


def api_save_vision_response(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    raw_json = data.get("vision_json")
    if raw_json is None:
        raw_json = data.get("json")
    if raw_json is None:
        raw_json = data.get("vision_response")
    if raw_json is None:
        raise ValueError("Paste the ChatGPT vision JSON before submitting.")

    prior_project = deepcopy(project)
    prior_response_path = existing_path(project.get("vision_response"), Path(project["review_dir"]) / "vision_response.json")
    previous_response = prior_response_path.read_bytes() if prior_response_path else None
    result = save_project_vision_response(
        project, raw_json, data.get("source_label", "manual_chatgpt"),
        model_note=data.get("model_note", ""),
        attached_pages=data.get("attached_pages", data.get("pages_attached", [])),
        defer_outcome=True,
    )
    response_path = Path(result["vision_response_path"])
    try:
        project["vision_response"] = result["vision_response_path"]
        project["vision_validation"] = result["vision_validation_path"]
        project["coordinate_review"] = result["coordinate_review_path"]
        if result.get("geometry_confirmation_path"):
            project["geometry_confirmation"] = result["geometry_confirmation_path"]
        project["reasoning_packet"] = result["reasoning_packet_raw"]
        _rebuild_evidence_chain(project)
        project["updated_at"] = timestamp()
        update_project(project)
        result["attempt"] = _finalize_vision_attempt(project, result["attempt"], outcome="accepted",
            detail="Reply parsed and the full evidence chain was rebuilt.",
            result_counts=result.get("attempt", {}).get("result_counts", {}))
    except Exception as error:
        if previous_response is None:
            response_path.unlink(missing_ok=True)
        else:
            temporary = response_path.with_name(response_path.name + ".restore.tmp")
            temporary.write_bytes(previous_response)
            temporary.replace(response_path)
        project.clear()
        project.update(prior_project)
        _finalize_vision_attempt(project, result.get("attempt", {}), outcome="rejected", detail=str(error))
        raise
    result["response"]["attempt"] = result.get("attempt")
    return result["response"]


def api_start_without_ai_evidence(request):
    data = read_json_body(request)
    return start_without_ai_evidence(project_by_id(data.get("project_id") or data.get("id", "")))


def start_without_ai_evidence(project):
    """Build the reviewed workspace while recording that no AI reply was used (also run by page_preparation_service)."""
    review_dir = Path(project["review_dir"])
    vision_path = existing_path(project.get("vision_response"), review_dir / "vision_response.json")
    if vision_path and vision_path.is_file():
        existing = load_json(vision_path)
        no_ai = existing.get("evidence_source") == "none"
        if not project.get("reasoning_packet"):
            prior_project = deepcopy(project)
            try:
                project["vision_response"] = str(vision_path)
                project["vision_validation"] = str(review_dir / "vision_validation.json")
                project["coordinate_review"] = str(review_dir / "coordinate_review.json")
                geometry_path = review_dir / "geometry_confirmation.json"
                if geometry_path.exists():
                    project["geometry_confirmation"] = str(geometry_path)
                reasoning = rebuild_reasoning_packet(project, review_dir / "design_requirements.json")
                project["reasoning_packet"] = reasoning["reasoning_packet_raw"]
                _rebuild_evidence_chain(project)
                project["updated_at"] = timestamp()
                update_project(project)
                response = reasoning["response"]
            except Exception:
                project.clear()
                project.update(prior_project)
                raise
        else:
            response = {}
        return {**response, "id": project["id"],
                "status": "already_started_without_ai" if no_ai else "real_reply_preserved",
                "has_reasoning_packet": bool(project.get("reasoning_packet")),
                "requirements": response.get("requirements", empty_design_requirements()),
                "requirements_readiness": response.get("requirements_readiness", {})}

    marker = {"evidence_source": "none", "evidence_note": "No AI reply — started without AI evidence"}
    result = save_project_vision_response(project, marker, source_label="no_ai_evidence",
        model_note="No AI reply — started without AI evidence", attached_pages=[], defer_outcome=True)
    prior_project = deepcopy(project)
    try:
        project["vision_response"] = result["vision_response_path"]
        project["vision_validation"] = result["vision_validation_path"]
        project["coordinate_review"] = result["coordinate_review_path"]
        if result.get("geometry_confirmation_path"):
            project["geometry_confirmation"] = result["geometry_confirmation_path"]
        project["reasoning_packet"] = result["reasoning_packet_raw"]
        _rebuild_evidence_chain(project)
        project["updated_at"] = timestamp()
        update_project(project)
        attempt = _finalize_vision_attempt(project, result["attempt"], outcome="no_ai_evidence",
            detail="No AI reply — started without AI evidence; reviewers can add a real reply later.",
            result_counts=result.get("attempt", {}).get("result_counts", {}))
    except Exception as error:
        response_path = Path(result["vision_response_path"])
        response_path.unlink(missing_ok=True)
        project.clear()
        project.update(prior_project)
        _finalize_vision_attempt(project, result.get("attempt", {}), outcome="rejected", detail=str(error))
        raise
    return {**result["response"], "status": "created_without_ai_evidence", "has_reasoning_packet": True,
            "attempt": attempt, "requirements": result["response"].get("requirements", empty_design_requirements()),
            "requirements_readiness": result["response"].get("requirements_readiness", {})}



def api_site_design_conditions(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    path = Path(project["review_dir"]) / "site_design_conditions.json"
    conditions = load_json(path) if path.exists() else empty_site_design_conditions()
    return {
        "id": project["id"],
        "site_design_conditions": conditions,
        "readiness": site_design_conditions_summary(conditions),
        "url": safe_link(path) if path.exists() else "",
    }


def api_save_site_design_conditions(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    if not project.get("review_dir"):
        raise ValueError("Analyse the PDF before saving site design conditions.")
    conditions = validate_site_design_conditions(data.get("site_design_conditions", data.get("conditions", data)))
    path = Path(project["review_dir"]) / "site_design_conditions.json"
    path.write_text(json.dumps(conditions, indent=2), encoding="utf-8")
    project["site_design_conditions"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return {
        "id": project["id"],
        "site_design_conditions": conditions,
        "readiness": site_design_conditions_summary(conditions),
        "url": safe_link(path),
    }


def hourly_paths(project):
    review_dir = Path(project["review_dir"])
    return {
        "requirements": review_dir / "design_requirements.json",
        "schedules": review_dir / "schedule_library.json",
        "scenarios": review_dir / "design_day_scenarios.json",
        "model": review_dir / "hourly_load_model.json",
        "report": review_dir / "hourly_load_report.json",
        "heating_report": review_dir / "hourly_heating_load_report.json",
        "coverage": review_dir / "drawing_coverage.json",
        "thermal_evidence": review_dir / "thermal_evidence.json",
        "thermal_model": review_dir / "thermal_model.json",
        "envelope_library": review_dir / "envelope_library.json",
        "envelope_model": review_dir / "envelope_model.json",
        "calculator_draft": review_dir / "calculator_draft.json",
        "research_cache": review_dir / "research_cache.json",
        "value_resolution": review_dir / "value_resolution.json",
        "evidence_fusion": review_dir / "architect_evidence_fusion.json",
        "calculation_input_evidence": review_dir / "calculation_input_evidence.json",
        "project_context": review_dir / "project_context.json",
        "calculator_input_overrides": review_dir / "calculator_input_overrides.json",
        "calculator_input_set": review_dir / "calculator_input_set.json",
        "calculator_input_sets": review_dir / "calculator_input_sets",
        "infiltration_method_gate": review_dir / "infiltration_method_gate.json",
        "internal_moisture_method_gate": review_dir / "internal_moisture_method_gate.json",
        "glazing_method_gate": review_dir / "glazing_method_gate.json",
        "shading_method_gate": review_dir / "shading_method_gate.json",
        "ground_contact_method_gate": review_dir / "ground_contact_method_gate.json",
        "dynamic_thermal_mass_method_gate": review_dir / "dynamic_thermal_mass_method_gate.json",
        "solar_radiation_method_gate": review_dir / "solar_radiation_method_gate.json",
        "solar_radiation_source": review_dir / "solar_radiation_source.json",
        "site_orientation": review_dir / "site_orientation.json",
        "site_location_resolution": review_dir / "site_location_resolution.json",
        "site_design_weather_resolution": review_dir / "site_design_weather_resolution.json",
        "room_use_resolution": review_dir / "room_use_resolution.json",
        "room_inference_job": review_dir / "room_inference_job.json",
        "internal_gains_resolution": review_dir / "internal_gains_resolution.json",
        "thermal_surface_resolution": review_dir / "thermal_surface_resolution.json",
        "room_to_room_coupling_method_gate": review_dir / "room_to_room_coupling_method_gate.json",
        "heating_method_gate": review_dir / "heating_method_gate.json",
        "ahu_systems": review_dir / "ahu_systems.json",
        "air_side_model": review_dir / "air_side_model.json",
        "air_side_method_gate": review_dir / "air_side_method_gate.json",
        "ahu_report": review_dir / "hourly_ahu_load_report.json",
        "plant_systems": review_dir / "plant_systems.json",
        "hydraulic_circuits": review_dir / "hydraulic_circuits.json",
        "plant_method_gate": review_dir / "plant_method_gate.json",
        "plant_report": review_dir / "hourly_plant_load_report.json",
        "annual_weather": review_dir / "annual_weather.json",
        "annual_calendar": review_dir / "annual_calendar.json",
        "annual_radiation": review_dir / "annual_radiation.json",
        "annual_method_gate": review_dir / "annual_method_gate.json",
        "annual_report": review_dir / "annual_energy_report.json",
        "exception_decisions": review_dir / "exception_decisions.json",
        "component_interpretations": review_dir / "component_interpretations.json",
        "airflow_resolution": review_dir / "airflow_resolution.json",
        "ahu_resolution": review_dir / "ahu_resolution.json",
        "plant_resolution": review_dir / "plant_resolution.json",
        "plant_preliminary_model": review_dir / "plant_preliminary_model.json",
        "plant_preliminary_report": review_dir / "hourly_ai_preliminary_plant_load_report.json",
        "safety_factor_resolution": review_dir / "safety_factor_resolution.json",
    }


def _load_json_or(path, default=None):
    path = Path(path)
    return load_json(path) if path.exists() else ({} if default is None else deepcopy(default))


def product_error(error):
    """Return the common actionable error envelope for Stage 12 endpoints."""
    if isinstance(error, CalculatorInputConflict):
        return {
            "error": str(error), "code": "calculator_input_conflict", "message": str(error),
            "affected_artifact": "calculator_input_set.json", "remediation": "Reload the project and assemble inputs again.",
            "retryable": True, "changed_sources": error.changed_sources,
        }
    message = str(error)
    code = "project_productization_error"
    if "unsafe path" in message.lower() or "hash mismatch" in message.lower():
        code = "project_archive_invalid"
    elif "stale" in message.lower():
        code = "report_stale"
    return {"error": message, "code": code, "message": message, "affected_artifact": "", "remediation": "Review the project health details and resolve the listed issue.", "retryable": False, "changed_sources": []}


def _product_artifacts(project):
    paths = hourly_paths(project)
    root = Path(project["review_dir"])
    return paths, root



def api_audit_log(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    if not project.get("review_dir"):
        return {"id": project["id"], "events": [], "chain_valid": True, "artifact_url": ""}
    root = Path(project["review_dir"])
    try:
        limit = min(1000, max(1, int(query.get("limit", [200])[0])))
        offset = max(0, int(query.get("offset", [0])[0]))
    except (TypeError, ValueError):
        limit, offset = 200, 0
    filters = {"action": query.get("action", [""])[0], "target": query.get("target", [""])[0], "affected_id": query.get("affected_id", [""])[0]}
    events = productization.read_audit_events(root, **filters, limit=limit, offset=offset)
    total = len(productization.read_audit_events(root, **filters, limit=100000))
    return {"id": project["id"], "events": events, "event_total": total, "offset": offset, "limit": limit, "has_more": offset + len(events) < total, "chain_valid": productization.validate_audit_chain(root), "artifact_url": safe_link(root / "audit_log.jsonl") if (root / "audit_log.jsonl").exists() else ""}


def _job_report_inputs(project):
    """The job's own final load, the one the Results page shows, and its freshness as the job judges it. Jobs from
    the drawings never have the engineer workflow's cooling report, so packaging that one always failed (set 16,
    2026-11-07: "No cooling report exists to package")."""
    from backend import ai_preliminary_service, job_service
    files = {key: Path(value) for key, value in ai_preliminary_service._paths(project).items() if isinstance(value, (str, Path))}
    files["ahu_preliminary_report"] = Path(project["review_dir"]) / "hourly_ai_preliminary_ahu_load_report.json"
    report_path = files["report"]
    state = job_service.status(sys.modules[__name__], project)
    current_result = bool(state.get("results_ready") and not state.get("result_stale"))
    stale = ([] if current_result and report_path.exists() else
             ["the final load is out of date; update it first"] if report_path.exists() else ["the final load has not been calculated"])
    return files, Path(project["review_dir"]), report_path, (report_path if not stale else None), stale


def _job_report_details(project, stale_reasons):
    """What the Results page shows, for the contractor's report: the final load, design basis, components, rooms,
    months and what is still assumed."""
    from collections import Counter
    from backend import job_plan_service, result_label_service, result_status_service
    web = sys.modules[__name__]
    plan = job_plan_service.get(web, project)
    report = plan.get("final_report") or {}
    result_label = result_label_service.label(project, status=plan.get("status") or {})
    peak = report.get("included_scope_peak") or {}
    setup = job_service.job_setup(project)
    basis = (report.get("design_conditions_basis") or {}).get("design_day") or {}
    seasonal = report.get("seasonal") or {}
    months = []
    for row in seasonal.get("months") or []:
        hours = row.get("hourly_kw") or []
        if hours:
            best = max(range(len(hours)), key=lambda hour: hours[hour])
            months.append({"month": row.get("month", ""), "kw": hours[best], "hour": best})
    rooms = sorted(({"name": row.get("display_name") or row["name"], "level": row.get("level") or "", "area_m2": row.get("area_m2"), "kw": row["final_kw"],
                     "w_m2": row.get("final_w_m2")} for row in plan.get("rooms", []) if row.get("final_kw") is not None),
                   key=lambda row: (-row["kw"], row["name"]))
    cooled = {row["name"] for row in rooms}
    # Not cooled: by the room's use, or marked not cooled on the quick-fix screen (then left out of the calculation).
    not_cooled = sorted({row.get("display_name") or row["name"] for row in plan.get("rooms", [])
                         if (row.get("kind") == "not_cooled" or (row.get("kind") == "comfort" and row.get("included") is False))
                         and (row.get("display_name") or row["name"]) not in cooled})
    items = result_status_service.gather(web, project).get("items", [])
    counts = Counter(item.get("text", "") for item in items if item.get("text"))
    household = peak.get("household_counted_once") or {}
    from backend import contractor_report
    contractor = _contractor_details(project, plan, peak)
    from backend import heating_summary_service
    heating = heating_summary_service.get(web, project)
    design_basis = (f"Summer design days for {basis.get('location', 'the site')}"
                    f"{', ' + basis['state'] if basis.get('state') else ''}, from {basis.get('source', 'the listed design data')}; "
                    "the 21st of each month calculated hour by hour with the site's sun.")
    return {
        "result_label": result_label,
        "name": setup.get("name") or str(project.get("name") or project["id"]).removesuffix(".pdf"),
        "address": setup.get("address") or plan.get("status", {}).get("found_site") or "",
        "status": report.get("status", "draft"), "generated_at": productization._now(),
        "total_kw": peak.get("final_design_total_kw", peak.get("design_total_kw")) or 0.0,
        "sensible_kw": peak.get("sensible_kw") or 0.0, "latent_kw": peak.get("latent_kw") or 0.0,
        "peak_month": peak.get("month", ""), "peak_hour": peak.get("hour", ""), "rooms_counted": len(rooms),
        "household_note": (f"The household of {household.get('people_counted')} people is counted once for the whole house."
                           if household.get("people_counted") else ""),
        "components": sorted(((key, round(value.get("total_kw") or 0.0, 2)) for key, value in (peak.get("components") or {}).items()
                              if isinstance(value, dict)), key=lambda row: -row[1]),
        "rooms": rooms, "not_cooled": not_cooled, "months": months,
        "assumptions": sorted(counts.items(), key=lambda row: (-row[1], row[0])),
        "exclusions": list(dict.fromkeys(f"{row.get('component')}: {row.get('reason')}"
                                         for row in report.get("known_exclusions") or [] if isinstance(row, dict))),
        "stale_reasons": stale_reasons,
        "heating": heating,
        **contractor,
        # The temperatures first: a contractor checks the design conditions before anything else (2026-11-15).
        "design_basis": " ".join(part for part in (contractor_report.design_conditions_text(contractor.get("design_conditions")),
                                                   design_basis) if part),
    }


def _contractor_details(project, plan, peak):
    """Unit sizes, the design day by the hour, the load by group and the values used, from the job's full hourly
    report and input set (the plan carries only a summary of them)."""
    from backend import ai_preliminary_service, ahu_resolution_service, contractor_report, setpoint_comparison_service
    paths = ai_preliminary_service._paths(project)
    full = load_json(paths["report"]) if paths["report"].exists() else {}
    input_set = load_json(paths["current_set"]) if paths["current_set"].exists() else {}
    ahu_paths = ahu_resolution_service._paths(project)
    ahu_report = load_json(ahu_paths["preliminary_report"]) if ahu_paths["preliminary_report"].exists() else {}
    ahu_resolution = load_json(ahu_paths["artifact"]) if ahu_paths["artifact"].exists() else {}
    plan_rooms = [row for row in plan.get("rooms", []) if isinstance(row, dict) and row.get("name")]
    room_values, equipment = contractor_report.room_values(input_set, plan_rooms)
    dwelling = ((input_set.get("room_use_resolution") or {}).get("dwelling_context") or {}).get("is_dwelling") is True
    return {
        "room_sizing": contractor_report.room_sizing(full, plan_rooms),
        "ducted": contractor_report.ducted(peak.get("final_design_total_kw", peak.get("design_total_kw")) or 0.0, dwelling),
        "design_day": contractor_report.design_day(full),
        "engineer_rooms": contractor_report.engineer_room_details(full, input_set, plan_rooms),
        # From the inputs this result was calculated from (not a newer input set), as the Results page shows it.
        "setpoint_comparison": setpoint_comparison_service.get(project, full=True),
        "ahu": contractor_report.ahu_results(ahu_report, full, input_set, plan_rooms, ahu_resolution, dwelling),
        "breakdown": contractor_report.breakdown(full["included_scope_peak"] if (full.get("included_scope_peak") or {}).get("components")
                                                 else peak),
        "room_values": room_values, "equipment": equipment,
        "envelope": contractor_report.envelope_values(input_set),
        "assumed": contractor_report.assumed(input_set),
        "sources": contractor_report.sources(full, dwelling),
        "design_conditions": contractor_report.design_conditions(full, input_set),
    }


def _report_package_inputs(project, report_type, source=""):
    if report_type == "cooling" and source == "job":
        return _job_report_inputs(project)
    paths, root = _product_artifacts(project)
    if report_type == "heating":
        report_path = paths["heating_report"]
        current = current_hourly_heating_load_report_path(project)
        stale = [] if current else (["heating report is stale"] if report_path.exists() else ["heating report has not been calculated"])
    elif report_type == "annual":
        report_path = paths["annual_report"]
        current = current_annual_energy_report_path(project)
        stale = [] if current else (["annual report is stale"] if report_path.exists() else ["annual report has not been calculated"])
    elif report_type == "ahu":
        report_path = paths["ahu_report"]
        current = current_hourly_ahu_load_report_path(project)
        stale = [] if current else (["AHU report is stale"] if report_path.exists() else ["AHU report has not been calculated"])
    elif report_type == "plant":
        report_path = paths["plant_report"]
        current = current_hourly_plant_load_report_path(project)
        stale = [] if current else (["plant report is stale"] if report_path.exists() else ["plant report has not been calculated"])
    else:
        report_path = paths["report"]
        current = current_hourly_load_report_path(project)
        stale = [] if current else (["cooling report is stale"] if report_path.exists() else ["cooling report has not been calculated"])
    if report_type == "cooling" and report_path.exists():
        from backend import equipment_catalogue_service, page_extraction_service
        report = load_json(report_path)
        coverage = equipment_catalogue_service.resolve(project, page_extraction_service.rooms(project))
        if report.get("equipment_source_hash") != coverage["source_hash"]:
            stale.append("equipment catalogue or applicability evidence changed")
            current = None
    return paths, root, report_path, current, stale


def api_report_package(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    report_type = query.get("report_type", ["cooling"])[0]
    if report_type not in {"cooling", "heating", "annual", "ahu", "plant"}:
        raise ValueError("report_type must be cooling, heating, annual, ahu, or plant")
    _paths, root = _product_artifacts(project)
    package_root = root / "report_packages"
    packages = []
    if package_root.exists():
        for manifest_path in sorted(package_root.glob("*/manifest.json"), reverse=True):
            manifest = load_json(manifest_path)
            if manifest.get("report_type") == report_type:
                packages.append({"manifest": manifest, "artifact_url": safe_link(manifest_path.parent), "html_url": safe_link(manifest_path.parent / "report.html"), "pdf_url": safe_link(manifest_path.parent / "report.pdf")})
    return {"id": project["id"], "report_type": report_type, "packages": packages[:50]}


def api_save_report_package(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    report_type = data.get("report_type", "cooling")
    source = "job" if data.get("source") == "job" else ""
    paths, root, report_path, current, stale = _report_package_inputs(project, report_type, source)
    if not report_path.exists():
        raise ValueError("The final load must be calculated first." if source else f"No {report_type} report exists to package.")
    if stale and not data.get("allow_historical", False):
        raise ValueError(f"Cannot create a current package: {'; '.join(stale)}")
    if source == "job":
        details = _job_report_details(project, stale)
        result = productization.build_job_report_package(project, details, list(paths.values()), current=bool(current),
                                                         stale_reasons=stale)
        productization.append_audit_event(root, action="report_package_generated", target="cooling_report",
                                          related_fingerprint=result["manifest"]["report_fingerprint"], result="success")
        return {"id": project["id"], "report_type": report_type, "status": "current" if current and not stale else "historical",
                "package": result, "artifact_url": safe_link(Path(result["artifact_url"]) / "manifest.json"),
                "html_url": safe_link(result["html_path"]), "pdf_url": safe_link(result["pdf_path"]),
                "comparison_url": safe_link(result["comparison_path"])}
    report = load_json(report_path)
    if current and not source and not report.get("input_fingerprints", {}).get("calculator_input_set_fingerprint"):
        raise ValueError("A current report package requires an immutable calculator-input snapshot.")
    artifact_paths = [path for path in paths.values() if Path(path).is_file()]
    if report_type == "annual":
        artifact_paths.extend(path for path in (report_path.with_name("annual_hourly_profile.csv"), report_path.with_name("annual_monthly_summary.csv")) if path.is_file())
    result = productization.build_report_package(project, paths, report_type, report, current=bool(current), stale_reasons=stale, artifact_paths=artifact_paths)
    productization.append_audit_event(root, action="report_package_generated", target=f"{report_type}_report", related_fingerprint=result["manifest"]["report_fingerprint"], new_fingerprint=result["package_fingerprint"], result="success")
    return {"id": project["id"], "report_type": report_type, "status": "current" if current and not stale else "historical", "package": result, "artifact_url": safe_link(Path(result["artifact_url"]) / "manifest.json"), "html_url": safe_link(result["html_path"]), "pdf_url": safe_link(result["pdf_path"])}


def api_save_project_export(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    result = productization.export_project(project)
    productization.append_audit_event(project["review_dir"], action="project_exported", target="project_archive", new_fingerprint=result["archive_fingerprint"], result="success")
    return {"id": project["id"], "status": "current", "archive_fingerprint": result["archive_fingerprint"], "manifest": result["manifest"], "artifact_url": safe_link(result["archive_path"])}


def api_save_project_import(request):
    data = read_json_body(request)
    encoded = data.get("archive_base64", "")
    if encoded:
        if len(encoded) > MAX_ARCHIVE_BYTES * 4 // 3 + 16_384:
            raise ValueError("Project archive exceeds the permitted size.")
        archive_bytes = base64.b64decode(encoded, validate=True)
    else:
        raise ValueError("Provide a project archive upload.")
    if len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise ValueError("Project archive exceeds the permitted size.")
    archive_hint = hashlib.sha256(archive_bytes).hexdigest()[:12]
    project_id = "imported-" + uuid.uuid4().hex
    destination = WEB_REVIEW
    imported = productization.import_project(archive_bytes, destination, project_id)
    project = {"id": project_id, "name": imported["project_name"], "review_dir": imported["review_dir"], "pdf": imported.get("source_pdf", ""), "analysed": True, "pages": 0, "relevant": 0, "created_at": timestamp(), "updated_at": timestamp(), "source_available": imported["source_available"]}
    identity = getattr(request, "_archie_identity", None)
    if identity is not None:
        project["owner_id"] = identity.subject
        project["memberships"] = []
    update_project(project)
    productization.append_audit_event(imported["review_dir"], action="project_imported", target="project_archive", new_fingerprint=archive_hint, result="success")
    return {"id": project_id, "project": project, "status": "imported", "source_available": imported["source_available"], "imported_artifacts": imported.get("imported_artifacts", []), "skipped_artifacts": imported.get("skipped_artifacts", []), "invalid_artifacts": imported.get("invalid_artifacts", []), "unavailable_sources": imported.get("unavailable_sources", []), "manifest": imported["archive_manifest"]}


def infiltration_gate_summary(gate):
    approved = gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "calculation_enabled": approved,
        "method_id": gate.get("method_id", ""),
        "message": "Approved for confirmed infiltration inputs." if approved else "Infiltration remains disabled until a named HVAC engineer approves this method gate.",
    }



def internal_moisture_gate_summary(gate):
    approved = moisture_method_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "calculation_enabled": True,
        "review_ready_enabled": approved,
        "method_id": gate.get("method_id", ""),
        "message": "Direct internal moisture gains may be included as cited inputs; the result remains draft until an HVAC engineer approves this method." if not approved else "The cited V1 internal moisture method is approved for its stated scope.",
    }


def api_internal_moisture_method_gate(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    path = hourly_paths(project)["internal_moisture_method_gate"]
    gate = validate_moisture_method_gate(load_json(path) if path.exists() else empty_moisture_method_gate())
    return artifact_response(project, "internal_moisture_method_gate", gate, internal_moisture_gate_summary(gate), path)


def glazing_gate_summary(gate):
    gate = validate_glazing_method_gate(gate)
    approved = glazing_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "message": "Reviewed glazing is eligible for manual-solar cooling calculations." if approved else "Glazing remains stored only until a named HVAC engineer approves this fixed method.",
        "method_id": gate["method_id"], "approval_status": gate["approval_status"],
    }



def api_save_infiltration_method_gate(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    gate = validate_infiltration_method_gate(data.get("infiltration_method_gate", data.get("gate", {})))
    gate["updated_at"] = timestamp()
    path = hourly_paths(project)["infiltration_method_gate"]
    write_artifact(path, gate)
    project["infiltration_method_gate"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "infiltration_method_gate", gate, infiltration_gate_summary(gate), path)


def api_save_internal_moisture_method_gate(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    gate = validate_moisture_method_gate(data.get("internal_moisture_method_gate", data.get("gate", {})))
    gate["updated_at"] = timestamp()
    path = hourly_paths(project)["internal_moisture_method_gate"]
    write_artifact(path, gate)
    project["internal_moisture_method_gate"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "internal_moisture_method_gate", gate, internal_moisture_gate_summary(gate), path)



def shading_gate_summary(gate):
    gate = validate_shading_method_gate(gate)
    approved = shading_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "message": "Confirmed geometric shading may replace the manual external shading factor." if approved else "Manual external shading remains the only available shading basis until a named HVAC engineer approves this method.",
        "method_id": gate["method_id"], "approval_status": gate["approval_status"],
    }


def api_shading_method_gate(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    path = hourly_paths(project)["shading_method_gate"]
    gate = load_json(path) if path.exists() else empty_shading_method_gate()
    return artifact_response(project, "shading_method_gate", gate, shading_gate_summary(gate), path)


def api_save_shading_method_gate(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    gate = validate_shading_method_gate(data.get("shading_method_gate", data.get("gate", {})))
    gate["updated_at"] = timestamp()
    path = hourly_paths(project)["shading_method_gate"]
    write_artifact(path, gate)
    project["shading_method_gate"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "shading_method_gate", gate, shading_gate_summary(gate), path)


def ground_contact_gate_summary(gate):
    gate = validate_ground_contact_method_gate(gate)
    approved = ground_contact_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "calculation_enabled": approved,
        "method_id": gate["method_id"],
        "message": "Ground-contact floors may calculate from cited temperatures." if approved else "Ground-contact floors remain excluded until this method is approved by a named HVAC engineer.",
    }




def advanced_gate_summary(gate, approved_message, blocked_message, checker):
    gate = checker(gate)
    approved = bool(gate and gate.get("approval_status") == "approved")
    return {
        "status": "approved" if approved else "placeholder",
        "calculation_enabled": approved,
        "method_id": gate.get("method_id", ""),
        "approval_status": gate.get("approval_status", "placeholder"),
        "message": approved_message if approved else blocked_message,
    }









def heating_gate_summary(gate):
    gate = validate_heating_method_gate(gate)
    approved = heating_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "calculation_enabled": True,
        "review_ready_enabled": approved,
        "method_id": gate["method_id"],
        "fingerprint": heating_gate_fingerprint(gate),
        "message": "Heating calculations are approved for complete scope." if approved else "Heating calculations are development/draft-only until a named HVAC engineer approves this method gate.",
    }





def air_side_gate_summary(gate):
    gate = validate_air_side_method_gate(gate)
    approved = air_side_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "approval_status": gate.get("approval_status", "placeholder"),
        "calculation_enabled": True,
        "review_ready_enabled": approved,
        "method_id": gate.get("method_id", ""),
        "fingerprint": gate.get("fingerprint", ""),
        "message": "AHU reports may be review-ready for complete inputs." if approved else "AHU reports remain draft-only until a named HVAC engineer approves this method gate.",
    }


def _ahu_artifacts(project):
    paths = hourly_paths(project)
    systems = validate_ahu_systems(load_json(paths["ahu_systems"]) if paths["ahu_systems"].exists() else empty_ahu_systems())
    model = validate_air_side_model(load_json(paths["air_side_model"]) if paths["air_side_model"].exists() else empty_air_side_model(), {row["ahu_id"] for row in systems["systems"]})
    gate = validate_air_side_method_gate(load_json(paths["air_side_method_gate"]) if paths["air_side_method_gate"].exists() else empty_air_side_method_gate())
    return paths, systems, model, gate








def _current_ahu_fingerprints(project):
    paths, systems, model, gate = _ahu_artifacts(project)
    current_room_report = current_hourly_load_report_path(project)
    return {
        "calculator_input_snapshot_fingerprint": _load_json_or(paths["calculator_input_set"]).get("input_fingerprint", ""),
        "hourly_load_report_fingerprint": productization.fingerprint(_load_json_or(current_room_report)) if current_room_report else "",
        "ahu_systems_fingerprint": productization.fingerprint(systems),
        "air_side_model_fingerprint": productization.fingerprint(model),
        "air_side_method_gate_fingerprint": gate.get("fingerprint", ""),
        "schedules_fingerprint": productization.fingerprint(_load_json_or(paths["schedules"])),
        "scenarios_fingerprint": productization.fingerprint(_load_json_or(paths["scenarios"])),
        "project_context_fingerprint": productization.fingerprint(_load_json_or(paths["project_context"])),
        "overrides_fingerprint": productization.fingerprint(_load_json_or(paths["calculator_input_overrides"])),
    }


def current_hourly_ahu_load_report_path(project):
    if not project.get("review_dir"):
        return None
    paths = hourly_paths(project)
    candidate = existing_path(project.get("ahu_report"), paths["ahu_report"])
    if not candidate:
        return None
    report = _load_json_or(candidate)
    saved = report.get("input_fingerprints", {})
    return candidate if saved and saved == _current_ahu_fingerprints(project) else None




def plant_gate_summary(gate):
    gate = validate_plant_method_gate(gate)
    approved = plant_gate_is_approved(gate)
    return {
        "status": "approved" if approved else "placeholder",
        "approval_status": gate.get("approval_status", "placeholder"),
        "calculation_enabled": True,
        "review_ready_enabled": approved,
        "method_id": gate.get("method_id", ""),
        "fingerprint": gate.get("fingerprint", ""),
        "message": "Cooling plant reports may be review-ready for complete inputs." if approved else "Cooling plant reports remain draft-only until a named HVAC engineer approves this method gate.",
    }


def _plant_artifacts(project):
    paths = hourly_paths(project)
    raw_ahu = load_json(paths["ahu_systems"]) if paths["ahu_systems"].exists() else empty_ahu_systems()
    ahu = validate_ahu_systems(raw_ahu)
    raw_circuits = load_json(paths["hydraulic_circuits"]) if paths["hydraulic_circuits"].exists() else empty_hydraulic_circuits()
    raw_plants = load_json(paths["plant_systems"]) if paths["plant_systems"].exists() else empty_plant_systems()
    # Validate plant references first, then validate circuits against those plant IDs.
    circuit_ids = {str(row.get("circuit_id", "")) for row in raw_circuits.get("circuits", []) if isinstance(row, dict)}
    plants = validate_plant_systems(raw_plants, {row["ahu_id"] for row in ahu["systems"]}, circuit_ids)
    circuits = validate_hydraulic_circuits(raw_circuits, {row["plant_id"] for row in plants["systems"]}, {row["ahu_id"] for row in ahu["systems"]})
    gate_path = paths["plant_method_gate"]
    gate = validate_plant_method_gate(load_json(gate_path) if gate_path.exists() else empty_plant_method_gate())
    return paths, plants, circuits, gate








def _current_plant_fingerprints(project):
    paths, plants, circuits, gate = _plant_artifacts(project)
    ahu_report = current_hourly_ahu_load_report_path(project)
    return {
        "calculator_input_snapshot_fingerprint": _load_json_or(paths["calculator_input_set"]).get("input_fingerprint", ""),
        "hourly_ahu_load_report_fingerprint": productization.fingerprint(_load_json_or(ahu_report)) if ahu_report else "",
        "plant_systems_fingerprint": productization.fingerprint(plants),
        "hydraulic_circuits_fingerprint": productization.fingerprint(circuits),
        "plant_method_gate_fingerprint": gate.get("fingerprint", ""),
        "schedules_fingerprint": productization.fingerprint(_load_json_or(paths["schedules"])),
        "scenarios_fingerprint": productization.fingerprint(_load_json_or(paths["scenarios"])),
        "project_context_fingerprint": productization.fingerprint(_load_json_or(paths["project_context"])),
        "overrides_fingerprint": productization.fingerprint(_load_json_or(paths["calculator_input_overrides"])),
    }


def current_hourly_plant_load_report_path(project):
    if not project.get("review_dir"):
        return None
    paths = hourly_paths(project)
    candidate = existing_path(project.get("plant_report"), paths["plant_report"])
    if not candidate:
        return None
    report = _load_json_or(candidate)
    saved = report.get("input_fingerprints", {})
    return candidate if saved and saved == _current_plant_fingerprints(project) else None




def _annual_artifacts(project):
    paths = hourly_paths(project)
    weather = validate_annual_weather(load_json(paths["annual_weather"]) if paths["annual_weather"].exists() else empty_annual_weather()) if paths["annual_weather"].exists() else empty_annual_weather()
    calendar = validate_annual_calendar(load_json(paths["annual_calendar"]) if paths["annual_calendar"].exists() else empty_annual_calendar()) if paths["annual_calendar"].exists() else empty_annual_calendar()
    radiation = validate_annual_radiation(load_json(paths["annual_radiation"]) if paths["annual_radiation"].exists() else empty_annual_radiation()) if paths["annual_radiation"].exists() else empty_annual_radiation()
    gate = validate_annual_method_gate(load_json(paths["annual_method_gate"]) if paths["annual_method_gate"].exists() else empty_annual_method_gate())
    return paths, weather, calendar, radiation, gate


def _annual_summary(artifact, kind):
    if kind == "weather":
        return {"status": "current", "record_count": len(artifact.get("records", [])), "expected_records": 8760, "fingerprint": artifact.get("fingerprint", "")}
    if kind == "calendar":
        return {"status": "current", "date_count": len(artifact.get("dates", [])), "expected_dates": 365, "holiday_count": len(artifact.get("holidays", [])), "fingerprint": artifact.get("fingerprint", "")}
    if kind == "radiation":
        return {"status": "current", "surface_count": len(artifact.get("surfaces", [])), "fingerprint": artifact.get("fingerprint", "")}
    approved = annual_gate_is_approved(artifact)
    return {"status": "approved" if approved else "placeholder", "approval_status": artifact.get("approval_status", "placeholder"), "review_ready_enabled": approved, "fingerprint": artifact.get("fingerprint", "")}










def _current_annual_fingerprints(project):
    paths, weather, calendar, radiation, gate = _annual_artifacts(project)
    snapshot = _load_json_or(paths["calculator_input_set"])
    return {
        "annual_weather_fingerprint": weather.get("fingerprint", ""),
        "annual_calendar_fingerprint": calendar.get("fingerprint", ""),
        "annual_radiation_fingerprint": radiation.get("fingerprint", ""),
        "annual_method_gate_fingerprint": gate.get("fingerprint", ""),
        "calculator_input_snapshot_fingerprint": snapshot.get("input_fingerprint", ""),
        "schedule_library_fingerprint": productization.fingerprint(_load_json_or(paths["schedules"])),
        "hourly_load_model_fingerprint": productization.fingerprint(_load_json_or(paths["model"])),
        "envelope_model_fingerprint": productization.fingerprint(_load_json_or(paths["envelope_model"])),
        "glazing_gate_fingerprint": productization.fingerprint(_load_json_or(paths["glazing_method_gate"])),
        "shading_gate_fingerprint": productization.fingerprint(_load_json_or(paths["shading_method_gate"])),
        "infiltration_gate_fingerprint": productization.fingerprint(_load_json_or(paths["infiltration_method_gate"])),
        "heating_gate_fingerprint": productization.fingerprint(_load_json_or(paths["heating_method_gate"])),
        "ahu_systems_fingerprint": productization.fingerprint(_load_json_or(paths["ahu_systems"])),
        "air_side_model_fingerprint": productization.fingerprint(_load_json_or(paths["air_side_model"])),
        "plant_systems_fingerprint": productization.fingerprint(_load_json_or(paths["plant_systems"])),
        "hydraulic_circuits_fingerprint": productization.fingerprint(_load_json_or(paths["hydraulic_circuits"])),
        "project_context_fingerprint": productization.fingerprint(_load_json_or(paths["project_context"])),
        "overrides_fingerprint": productization.fingerprint(_load_json_or(paths["calculator_input_overrides"])),
    }


def current_annual_energy_report_path(project):
    paths = hourly_paths(project)
    candidate = existing_path(project.get("annual_report"), paths["annual_report"])
    if not candidate:
        return None
    report = _load_json_or(candidate)
    return candidate if report.get("input_fingerprints") == _current_annual_fingerprints(project) else None




def envelope_artifacts(project):
    paths = hourly_paths(project)
    raw_library = load_json(paths["envelope_library"]) if paths["envelope_library"].exists() else empty_envelope_library()
    library = validate_envelope_library(raw_library)
    if paths["envelope_library"].exists():
        library["updated_at"] = raw_library.get("updated_at", "")
    else:
        library["updated_at"] = ""
    raw_model = load_json(paths["envelope_model"]) if paths["envelope_model"].exists() else empty_envelope_model()
    model = validate_envelope_model(raw_model, library)
    if paths["envelope_model"].exists():
        model["updated_at"] = raw_model.get("updated_at", "")
    else:
        model["updated_at"] = ""
    return library, model


def opening_register_for_project(project):
    path = hourly_paths(project)["calculation_input_evidence"]
    return (load_json(path).get("opening_register") or {}) if path.exists() else {}


def ground_contact_gate_for_project(project):
    path = hourly_paths(project)["ground_contact_method_gate"]
    return load_json(path) if path.exists() else empty_ground_contact_method_gate()



def api_envelope_model(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    library, model = envelope_artifacts(project)
    path = hourly_paths(project)["envelope_model"]
    paths = hourly_paths(project)
    gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    response = artifact_response(project, "envelope_model", model, envelope_summary(library, model, gate, None, ground_contact_gate_for_project(project), opening_register_for_project(project)), path)
    response["envelope_library_url"] = safe_link(hourly_paths(project)["envelope_library"]) if hourly_paths(project)["envelope_library"].exists() else ""
    return response


def api_save_envelope_library(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    paths = hourly_paths(project)
    library = validate_envelope_library(data.get("envelope_library", data.get("library", data)))
    existing_model = load_json(paths["envelope_model"]) if paths["envelope_model"].exists() else empty_envelope_model()
    # A changed library can invalidate model references; reject rather than silently dropping them.
    model = validate_envelope_model(existing_model, library)
    write_artifact(paths["envelope_library"], library)
    project["envelope_library"] = str(paths["envelope_library"])
    project["updated_at"] = timestamp()
    update_project(project)
    gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    return artifact_response(project, "envelope_library", library, envelope_summary(library, model, gate, None, ground_contact_gate_for_project(project), opening_register_for_project(project)), paths["envelope_library"])


def api_save_envelope_model(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    paths = hourly_paths(project)
    action = data.get("action", "save")
    if action == "migrate_legacy":
        if not paths["requirements"].exists():
            raise ValueError("Save design requirements before migrating legacy envelope surfaces.")
        library, model = migrate_legacy_envelope(load_json(paths["requirements"]))
        write_artifact(paths["envelope_library"], library)
        project["envelope_library"] = str(paths["envelope_library"])
    elif action == "save":
        library = load_json(paths["envelope_library"]) if paths["envelope_library"].exists() else empty_envelope_library()
        library = validate_envelope_library(library)
        model = validate_envelope_model(data.get("envelope_model", data.get("model", data)), library)
    else:
        raise ValueError("Envelope model action must be save or migrate_legacy.")
    validate_active_envelope_owners(model, paths)
    write_artifact(paths["envelope_model"], model)
    project["envelope_model"] = str(paths["envelope_model"])
    project["updated_at"] = timestamp()
    update_project(project)
    gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    return artifact_response(project, "envelope_model", model, envelope_summary(library, model, gate, None, ground_contact_gate_for_project(project), opening_register_for_project(project)), paths["envelope_model"])


def validate_active_envelope_owners(model, paths):
    if not model["active_for_calculation"]:
        return
    if not paths["requirements"].exists():
        raise ValueError("Save design requirements with HVAC zones before activating the reviewed envelope model.")
    zone_ids = {item.get("zone_id", "") for item in load_json(paths["requirements"]).get("zones", [])}
    unknown = sorted({item["owner_zone_id"] for item in model["surfaces"] if item["owner_zone_id"] not in zone_ids})
    if unknown:
        raise ValueError("Reviewed envelope surfaces reference unknown HVAC zones: " + ", ".join(unknown))


def api_schedules(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    path = hourly_paths(project)["schedules"]
    library = load_json(path) if path.exists() else empty_schedule_library()
    return artifact_response(project, "schedule_library", library, schedule_library_summary(library), path)


def api_save_schedules(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    library = validate_schedule_library(data.get("schedule_library", {"schedules": data.get("schedules", [])}))
    path = hourly_paths(project)["schedules"]
    write_artifact(path, library)
    project["schedule_library"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "schedule_library", library, schedule_library_summary(library), path)



def api_save_design_day_scenarios(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    scenarios = validate_design_day_scenarios(data.get("design_day_scenarios", {"scenarios": data.get("scenarios", [])}))
    path = hourly_paths(project)["scenarios"]
    write_artifact(path, scenarios)
    project["design_day_scenarios"] = str(path)
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "design_day_scenarios", scenarios, design_day_summary(scenarios), path)



def api_save_hourly_load_model(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    paths = hourly_paths(project)
    if not paths["requirements"].exists():
        raise ValueError("Save design requirements before building an hourly room model.")
    requirements = load_json(paths["requirements"])
    action = data.get("action", "build")
    if action == "build":
        model = build_hourly_load_model(requirements)
    elif action == "save":
        model = validate_hourly_load_model(data.get("hourly_load_model", data.get("model", {})))
    else:
        raise ValueError("Hourly load model action must be build or save.")
    write_artifact(paths["model"], model)
    project["hourly_load_model"] = str(paths["model"])
    project["updated_at"] = timestamp()
    update_project(project)
    return artifact_response(project, "hourly_load_model", model, hourly_model_summary(model, requirements), paths["model"])


def api_hourly_load_report(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    paths = hourly_paths(project)
    current = current_hourly_load_report_path(project)
    report = load_json(current) if current else (load_json(paths["report"]) if paths["report"].exists() else {})
    return {
        "id": project["id"],
        "hourly_load_report": report,
        "readiness": report.get("readiness", {"status": report.get("status", "blocked"), "issues": []}),
        "url": safe_link(current) if current else "",
        "artifact_url": safe_link(paths["report"]) if paths["report"].exists() else "",
        "status": "current" if current else ("stale" if paths["report"].exists() else "not_calculated"),
    }


def _atomic_write(path, artifact):
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(path.name + ".stage")
    stage.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    stage.replace(path)


def _input_context(paths):
    return validate_project_context(load_json(paths["project_context"]) if paths["project_context"].exists() else empty_project_context())


def _attach_model_input_provenance(project, report):
    """Attach a render-time provenance index without changing load physics."""
    paths = hourly_paths(project)
    value_path = paths.get("value_resolution")
    resolution = load_json(value_path) if value_path and value_path.exists() else {}
    report["provenance"] = shared_model_inputs.build_report_provenance(report, resolution)
    return report


def _input_overrides(paths):
    return validate_overrides(load_json(paths["calculator_input_overrides"]) if paths["calculator_input_overrides"].exists() else empty_overrides())


def _load_input_snapshot(paths, fingerprint=""):
    pointer = load_json(paths["calculator_input_set"]) if paths["calculator_input_set"].exists() else {}
    input_fingerprint = fingerprint or pointer.get("input_fingerprint", "")
    if not input_fingerprint:
        return {}, pointer
    path = paths["calculator_input_sets"] / f"{input_fingerprint}.json"
    return (load_json(path) if path.exists() else {}), pointer


def _store_input_snapshot(paths, snapshot):
    path = paths["calculator_input_sets"] / f"{snapshot['input_fingerprint']}.json"
    created = not path.exists()
    if created:
        _atomic_write(path, snapshot)
    stored = load_json(path) if path.exists() else snapshot
    pointer = {
        "schema_version": snapshot["schema_version"], "input_fingerprint": snapshot["input_fingerprint"],
        "snapshot_path": str(path.name), "status": stored.get("status", snapshot["status"]), "created_at": stored.get("created_at", snapshot["created_at"]),
        "source_fingerprints": stored.get("source_fingerprints", snapshot["source_fingerprints"]),
    }
    old_pointer = load_json(paths["calculator_input_set"]) if paths["calculator_input_set"].exists() else {}
    pointer_changed = old_pointer != pointer
    if pointer_changed:
        _atomic_write(paths["calculator_input_set"], pointer)
    return path, pointer, (created or pointer_changed), stored


def _assemble_project_inputs(project, selected_scenario_ids=None):
    paths = hourly_paths(project)
    required = ("requirements", "schedules", "scenarios", "model")
    missing = [name for name in required if not paths[name].exists()]
    if missing:
        return {"status": "blocked", "missing_artifacts": missing, "issues": []}, paths
    if paths["calculation_input_evidence"].exists():
        evidence = load_json(paths["calculation_input_evidence"])
        if calculation_extraction_service.input_artifacts_current(Path(project["review_dir"]), evidence) is False:
            return {"status": "blocked", "issues": [{"scope": "project", "status": "stale", "affected_id": "project",
                    "source_artifact": "calculation_input_evidence.json", "reason": "AI or drawing evidence changed after the opening and geometry register was built.",
                    "remediation": "Rebuild calculation-input evidence before assembling a new cooling snapshot."}]}, paths
    library, envelope_model = envelope_artifacts(project)
    glazing_gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    shading_gate = load_json(paths["shading_method_gate"]) if paths["shading_method_gate"].exists() else empty_shading_method_gate()
    ground_contact_gate = ground_contact_gate_for_project(project)
    dynamic_mass_gate = load_json(paths["dynamic_thermal_mass_method_gate"]) if paths["dynamic_thermal_mass_method_gate"].exists() else empty_dynamic_thermal_mass_method_gate()
    radiation_gate = load_json(paths["solar_radiation_method_gate"]) if paths["solar_radiation_method_gate"].exists() else empty_solar_radiation_method_gate()
    radiation_source = load_json(paths["solar_radiation_source"]) if paths["solar_radiation_source"].exists() else empty_solar_radiation_source()
    coupling_gate = load_json(paths["room_to_room_coupling_method_gate"]) if paths["room_to_room_coupling_method_gate"].exists() else empty_room_coupling_method_gate()
    heating_gate = load_json(paths["heating_method_gate"]) if paths["heating_method_gate"].exists() else empty_heating_method_gate()
    opening_register = opening_register_for_project(project)
    site_orientation = load_json(paths["site_orientation"]) if paths["site_orientation"].exists() else None
    requirements, envelope_inputs = apply_reviewed_envelope_to_requirements(load_json(paths["requirements"]), library, envelope_model, glazing_gate, shading_gate, ground_contact_gate, opening_register, site_orientation)
    model = apply_reviewed_envelope_to_hourly_model(load_json(paths["model"]), library, envelope_model, glazing_gate, shading_gate, ground_contact_gate, opening_register, site_orientation)
    fusion = load_json(paths["evidence_fusion"]) if paths["evidence_fusion"].exists() else {}
    calculation_input_evidence = load_json(paths["calculation_input_evidence"]) if paths["calculation_input_evidence"].exists() else {}
    if paths["calculation_input_evidence"].exists():
        fusion["calculation_input_evidence"] = normalise_for_hourly_model(
            calculation_input_evidence, model
        )
    research = validate_cache(load_json(paths["research_cache"]) if paths["research_cache"].exists() else empty_research_cache())
    selected = selected_scenario_ids if selected_scenario_ids is not None else []
    assembled = assemble_calculator_inputs(
        model, load_json(paths["schedules"]), load_json(paths["scenarios"]), selected,
        fusion=fusion, research_cache=research, envelope=envelope_inputs,
        project_context=_input_context(paths), overrides=_input_overrides(paths), requirements=requirements,
        infiltration_gate=load_json(paths["infiltration_method_gate"]) if paths["infiltration_method_gate"].exists() else empty_infiltration_method_gate(),
        glazing_gate=glazing_gate,
        shading_gate=shading_gate,
        ground_contact_gate=ground_contact_gate,
        dynamic_thermal_mass_gate=dynamic_mass_gate,
        solar_radiation_gate=radiation_gate,
        solar_radiation_source=radiation_source,
        room_to_room_coupling_gate=coupling_gate,
        heating_gate=heating_gate,
        calculation_input_evidence=calculation_input_evidence,
        site_orientation=site_orientation,
    )
    return assembled, paths



def api_save_calculator_inputs(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    paths = hourly_paths(project)
    action = data.get("action", "assemble")
    if action not in {"assemble", "save_research_record", "save_context", "save_override", "refresh_research", "save_exception_decision"}:
        raise ValueError("Unsupported calculator-input action.")
    if action == "save_exception_decision":
        path = paths["exception_decisions"]
        current = productization.validate_exception_decisions(load_json(path) if path.exists() else productization.empty_exception_decisions())
        exception_id = str(data.get("exception_id", "")).strip()
        if not exception_id:
            raise ValueError("exception_id is required.")
        updated = productization.upsert_exception_decision(
            current,
            exception_id=exception_id,
            decision=data.get("decision", "pending"),
            reviewer=data.get("reviewer", ""),
            note=data.get("note", ""),
            source_fingerprint=data.get("source_fingerprint", ""),
            remediation_target=data.get("remediation_target", ""),
        )
        _atomic_write(path, updated)
        productization.record_change_if_fingerprint_changed(path.parent, action="exception_decision_saved", target=path.name, previous_fingerprint=productization.fingerprint(current), new_fingerprint=productization.fingerprint(updated), affected_ids=[exception_id])
        project["updated_at"] = timestamp()
        update_project(project)
        return {"id": project["id"], "exception_decisions": updated, "status": "current", "artifact_url": safe_link(path)}
    if action == "save_context":
        context = validate_project_context(data.get("project_context", data.get("context", {})))
        expected_revision = data.get("expected_revision")
        current_context = _input_context(paths)
        if expected_revision is not None and expected_revision != current_context.get("revision"):
            raise CalculatorInputConflict("Project context changed; reload before saving.", ["project_context"])
        context["revision"] = int(current_context.get("revision", 0)) + 1
        context["updated_at"] = timestamp()
        _atomic_write(paths["project_context"], context)
        productization.append_audit_event(paths["project_context"].parent, action="project_context_saved", target=paths["project_context"].name, previous_fingerprint=productization.fingerprint(current_context), new_fingerprint=productization.fingerprint(context), affected_ids=context.get("conditioned_scope", {}).get("room_ids", []), result="success")
        project["project_context"] = str(paths["project_context"])
        project["updated_at"] = timestamp()
        update_project(project)
        return {"id": project["id"], "project_context": context, "artifact_url": safe_link(paths["project_context"]), "status": "current", "reassembly_required": True}
    if action == "save_override":
        current = _input_overrides(paths)
        expected = data.get("expected_revision")
        if expected is not None and expected != current.get("revision"):
            raise CalculatorInputConflict("Calculator-input overrides changed; reload before saving.", ["calculator_input_overrides"])
        updated = upsert_override(current, data.get("override", {}))
        _atomic_write(paths["calculator_input_overrides"], updated)
        productization.append_audit_event(paths["calculator_input_overrides"].parent, action="calculator_override_saved", target=paths["calculator_input_overrides"].name, previous_fingerprint=productization.fingerprint(current), new_fingerprint=productization.fingerprint(updated), result="success")
        project["calculator_input_overrides"] = str(paths["calculator_input_overrides"])
        project["updated_at"] = timestamp()
        update_project(project)
        return {"id": project["id"], "calculator_input_overrides": updated, "artifact_url": safe_link(paths["calculator_input_overrides"]), "status": "current", "reassembly_required": True}
    if action == "refresh_research":
        return {"id": project["id"], "status": "not_available", "message": "Allowlisted research collection is not configured on this local server. Calculations continue to use the project-local approved cache only."}
    if action == "save_research_record":
        current = validate_cache(load_json(paths["research_cache"]) if paths["research_cache"].exists() else empty_research_cache())
        record = dict(data.get("research_record", {}))
        # This compatibility route is not the release workflow. A local user
        # may retain a candidate with its citation, but only a future approved
        # source-pack release may make it automatic-calculation eligible.
        record["review_status"] = "proposed"
        record["released"] = False
        updated = upsert_record(current, record)
        _atomic_write(paths["research_cache"], updated)
        productization.append_audit_event(paths["research_cache"].parent, action="research_candidate_saved", target=paths["research_cache"].name, previous_fingerprint=productization.fingerprint(current), new_fingerprint=productization.fingerprint(updated), result="success")
        project["updated_at"] = timestamp()
        update_project(project)
        return {"id": project["id"], "research_cache": updated, "artifact_url": safe_link(paths["research_cache"]), "status": "current"}
    assembled, _ = _assemble_project_inputs(project, data.get("selected_scenario_ids"))
    if assembled.get("missing_artifacts"):
        return {"id": project["id"], "status": "blocked", "calculator_input_set": assembled}
    expected_sources = data.get("expected_source_fingerprints")
    if expected_sources:
        actual_sources = assembled.get("source_fingerprints", {})
        changed_sources = sorted(name for name, expected in expected_sources.items() if actual_sources.get(name) != expected)
        if changed_sources:
            raise CalculatorInputConflict("Calculator inputs changed since this assembly started: " + ", ".join(changed_sources) + ". Reload and assemble again.", changed_sources)
    previous_snapshot_fingerprint = load_json(paths["calculator_input_set"]).get("input_fingerprint", "") if paths["calculator_input_set"].exists() else ""
    snapshot_path, pointer, changed, stored = _store_input_snapshot(paths, assembled)
    stored["artifact_url"] = safe_link(snapshot_path)
    stored["latest_snapshot"] = pointer
    if changed:
        productization.append_audit_event(
            paths["calculator_input_set"].parent,
            action="calculator_input_assembled",
            target="calculator_input_set.json",
            previous_fingerprint=previous_snapshot_fingerprint,
            new_fingerprint=stored.get("input_fingerprint", ""),
            affected_ids=stored.get("included_room_ids", []) + stored.get("blocked_room_ids", []),
            result="success",
        )
        project["updated_at"] = timestamp()
        update_project(project)
    return {
        "id": project["id"], "calculator_input_set": stored, "status": stored["status"],
        "artifact_url": safe_link(snapshot_path), "snapshot_reused": not changed,
        "input_fingerprint": stored.get("input_fingerprint", ""),
        "coverage_summary": deepcopy(stored.get("coverage_summary", {})),
        "resolved_inputs": deepcopy(stored.get("resolved_inputs", [])),
        "defaults_used": [row for row in stored.get("resolved_inputs", []) if row.get("resolution_status") == "approved_default"],
        "derivations": [row for row in stored.get("resolved_inputs", []) if row.get("resolution_status") == "derived_evidence"],
        "research_defaults_unavailable": deepcopy(stored.get("research_defaults_unavailable", [])),
        "research_default_coverage": deepcopy(stored.get("research_default_coverage", {})),
        "issues": deepcopy(stored.get("issues", [])),
        "excluded_components": deepcopy(stored.get("excluded_components", [])),
    }


def api_save_hourly_load_report(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    paths = hourly_paths(project)
    required_paths = ("requirements", "schedules", "scenarios", "model")
    missing = [name for name in required_paths if not paths[name].exists()]
    if missing:
        raise ValueError("Save " + ", ".join(missing) + " before calculating an hourly cooling report.")
    coverage = load_json(paths["coverage"]) if paths["coverage"].exists() else {}
    library, envelope_model = envelope_artifacts(project)
    raw_glazing_gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    raw_shading_gate = load_json(paths["shading_method_gate"]) if paths["shading_method_gate"].exists() else empty_shading_method_gate()
    ground_contact_gate = ground_contact_gate_for_project(project)
    dynamic_mass_gate = load_json(paths["dynamic_thermal_mass_method_gate"]) if paths["dynamic_thermal_mass_method_gate"].exists() else empty_dynamic_thermal_mass_method_gate()
    radiation_gate = load_json(paths["solar_radiation_method_gate"]) if paths["solar_radiation_method_gate"].exists() else empty_solar_radiation_method_gate()
    radiation_source = load_json(paths["solar_radiation_source"]) if paths["solar_radiation_source"].exists() else empty_solar_radiation_source()
    coupling_gate = load_json(paths["room_to_room_coupling_method_gate"]) if paths["room_to_room_coupling_method_gate"].exists() else empty_room_coupling_method_gate()
    moisture_gate = load_json(paths["internal_moisture_method_gate"]) if paths["internal_moisture_method_gate"].exists() else empty_moisture_method_gate()
    opening_register = opening_register_for_project(project)
    site_orientation = load_json(paths["site_orientation"]) if paths["site_orientation"].exists() else None
    requirements, envelope_inputs = apply_reviewed_envelope_to_requirements(load_json(paths["requirements"]), library, envelope_model, raw_glazing_gate, raw_shading_gate, ground_contact_gate, opening_register, site_orientation)
    input_set_fingerprint = data.get("input_set_fingerprint", "")
    input_set, _pointer = _load_input_snapshot(paths, input_set_fingerprint)
    if input_set_fingerprint and not input_set:
        raise CalculatorInputConflict("The requested calculator-input snapshot is unavailable. Assemble inputs again before calculating.", ["calculator_input_set"])
    if not input_set and paths["calculator_input_set"].exists():
        raise CalculatorInputConflict("Assemble cooling inputs before calculating; the project has an input-set workflow enabled.", ["calculator_input_set"])
    if input_set:
        current_assembly, _ = _assemble_project_inputs(project, input_set.get("selected_scenario_ids", []))
        if current_assembly.get("input_fingerprint") != input_set.get("input_fingerprint"):
            raise CalculatorInputConflict("Calculator inputs are stale. Assemble cooling inputs again before calculating.", ["calculator_input_set"])
    if input_set:
        model, schedules, scenarios = materialize_cooling_payload(input_set)
        selected_scenarios = input_set.get("selected_scenario_ids", [])
    else:
        model = apply_reviewed_envelope_to_hourly_model(load_json(paths["model"]), library, envelope_model, raw_glazing_gate, raw_shading_gate, ground_contact_gate, opening_register, site_orientation)
        schedules, scenarios = load_json(paths["schedules"]), load_json(paths["scenarios"])
        selected_scenarios = data.get("selected_scenario_ids", data.get("scenario_ids", []))
    model, ventilation_model_sync = au_ventilation_rules_service.sync_hourly_model(model, requirements)
    model = validate_hourly_load_model(model)
    if not input_set and model != load_json(paths["model"]):
        write_artifact(paths["model"], model)
    ventilation_rules_resolution = au_ventilation_rules_service.resolve_project(project, requirements)
    raw_gate = load_json(paths["infiltration_method_gate"]) if paths["infiltration_method_gate"].exists() else empty_infiltration_method_gate()
    infiltration_gate = input_set.get("payload", {}).get("infiltration_method_gate", raw_gate) if input_set else raw_gate
    glazing_gate = input_set.get("payload", {}).get("glazing_method_gate", raw_glazing_gate) if input_set else raw_glazing_gate
    shading_gate = input_set.get("payload", {}).get("shading_method_gate", raw_shading_gate) if input_set else raw_shading_gate
    dynamic_mass_gate = input_set.get("payload", {}).get("dynamic_thermal_mass_method_gate", dynamic_mass_gate) if input_set else dynamic_mass_gate
    radiation_gate = input_set.get("payload", {}).get("solar_radiation_method_gate", radiation_gate) if input_set else radiation_gate
    radiation_source = input_set.get("payload", {}).get("solar_radiation_source", radiation_source) if input_set else radiation_source
    coupling_gate = input_set.get("payload", {}).get("room_to_room_coupling_method_gate", coupling_gate) if input_set else coupling_gate
    moisture_gate = input_set.get("payload", {}).get("internal_moisture_method_gate", moisture_gate) if input_set else moisture_gate
    report = calculate_hourly_load_report(
        requirements, schedules, scenarios, model, selected_scenarios, coverage,
        infiltration_gate, glazing_gate, shading_gate, dynamic_mass_gate,
        radiation_gate, radiation_source, coupling_gate,
        safety_factor_policy=(safety_factor_resolution.policy_for(load_json(paths["safety_factor_resolution"]), "cooling", preliminary=False) if paths["safety_factor_resolution"].exists() else None),
        moisture_gate=moisture_gate,
    )
    report["ventilation_rules_resolution"] = {
        "status": ventilation_rules_resolution["status"],
        "jurisdiction": ventilation_rules_resolution["jurisdiction"],
        "ncc_edition": ventilation_rules_resolution["ncc_edition"],
        "ruleset_id": ventilation_rules_resolution["ruleset_id"],
        "ruleset_version": ventilation_rules_resolution["ruleset_version"],
        "fingerprint": ventilation_rules_resolution["fingerprint"],
        "application_outcomes": ventilation_model_sync,
        "zone_results": ventilation_rules_resolution["zone_results"],
    }
    _attach_model_input_provenance(project, report)
    report["input_fingerprints"]["envelope_library_updated_at"] = library.get("updated_at", "")
    report["input_fingerprints"]["envelope_model_updated_at"] = envelope_model.get("updated_at", "")
    report["input_fingerprints"]["research_cache_fingerprint"] = draft_service.fingerprint(load_json(paths["research_cache"]) if paths["research_cache"].exists() else empty_research_cache())
    report["input_fingerprints"]["ventilation_rules_resolution_fingerprint"] = ventilation_rules_resolution["fingerprint"]
    report["input_fingerprints"]["evidence_fusion_fingerprint"] = load_json(paths["evidence_fusion"]).get("fingerprint", "") if paths["evidence_fusion"].exists() else ""
    report["input_fingerprints"]["infiltration_method_gate_updated_at"] = infiltration_gate.get("updated_at", "")
    report["input_fingerprints"]["glazing_method_gate_updated_at"] = glazing_gate.get("updated_at", "")
    report["input_fingerprints"]["shading_method_gate_updated_at"] = shading_gate.get("updated_at", "")
    report["input_fingerprints"]["ground_contact_method_gate_updated_at"] = ground_contact_gate.get("updated_at", "")
    report["input_fingerprints"]["dynamic_thermal_mass_method_gate_updated_at"] = dynamic_mass_gate.get("updated_at", "")
    report["input_fingerprints"]["solar_radiation_method_gate_updated_at"] = radiation_gate.get("updated_at", "")
    report["input_fingerprints"]["solar_radiation_source_fingerprint"] = radiation_source.get("fingerprint", "")
    report["input_fingerprints"]["opening_register_fingerprint"] = productization.fingerprint(opening_register)
    if paths["safety_factor_resolution"].exists():
        policy_artifact = safety_factor_resolution.validate(load_json(paths["safety_factor_resolution"]))
        report["input_fingerprints"]["safety_factor_resolution_fingerprint"] = policy_artifact.get("fingerprint", "")
    if site_orientation is not None:
        report["input_fingerprints"]["site_orientation_fingerprint"] = validate_site_orientation(site_orientation)["fingerprint"]
    report["input_fingerprints"]["room_to_room_coupling_method_gate_updated_at"] = coupling_gate.get("updated_at", "")
    report["input_fingerprints"]["room_to_room_coupling_method_gate_fingerprint"] = room_coupling_gate_fingerprint(coupling_gate)
    report["input_fingerprints"]["internal_moisture_method_gate_updated_at"] = moisture_gate.get("updated_at", "")
    if input_set:
        report["input_fingerprints"]["calculator_input_set_fingerprint"] = input_set["input_fingerprint"]
        report["input_fingerprints"]["project_context_fingerprint"] = _input_context(paths).get("fingerprint", "")
        report["input_fingerprints"]["calculator_input_overrides_fingerprint"] = _input_overrides(paths).get("fingerprint", "")
        report["calculator_input_set"] = {
            "input_fingerprint": input_set["input_fingerprint"], "status": input_set["status"],
            "policy_version": input_set["policy_version"], "source_pack_version": input_set.get("source_pack_version", ""),
            "resolved_input_count": len(input_set.get("resolved_inputs", [])),
            "defaulted_input_count": sum(row.get("resolution_status") == "approved_default" for row in input_set.get("resolved_inputs", [])),
            "artifact_url": safe_link(paths["calculator_input_sets"] / f"{input_set['input_fingerprint']}.json"),
        }
        report["calculator_input_coverage"] = deepcopy(input_set.get("coverage_summary", {}))
    report["evidence_fingerprints"] = {
        name: draft_service.fingerprint(load_json(paths[name])) if paths[name].exists() else draft_service.fingerprint({})
        for name in ("coverage",)
    }
    report["evidence_fingerprints"].update({
        name: draft_service.fingerprint(load_json(Path(project["review_dir"]) / (name + ".json")))
        if (Path(project["review_dir"]) / (name + ".json")).exists() else draft_service.fingerprint({})
        for name in ("thermal_model", "thermal_evidence", "building_evidence")
    })
    report["envelope_input"] = envelope_inputs
    # Advanced methods are opt-in per method gate and per eligible surface.  A
    # saved approval alone must not make an empty or incomplete method appear
    # active in the report.
    model_surfaces = [
        surface
        for room in model.get("rooms", [])
        for surface in room.get("cooling_load", {}).get("envelope_surfaces", [])
    ]
    dynamic_surfaces = [
        surface for surface in model_surfaces
        if surface.get("dynamic_thermal_mass", {}).get("enabled")
    ]
    dynamic_active = dynamic_thermal_mass_gate_is_approved(dynamic_mass_gate) and bool(dynamic_surfaces)
    radiation_surfaces = [
        surface for surface in model_surfaces
        if surface.get("solar_radiation_source_id")
        and surface.get("solar_radiation_source_id") == radiation_source.get("source_id")
    ]
    radiation_surfaces.extend(
        surface for surface in envelope_inputs.get("glazing_included", [])
        if surface.get("solar_basis") == "weather_facade"
        and surface.get("solar_radiation_source_id") == radiation_source.get("source_id")
    )
    radiation_active = (
        solar_radiation_gate_is_approved(radiation_gate)
        and bool(radiation_source.get("fingerprint"))
        and bool(radiation_surfaces)
    )
    coupling_surfaces = [
        surface for surface in model_surfaces
        if surface.get("room_coupling", {}).get("enabled")
    ]
    coupling_active = room_coupling_gate_is_approved(coupling_gate) and bool(coupling_surfaces)
    exclusions = [
        *([] if dynamic_active else ["dynamic thermal mass"]),
        *([] if radiation_active else ["solar-position/radiation beyond the manual hourly basis"]),
        *([] if coupling_active else ["dynamic room-to-room partition coupling"]),
        "AHU coil effects", "fan/duct effects", "heat recovery", "plant loads", "heating",
    ]
    if not envelope_inputs.get("glazing_included"):
        exclusions.append("detailed glazing physics")
    if not any(surface.get("geometric_shading") for surface in envelope_inputs.get("glazing_included", [])):
        exclusions.append("geometric shading where its method gate or geometry is incomplete")
    report["excluded_components"] = sorted(set(report["excluded_components"] + exclusions))
    report["advanced_envelope_methods"] = {
        "dynamic_thermal_mass": {
            "method_id": dynamic_mass_gate.get("method_id", ""),
            "status": "approved" if dynamic_thermal_mass_gate_is_approved(dynamic_mass_gate) else "placeholder",
            "calculation_enabled": dynamic_active,
            "eligible_surface_ids": [surface.get("surface_id", "") for surface in dynamic_surfaces],
            "reason": (
                "Approved gate and enabled dynamic surfaces are eligible for the hourly RC path."
                if dynamic_active else
                "Requires an approved gate and at least one enabled, validated dynamic surface."
            ),
        },
        "solar_radiation": {
            "method_id": radiation_gate.get("method_id", ""),
            "status": "approved" if solar_radiation_gate_is_approved(radiation_gate) else "placeholder",
            "source_fingerprint": radiation_source.get("fingerprint", ""),
            "calculation_enabled": radiation_active,
            "eligible_surface_ids": [surface.get("surface_id", "") for surface in radiation_surfaces],
            "reason": (
                "Approved gate, cited source, and uniquely linked surfaces are eligible for hourly radiation."
                if radiation_active else
                "Requires an approved gate, a cited 24-hour source, and surfaces linked to that source."
            ),
        },
        "room_to_room_coupling": {
            "method_id": coupling_gate.get("method_id", ""),
            "status": "approved" if room_coupling_gate_is_approved(coupling_gate) else "placeholder",
            "calculation_enabled": coupling_active,
            "eligible_surface_ids": [surface.get("surface_id", "") for surface in coupling_surfaces],
            "reason": (
                "Approved gate and explicitly linked dynamic partition surfaces are eligible."
                if coupling_active else
                "Requires an approved gate and explicitly linked, cited coupling surfaces."
            ),
        },
    }
    readiness = assess_cooling_readiness(report, model, requirements.get("updated_at", ""), coverage, envelope_inputs, moisture_gate)
    calculation_status = report.get("status")
    report["readiness"] = {"status": readiness["status"], "issues": readiness["issues"]}
    report["scope_summary"] = readiness["scope_summary"]
    report["status"] = "blocked" if calculation_status == "blocked" else readiness["status"]
    if report["status"] == "blocked":
        report["readiness"]["status"] = "blocked"
    if envelope_model["active_for_calculation"] and (envelope_inputs["blocked"] or envelope_inputs["stored_not_calculated"]):
        report["status"] = "blocked"
        report["project_peak"] = {}
        report["blocked_reasons"].append("Reviewed envelope model has blocked or stored-not-calculated surfaces; resolve or deactivate it before calculation.")
        report["readiness"]["status"] = "blocked"
    report["input_artifacts"] = {
        "design_requirements": {"artifact_url": safe_link(paths["requirements"]), "updated_at": report["input_fingerprints"]["requirements_updated_at"]},
        "schedule_library": {"artifact_url": safe_link(paths["schedules"]), "updated_at": report["input_fingerprints"]["schedule_library_updated_at"]},
        "design_day_scenarios": {"artifact_url": safe_link(paths["scenarios"]), "updated_at": report["input_fingerprints"]["design_day_scenarios_updated_at"]},
        "hourly_load_model": {"artifact_url": safe_link(paths["model"]), "updated_at": report["input_fingerprints"]["hourly_load_model_updated_at"]},
        "envelope_library": {"artifact_url": safe_link(paths["envelope_library"]) if paths["envelope_library"].exists() else "", "updated_at": library.get("updated_at", "")},
        "envelope_model": {"artifact_url": safe_link(paths["envelope_model"]) if paths["envelope_model"].exists() else "", "updated_at": envelope_model.get("updated_at", "")},
        "drawing_coverage": {"artifact_url": safe_link(paths["coverage"]) if paths["coverage"].exists() else "", "updated_at": coverage.get("updated_at", "")},
        "infiltration_method_gate": {"artifact_url": safe_link(paths["infiltration_method_gate"]) if paths["infiltration_method_gate"].exists() else "", "updated_at": infiltration_gate.get("updated_at", "")},
        "glazing_method_gate": {"artifact_url": safe_link(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else "", "updated_at": glazing_gate.get("updated_at", "")},
        "shading_method_gate": {"artifact_url": safe_link(paths["shading_method_gate"]) if paths["shading_method_gate"].exists() else "", "updated_at": shading_gate.get("updated_at", "")},
        "ground_contact_method_gate": {"artifact_url": safe_link(paths["ground_contact_method_gate"]) if paths["ground_contact_method_gate"].exists() else "", "updated_at": ground_contact_gate.get("updated_at", "")},
        "dynamic_thermal_mass_method_gate": {"artifact_url": safe_link(paths["dynamic_thermal_mass_method_gate"]) if paths["dynamic_thermal_mass_method_gate"].exists() else "", "updated_at": dynamic_mass_gate.get("updated_at", "")},
        "solar_radiation_method_gate": {"artifact_url": safe_link(paths["solar_radiation_method_gate"]) if paths["solar_radiation_method_gate"].exists() else "", "updated_at": radiation_gate.get("updated_at", "")},
        "solar_radiation_source": {"artifact_url": safe_link(paths["solar_radiation_source"]) if paths["solar_radiation_source"].exists() else "", "fingerprint": radiation_source.get("fingerprint", "")},
        "room_to_room_coupling_method_gate": {"artifact_url": safe_link(paths["room_to_room_coupling_method_gate"]) if paths["room_to_room_coupling_method_gate"].exists() else "", "updated_at": coupling_gate.get("updated_at", "")},
        "safety_factor_resolution": {"artifact_url": safe_link(paths["safety_factor_resolution"]) if paths["safety_factor_resolution"].exists() else "", "fingerprint": report["input_fingerprints"].get("safety_factor_resolution_fingerprint", "")},
    }
    if input_set:
        report["input_artifacts"]["calculator_input_set"] = {"artifact_url": report["calculator_input_set"]["artifact_url"], "updated_at": input_set.get("created_at", "")}
    previous_report_fingerprint = productization.fingerprint(load_json(paths["report"])) if paths["report"].exists() else ""
    report["calculation_engine_fingerprint"] = benchmark_engine_fingerprint()
    write_artifact(paths["report"], report)
    new_report_fingerprint = productization.fingerprint(report)
    if previous_report_fingerprint != new_report_fingerprint:
        productization.append_audit_event(paths["report"].parent, action="cooling_report_calculated", target=paths["report"].name, previous_fingerprint=previous_report_fingerprint, new_fingerprint=new_report_fingerprint, related_fingerprint=input_set_fingerprint, result="success")
    project["hourly_load_report"] = str(paths["report"])
    project["updated_at"] = timestamp()
    update_project(project)
    current = current_hourly_load_report_path(project)
    return {
        "id": project["id"], "hourly_load_report": report,
        "readiness": report["readiness"],
        "url": safe_link(current) if current else "", "artifact_url": safe_link(paths["report"]),
        "status": "current" if current else "stale",
    }


def heating_report_stale_reasons(project):
    if not project.get("review_dir"):
        return ["project review directory is unavailable"]
    paths = hourly_paths(project)
    candidate = existing_path(project.get("hourly_heating_load_report"), paths["heating_report"])
    if not candidate:
        return []
    report = load_json(candidate)
    fingerprints = report.get("input_fingerprints", {})
    heating_gate = load_json(paths["heating_method_gate"]) if paths["heating_method_gate"].exists() else empty_heating_method_gate()
    expected = {
        "schedule_library_updated_at": load_json(paths["schedules"]).get("updated_at", "") if paths["schedules"].exists() else "",
        "design_day_scenarios_updated_at": load_json(paths["scenarios"]).get("updated_at", "") if paths["scenarios"].exists() else "",
        "hourly_load_model_updated_at": load_json(paths["model"]).get("updated_at", "") if paths["model"].exists() else "",
        "heating_method_gate_fingerprint": heating_gate_fingerprint(heating_gate),
    }
    for key, path_key in (("envelope_library_updated_at", "envelope_library"), ("envelope_model_updated_at", "envelope_model")):
        expected[key] = load_json(paths[path_key]).get("updated_at", "") if paths[path_key].exists() else ""
    infiltration_gate = load_json(paths["infiltration_method_gate"]) if paths["infiltration_method_gate"].exists() else empty_infiltration_method_gate()
    expected["infiltration_method_gate_updated_at"] = infiltration_gate.get("updated_at", "")
    glazing_gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    expected["glazing_method_gate_updated_at"] = glazing_gate.get("updated_at", "")
    expected["evidence_fusion_fingerprint"] = load_json(paths["evidence_fusion"]).get("fingerprint", "") if paths["evidence_fusion"].exists() else ""
    if paths["safety_factor_resolution"].exists() or "safety_factor_resolution_fingerprint" in fingerprints:
        expected["safety_factor_resolution_fingerprint"] = safety_factor_resolution.validate(load_json(paths["safety_factor_resolution"]) if paths["safety_factor_resolution"].exists() else safety_factor_resolution.empty_safety_factor_resolution()).get("fingerprint", "")
    if fingerprints.get("calculator_input_set_fingerprint"):
        snapshot, _pointer = _load_input_snapshot(paths, fingerprints["calculator_input_set_fingerprint"])
        if not snapshot:
            return ["calculator input snapshot is unavailable"]
        current_assembly, _ = _assemble_project_inputs(project, snapshot.get("selected_scenario_ids", []))
        if current_assembly.get("input_fingerprint") != snapshot.get("input_fingerprint"):
            return ["calculator input snapshot is stale"]
        expected["calculator_input_set_fingerprint"] = snapshot.get("input_fingerprint", "")
        expected["project_context_fingerprint"] = _input_context(paths).get("fingerprint", "")
        expected["calculator_input_overrides_fingerprint"] = _input_overrides(paths).get("fingerprint", "")
    if "selected_heating_scenario_ids" in fingerprints:
        expected["selected_heating_scenario_ids"] = sorted(fingerprints.get("selected_heating_scenario_ids", []))
    labels = {
        "schedule_library_updated_at": "schedule library",
        "design_day_scenarios_updated_at": "heating scenarios",
        "hourly_load_model_updated_at": "heating room inputs",
        "heating_method_gate_fingerprint": "heating method gate",
        "envelope_library_updated_at": "envelope library",
        "envelope_model_updated_at": "envelope model",
        "infiltration_method_gate_updated_at": "infiltration method gate",
        "glazing_method_gate_updated_at": "glazing method gate",
        "evidence_fusion_fingerprint": "evidence fusion",
        "selected_heating_scenario_ids": "selected heating scenarios",
        "calculator_input_set_fingerprint": "calculator input snapshot",
        "project_context_fingerprint": "project context",
        "calculator_input_overrides_fingerprint": "calculator overrides",
    }
    return [f"{labels.get(key, key)} changed" for key, value in expected.items() if fingerprints.get(key) != value]


def current_hourly_heating_load_report_path(project):
    if not project.get("review_dir"):
        return None
    paths = hourly_paths(project)
    candidate = existing_path(project.get("hourly_heating_load_report"), paths["heating_report"])
    if not candidate:
        return None
    if heating_report_stale_reasons(project):
        return None
    return candidate




def ensure_review_dir(project):
    if not project.get("review_dir"):
        raise ValueError("Analyse the PDF before saving hourly design-day inputs.")


def write_artifact(path, artifact):
    path = Path(path)
    previous = ""
    if path.exists():
        try:
            previous = productization.fingerprint(load_json(path))
        except Exception:
            previous = productization.file_hash(path)
    new_fingerprint = productization.fingerprint(artifact)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    if previous != new_fingerprint:
        productization.append_audit_event(path.parent, action="artifact_written", target=path.name, previous_fingerprint=previous, new_fingerprint=new_fingerprint, result="success")


def artifact_response(project, key, artifact, summary, path):
    return {
        "id": project["id"], key: artifact, "readiness": summary,
        "url": safe_link(path) if path.exists() else "", "artifact_url": safe_link(path) if path.exists() else "",
        "status": "current" if path.exists() else "not_saved",
    }








def api_ai_preliminary_model(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    check_freshness = query.get("check_freshness", [None])[0]
    return ai_preliminary_service.get(
        sys.modules[__name__], project, query.get("view", ["full"])[0],
        None if check_freshness is None else check_freshness == "1",
    )





def _project_for_job_status(project_id):
    """A new upload has a predictable job folder before analysis persists review_dir."""
    project = project_by_id(project_id)
    return {**project, "review_dir": project.get("review_dir") or str(WEB_REVIEW / project["id"])}


def api_skill_workflow(request):
    query = parse_qs(urlparse(request.path).query)
    project = _project_for_job_status(query.get("project_id", [""])[0])
    return skill_workflow_service.get(sys.modules[__name__], project)


def api_save_skill_workflow(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    if str(data.get("action", "start")) in {"start", "retry", "resume", "restart"}:
        require_started(project)
    return skill_workflow_service.post(sys.modules[__name__], project, data)







def api_calculation_status(request):
    query = parse_qs(urlparse(request.path).query)
    return calculation_service.status(sys.modules[__name__], _project_for_job_status(query.get("project_id", [""])[0]))


def api_start_calculation(request):
    """Rebuild the draft model, confirm the cooled rooms and calculate, as one server-side job."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    require_started(project)
    if not project.get("reasoning_packet"):
        raise ValueError("Prepare the drawing pages before calculating.")
    return calculation_service.start(sys.modules[__name__], project, data)




def api_page_reading_status(request):
    query = parse_qs(urlparse(request.path).query)
    return page_inventory_service.status(sys.modules[__name__], _project_for_job_status(query.get("project_id", [""])[0]))


def api_page_reading(request):
    """Pass 1 of the PDF review: read every page with the AI (start / retry), or switch it on or off for the job."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    action = data.get("action", "start")
    if action == "set_enabled":
        return page_inventory_service.set_enabled(sys.modules[__name__], project, data)
    if action in {"start", "retry", "resume", "restart"}:
        require_started(project)
        if action == "restart" and page_inventory_service._JOB.request_restart(project, data.get("expected_run_id")) is not None:
            return page_inventory_service.status(sys.modules[__name__], project)
        if action in {"resume", "restart"}:
            from backend.job_progress import stage_blocker, blocked_status
            reason = stage_blocker(project, "pages")
            if reason:
                return blocked_status(page_inventory_service.status(sys.modules[__name__], project), reason)
        return page_inventory_service.start(sys.modules[__name__], project, data)
    raise ValueError("Page reading action must be start, retry, resume, restart or set_enabled.")


def api_quick_fix(request):
    """The quick-fix screen: every room's name, use, area, people and cooled-or-not, and every room's windows."""
    from backend import quick_fix_service
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "viewer")
    return quick_fix_service.get(sys.modules[__name__], project)


def api_save_quick_fix(request):
    """Save a batch of quick fixes (all checked before any is saved); the page then updates the load."""
    from backend import calculation_service, quick_fix_service
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or "")
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    reviewer = " ".join(str(data.get("reviewer") or "").split())[:80] or "Quick fixes"
    return calculation_service.save_when_idle(
        project, lambda: quick_fix_service.save(sys.modules[__name__], project, data, reviewer))


def api_result_status(request):
    """What in the job's result is still assumed, a placeholder or still to find; plus the job details for the report."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    return {**result_status_service.gather(sys.modules[__name__], project), "job": job_service.job_setup(project)}


def api_ai_usage(request):
    """How much AI a job has used: calls, tokens and time, by pass and by provider/model; plus the chosen provider."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    try:
        provider = ai_provider.chosen()
    except ai_provider.ProviderUnavailable as error:
        provider = f"invalid: {error}"
    return {**ai_provider.usage_summary(project["review_dir"]), "provider": provider,
            "model": os.environ.get("ARCHIE_AI_MODEL", "") or ai_provider.DEFAULT_MODELS.get(provider, "default"),
            "configured": ai_provider.configured()}



def api_drawing_tasks_status(request):
    query = parse_qs(urlparse(request.path).query)
    return drawing_tasks_service.status(sys.modules[__name__], _project_for_job_status(query.get("project_id", [""])[0]))


def api_phase1_supervisor(request, save=False):
    from backend import phase1_supervisor_service
    if not save:
        query = parse_qs(urlparse(request.path).query)
        project = _project_for_job_status(query.get("project_id", [""])[0])
        return phase1_supervisor_service.status(sys.modules[__name__], project)
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    security.require_project_role(project, request._identity(), "editor")
    ensure_review_dir(project)
    action = data.get("action", "start")
    if action not in {"start", "retry", "resume", "restart"}:
        raise ValueError("Choose start, retry, resume or restart.")
    require_started(project)
    return phase1_supervisor_service.start(sys.modules[__name__], project, action=action,
                                           expected_run_id=data.get("expected_run_id"))


def api_drawing_tasks(request):
    """The AI answers the drawing tasks (scale, room outlines, north, walls, openings, kitchen equipment): start or retry."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    if data.get("action", "start") in {"start", "retry", "resume", "restart"}:
        require_started(project)
        if data.get("action") == "restart" and drawing_tasks_service._JOB.request_restart(project, data.get("expected_run_id")) is not None:
            return drawing_tasks_service.status(sys.modules[__name__], project)
        from backend.job_progress import stage_blocker, blocked_status
        reason = stage_blocker(project, "rooms")
        if reason:
            return blocked_status(drawing_tasks_service.status(sys.modules[__name__], project), reason)
        return drawing_tasks_service.start(sys.modules[__name__], project, then_skills=True, action=data.get("action", "start"), expected_run_id=data.get("expected_run_id"))   # the skills then see the new rooms
    raise ValueError("Drawing tasks action must be start, retry, resume or restart.")


def api_page_extraction_status(request):
    query = parse_qs(urlparse(request.path).query)
    return page_extraction_service.status(sys.modules[__name__], _project_for_job_status(query.get("project_id", [""])[0]),
                                          query.get("kind", ["equipment_appliances"])[0])


def api_page_extraction(request):
    """Pass 2 of the PDF review: read values from the pages pass 1 flagged (start / retry), or review a finding."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    action = data.get("action", "start")
    if action == "review":
        return page_extraction_service.review(sys.modules[__name__], project, data)
    if action in {"start", "retry", "resume", "restart"}:
        require_started(project)
        if action == "restart" and page_extraction_service._JOB.request_restart(project, data.get("expected_run_id")) is not None:
            return page_extraction_service.status(sys.modules[__name__], project)
        if action in {"resume", "restart"}:
            from backend.job_progress import stage_blocker, blocked_status
            reason = stage_blocker(project, "equipment")
            if reason:
                return blocked_status(page_extraction_service.status(sys.modules[__name__], project), reason)
        return page_extraction_service.start(sys.modules[__name__], project, data)
    raise ValueError("Page extraction action must be start, retry, resume, restart or review.")


def api_job_status(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    return job_service.status(sys.modules[__name__], project)


def api_new_job_status(request):
    """How far a new upload has got: reading the PDF, then preparing its drawing pages."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    from backend import new_job_service, read_timeline
    # "Usually about N minutes" on the Read page: this computer's own recent reads (first-run plan, Task 6.5).
    return {**new_job_service.status(sys.modules[__name__], project), "usual_minutes": read_timeline.usual_minutes(WEB_REVIEW)}


def api_start_new_job(request):
    """Read a new upload's PDF and prepare its default drawing pages on the server (the page can be closed)."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    security.require_project_role(project, request._identity(), "editor")
    from backend import new_job_service
    return new_job_service.start(sys.modules[__name__], project, data)


def api_job_check(request):
    """The check screen between upload and reading: the PDF's pages, the default choice, and whether it can start."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    role = security.require_project_role(project, request._identity(), "viewer")
    from backend import job_start_service
    result = job_start_service.check(sys.modules[__name__], project)
    if security.ROLE_RANK.get(role, 0) < security.ROLE_RANK["editor"]:
        # Page previews are editor-only (/api/page-thumbnail), so a viewer gets none rather than broken images.
        result["pages"] = [{**row, "thumbnail": ""} for row in result["pages"]]
    from backend import read_timeline
    return {"project_id": project["id"], **result, "usual_minutes": read_timeline.usual_minutes(WEB_REVIEW)}


def api_job_start(request):
    """The Start button: read the chosen pages (and confirm a typed site address); starts the AI once."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    security.require_project_role(project, request._identity(), "editor")
    from backend import job_start_service
    return {"project_id": project["id"], **job_start_service.start(sys.modules[__name__], project, data)}


def page_thumbnail(request):
    """One page's preview image. The file is the one the job's packet.json names for that page, never a path from the
    request; editor-only, like the other raw drawing files served by /api/artifact."""
    query = parse_qs(urlparse(request.path).query)
    project_id = query.get("project_id", [""])[0]
    project = project_by_id(project_id)
    # Access first, so someone without it gets the same answer whether or not the job folder exists.
    security.require_project_role(project, request._identity(), "editor")
    root = Path(project.get("review_dir", "")).resolve()
    if project_id != Path(project_id).name or root != WEB_REVIEW.resolve() / project_id or not root.is_dir():
        raise ValueError("Page preview is unavailable.")
    from backend import job_start_service
    path = job_start_service.thumbnail_path(project, int(query.get("page", [""])[0]))
    if path is None:
        raise ValueError("Page preview is unavailable.")
    return path


def api_job_plan(request):
    """Read the current room outline and load data for the job workspace."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    role = security.require_project_role(project, request._identity(), "viewer")
    from backend import job_plan_service
    plan = job_plan_service.get(sys.modules[__name__], project)
    if security.ROLE_RANK.get(role, 0) < security.ROLE_RANK["editor"]:
        # The drawing drawn under the rooms is an editor-only file (/api/artifact): a viewer's plan has none rather
        # than a broken image.
        plan["pages"] = [{**row, "preview_url": ""} for row in plan.get("pages") or []]
    return plan


def api_setpoint_comparison(request):
    """Read-only: the indoor setpoint comparison for the job's saved cooling result (worked out once per result)."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    from backend import setpoint_comparison_service
    return {"project_id": project["id"], **setpoint_comparison_service.get(project)}


def api_unit_sizes(request):
    """Read-only: the unit sizes the contractor's report suggests (one ducted system for the whole building, or a
    split per room), from the job's saved final load. Nothing is shown for a final load that is out of date."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    from backend import ai_preliminary_service, contractor_report, job_plan_service
    plan = job_plan_service.get(sys.modules[__name__], project)
    status = plan.get("status") or {}
    peak = (plan.get("final_report") or {}).get("included_scope_peak") or {}
    total = peak.get("final_design_total_kw", peak.get("design_total_kw"))
    if not status.get("results_ready") or total is None:
        return {"project_id": project["id"], "status": "not_calculated", "reason": "The final load hasn't been calculated."}
    if status.get("result_stale"):
        return {"project_id": project["id"], "status": "stale", "reason": "The final load is out of date; update it first."}
    paths = ai_preliminary_service._paths(project)
    full = load_json(paths["report"]) if paths["report"].exists() else {}
    input_set = load_json(paths["current_set"]) if paths["current_set"].exists() else {}
    plan_rooms = [row for row in plan.get("rooms", []) if isinstance(row, dict) and row.get("name")]
    dwelling = ((input_set.get("room_use_resolution") or {}).get("dwelling_context") or {}).get("is_dwelling") is True
    config = contractor_report.sizes()
    return {"project_id": project["id"], "status": "calculated", "dwelling": dwelling,
            "ducted": contractor_report.ducted(total, dwelling),
            "rooms": contractor_report.room_sizing(full, plan_rooms),
            "rule": config.get("rule", ""), "rating_note": config.get("rating_note", ""),
            "wall_split_kw": config.get("wall_split_kw", []), "ducted_kw": config.get("ducted_kw", []),
            "sources": [text for text in (config.get("wall_split_source"), config.get("ducted_source")) if text]}


def api_heating_summary(request):
    """Read-only: the job's design heating load from its saved heating report, or why there is none."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    from backend import heating_summary_service
    return {"project_id": project["id"], **heating_summary_service.get(sys.modules[__name__], project)}


def api_assumption_range(request):
    """Read-only: how far the saved cooling load could move with the facts the drawings don't settle, one unknown at a
    time (worked out once per saved result, in the background, on a copy of the job)."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    ensure_review_dir(project)
    from backend import assumption_range_service
    return {"project_id": project["id"], **assumption_range_service.get(project)}


def api_architect_questions(request):
    """Read-only: the "Ask the architect" list, ranked by how much each answer could move the load."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    ensure_review_dir(project)
    from backend import architect_questions_service
    return {"project_id": project["id"], **architect_questions_service.get(project)}


def api_save_architect_questions(request):
    """Mark questions asked (or not), or put an architect's answer in (window glass, a construction, north)."""
    from backend import architect_questions_service, calculation_service
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or "")
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    if data.get("action") == "answer" and calculation_service._JOB.status(project).get("status") in {"queued", "running", "stopping"}:
        raise ValueError("A calculation is running. Wait for it to finish, then save the answer.")
    return {"project_id": project["id"], **architect_questions_service.post(sys.modules[__name__], project, data)}


def api_job_summary(request):
    """Read-only: the job's answer so far (the saved load, how complete it is) and its one to-do list, ordered by how
    much each item could change the load, for the card at the top of every job step."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    # No review_dir yet means the PDF is still being read: the summary answers that itself, it is not an error.
    from backend import job_summary_service
    return {"project_id": project["id"], **job_summary_service.get(sys.modules[__name__], project)}


def api_result_label(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    ensure_review_dir(project)
    from backend import job_service, result_label_service
    return {"project_id": project["id"], **result_label_service.label(
        project, status=job_service.status(sys.modules[__name__], project))}


def api_save_job(request):
    """Job setup (name, address, building type, what's above), typed room areas and ceiling heights."""
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    if urlparse(request.path).path == "/api/job-setup":
        job_service.save_job_setup(project, data)
        job_service.apply_roof_answer(sys.modules[__name__], project)
    elif urlparse(request.path).path == "/api/room-height-override":
        job_service.save_height_override(project, data)
    else:
        job_service.save_area_override(project, data)
    return job_service.status(sys.modules[__name__], project)





def api_room_use_resolution(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    return room_use_resolution_service.get(sys.modules[__name__], project)



def api_reviewer_room_geometry(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    ensure_review_dir(project)
    return reviewer_room_geometry_service.get(sys.modules[__name__], project)









def api_save_ai_preliminary_model(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    if data.get("action") == "run":
        require_started(project)
    return ai_preliminary_service.post(sys.modules[__name__], project, data)









def api_save_room_use_resolution(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    return room_use_resolution_service.post(sys.modules[__name__], project, data)



def api_save_reviewer_room_geometry(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    ensure_review_dir(project)
    return reviewer_room_geometry_service.post(sys.modules[__name__], project, data)






def api_parity_report(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    parity_dir = benchmark_case_dir(project)
    case_path = parity_dir / "benchmark_case.json"
    report_path = parity_dir / "reports" / "parity_report.json"
    markdown_path = parity_dir / "reports" / "parity_report.md"
    html_path = parity_dir / "reports" / "parity_report.html"
    csv_path = parity_dir / "reports" / "parity_report.csv"
    case = load_json(case_path) if case_path.exists() else {}
    saved = load_json(report_path) if report_path.exists() else {}
    report = benchmark_service.read(sys.modules[__name__], project, case, saved) if saved else saved
    acceptance_stale = report.get("validation", {}).get("status") == "stale"
    exports_outdated = ((saved.get("status") == "validated" and report.get("status") != "validated")
                        or bool(saved.get("validation") and saved.get("validation") != report.get("validation")))
    return {
        "id": project["id"],
        "case": case,
        "report": report,
        "case_url": safe_link(case_path) if case_path.exists() else "",
        "report_url": safe_link(report_path) if report_path.exists() and not exports_outdated else "",
        "markdown_url": safe_link(markdown_path) if markdown_path.exists() and not exports_outdated else "",
        "html_url": safe_link(html_path) if html_path.exists() and not exports_outdated else "",
        "csv_url": safe_link(csv_path) if csv_path.exists() and not exports_outdated else "",
        "status": "stale" if acceptance_stale else "current" if project.get("parity_report") and report_path.exists() else ("stale" if report_path.exists() else "not_run"),
    }


def api_save_parity_report(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    case = data.get("benchmark_case", data.get("case"))
    if not case:
        raise ValueError("Provide a benchmark_case reconciliation before running a parity report.")
    case = validate_benchmark_case(case)
    review_dir = Path(project["review_dir"])
    parity_dir = benchmark_case_dir(project)
    for name in ("source", "archie", "reference", "reports"):
        (parity_dir / name).mkdir(parents=True, exist_ok=True)
    case_path = parity_dir / "benchmark_case.json"
    report_path = parity_dir / "reports" / "parity_report.json"
    markdown_path = parity_dir / "reports" / "parity_report.md"
    html_path = parity_dir / "reports" / "parity_report.html"
    csv_path = parity_dir / "reports" / "parity_report.csv"
    heat_path = current_heat_load_report_path(project, review_dir / "design_requirements.json")
    hourly_path = current_hourly_load_report_path(project)
    archie_results = data.get("archie_results")
    if archie_results is None:
        archie_results = (
            archie_results_from_hourly_load_report(load_json(hourly_path)) if hourly_path
            else (archie_results_from_heat_report(load_json(heat_path)) if heat_path else {"peak": {}, "rooms": [], "zones": []})
        )
    report = benchmark_service.prepare(sys.modules[__name__], project, case, archie_results,
                                       action=data.get("action", "build"), data=data)
    case_path.write_text(json.dumps(case, indent=2), encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_benchmark_html(report), encoding="utf-8")
    csv_path.write_text(render_benchmark_csv(report), encoding="utf-8")
    project["parity_case"] = str(case_path)
    project["parity_report"] = str(report_path)
    project["updated_at"] = timestamp()
    update_project(project)
    return {
        "id": project["id"],
        "case": case,
        "report": report,
        "case_url": safe_link(case_path),
        "report_url": safe_link(report_path),
        "markdown_url": safe_link(markdown_path),
        "html_url": safe_link(html_path),
        "csv_url": safe_link(csv_path),
    }


def benchmark_case_dir(project):
    return ROOT / "output" / "benchmark_cases" / safe_folder_name(project["id"])



def api_save_design_requirements(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or data.get("id", ""))
    if not project.get("vision_response"):
        raise ValueError("Create a reasoning packet before saving design inputs.")
    requirements = validate_design_requirements(data.get("requirements", data))
    review_dir = Path(project["review_dir"])
    requirements, rules_resolution = au_ventilation_rules_service.apply_to_requirements(project, requirements)
    requirements = validate_design_requirements(requirements)
    requirements_path = review_dir / "design_requirements.json"
    requirements_path.write_text(json.dumps(requirements, indent=2), encoding="utf-8")
    result = rebuild_reasoning_packet(project, requirements_path)
    project.pop("parity_report", None)
    project["design_requirements"] = str(requirements_path)
    project["reasoning_packet"] = result["reasoning_packet_raw"]
    project["updated_at"] = timestamp()
    update_project(project, removed=["parity_report"])
    response = result["response"]
    response.update({
        "requirements_url": safe_link(requirements_path),
        "requirements": requirements,
        "requirements_readiness": requirements_summary(requirements),
        "room_suggestions": project_room_suggestions(project),
        "heat_load_status": "stale" if (review_dir / "heat_load_report.json").exists() else "not_calculated",
        "ventilation_status": "stale" if (review_dir / "ventilation_report.json").exists() else "not_calculated",
        "ventilation_rules_resolution": rules_resolution,
    })
    return response


def api_heat_load(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    requirements_path = Path(project["review_dir"]) / "design_requirements.json"
    heat_load_path = current_heat_load_report_path(project, requirements_path)
    legacy_heat_load_path = existing_path(project.get("heat_load_report"), requirements_path.with_name("heat_load_report.json"))
    return {
        "id": project["id"],
        "report": load_json(legacy_heat_load_path) if legacy_heat_load_path else {},
        "status": "current" if heat_load_path else ("stale" if legacy_heat_load_path else "not_calculated"),
        "url": safe_link(legacy_heat_load_path) if legacy_heat_load_path else "",
        "legacy": True,
        "deprecated": True,
        "message": "Legacy flat cooling report is read-only. New cooling calculations use /api/hourly-load-report.",
    }


def api_save_heat_load(request):
    raise ValueError("The legacy cooling calculation endpoint is retired. Use /api/hourly-load-report.")








def project_room_suggestions(project):
    ai_input_path = project.get("ai_input")
    if not ai_input_path or not Path(ai_input_path).exists():
        return []
    ai_input = load_json(ai_input_path)
    building_rooms = ai_input.get("building_model", {}).get("rooms", [])
    extracted_rooms = ai_input.get("design_inputs", {}).get("rooms", [])
    suggestions = []
    seen = set()
    for room in building_rooms + extracted_rooms:
        if not isinstance(room, dict):
            continue
        label = str(room.get("name", "")).strip()
        if not label:
            continue
        source_page = room.get("source_page", "")
        key = (label.lower(), source_page)
        if key in seen:
            continue
        seen.add(key)
        suggestions.append({
            "label": label,
            "area": room.get("area", ""),
            "source_page": source_page,
        })
    return suggestions


def save_project_vision_response(project, raw_json, source_label="manual_chatgpt", model_note="",
                                attached_pages=None, defer_outcome=False):
    raw_text = raw_json if isinstance(raw_json, str) else json.dumps(raw_json, ensure_ascii=False)
    attempt = _archive_vision_attempt(project, raw_text, model_note, source_label, attached_pages)
    attempt_path = Path(project["review_dir"]) / "chatgpt_runs" / attempt["attempt_id"] / "attempt.json"
    vision_path = Path(project["review_dir"]) / "vision_response.json"
    previous_response = vision_path.read_bytes() if vision_path.is_file() else None
    try:
        if not project.get("ai_input") or not project.get("chatgpt_packet"):
            raise ValueError("Create the ChatGPT packet before pasting a vision response.")

        review_dir = Path(project["review_dir"])
        vision = parse_pasted_json(raw_text)
        if not isinstance(vision, dict):
            raise ValueError("Vision response must be a JSON object.")
        vision.setdefault("provider", "chatgpt_manual")
        vision.setdefault("model", "manual_vision_review")
        vision["source"] = source_label or "manual_chatgpt"
        candidate_review_path = existing_path(project.get("candidate_review"), review_dir / "candidate_review.json")
        candidate_review = load_json(candidate_review_path) if candidate_review_path else {}
        vision = normalise_vision(vision, candidate_review)
        if source_label == "no_ai_evidence":
            vision.update(provider="none", model="none", evidence_source="none",
                          evidence_note="No AI reply — started without AI evidence")

        staged_path = Path(project["review_dir"]) / "chatgpt_runs" / attempt["attempt_id"] / "candidate_vision_response.json"
        staged_path.write_text(json.dumps(vision, indent=2, ensure_ascii=False), encoding="utf-8")
        staged_path.replace(vision_path)
        reasoning = rebuild_reasoning_packet(project, review_dir / "design_requirements.json")
        validation = load_json(reasoning["vision_validation_path"])
        result_counts = _vision_result_counts(vision, validation, reasoning)
        if not defer_outcome:
            attempt.update({"outcome": "accepted",
                "outcome_detail": "Reply parsed and the reasoning packet was rebuilt.",
                "result_counts": result_counts, "completed_at": timestamp()})
            _write_vision_attempt(attempt_path, attempt)
        reasoning["attempt"] = _public_vision_attempt(project, attempt)
        reasoning["attempt"]["result_counts"] = result_counts
        return reasoning
    except Exception as error:
        if previous_response is None:
            vision_path.unlink(missing_ok=True)
        else:
            restore_path = vision_path.with_name(vision_path.name + ".restore.tmp")
            restore_path.write_bytes(previous_response)
            restore_path.replace(vision_path)
        attempt.update({"outcome": "rejected", "outcome_detail": str(error), "completed_at": timestamp()})
        _write_vision_attempt(attempt_path, attempt)
        raise


def _archive_vision_attempt(project, raw_text, model_note="", source_label="manual_chatgpt", attached_pages=None):
    review_dir = Path(project["review_dir"]).resolve()
    attempts_root = review_dir / "chatgpt_runs"
    attempts_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    while True:
        attempt_id = f"{stamp}_{uuid.uuid4().hex[:12]}"
        attempt_dir = attempts_root / attempt_id
        try:
            attempt_dir.mkdir()
            break
        except FileExistsError:
            continue

    (attempt_dir / "raw_reply.txt").write_text(raw_text, encoding="utf-8")
    packet_fingerprint = ""
    prompt_fingerprint = ""
    packet_pages = []
    attached = []
    if isinstance(attached_pages, list):
        for page in attached_pages:
            if type(page) is int and page > 0 and page not in attached:
                attached.append(page)
    provenance_error = ""
    try:
        packet_folder = (project.get("chatgpt_packet") or {}).get("folder", "")
        if not packet_folder:
            raise ValueError("Current packet folder is unavailable.")
        packet_dir = Path(packet_folder)
        if not packet_dir.is_absolute():
            packet_dir = review_dir / packet_dir
        packet_dir = packet_dir.resolve()
        packet_dir.relative_to(review_dir)
        if packet_dir.is_dir():
            prompt_path = packet_dir / "prompt.md"
            prompt_fingerprint = _sha256_file(prompt_path) if prompt_path.is_file() else ""
            packet_fingerprint = _sha256_tree(packet_dir)
            packet_pages = _chatgpt_packet_pages(packet_dir)
        else:
            provenance_error = "Current packet folder is unavailable."
    except (OSError, ValueError, TypeError) as error:
        provenance_error = f"Packet provenance could not be captured: {error}"
    attempt = {
        "attempt_id": attempt_id,
        "created_at": timestamp(),
        "created_at_epoch_ns": time.time_ns(),
        "model_note": str(model_note or "").strip()[:300],
        "source_label": str(source_label or "manual_chatgpt"),
        "packet_fingerprint": packet_fingerprint,
        "prompt_fingerprint": prompt_fingerprint,
        "packet_pages": packet_pages,
        "attached_pages": attached,
        "provenance_error": provenance_error,
        "raw_reply_sha256": hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
        "outcome": "processing",
        "outcome_detail": "Reply archived; parsing is in progress.",
        "raw_reply_path": "raw_reply.txt",
    }
    _write_vision_attempt(attempt_dir / "attempt.json", attempt)
    return attempt


def _write_vision_attempt(path, attempt):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(attempt, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_tree(folder):
    folder = Path(folder)
    digest = hashlib.sha256()
    for path in sorted(item for item in folder.rglob("*") if item.is_file() and not item.is_symlink()):
        digest.update(path.relative_to(folder).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(_sha256_file(path)))
    return digest.hexdigest()


def _chatgpt_packet_pages(packet_dir):
    try:
        manifest = load_json(Path(packet_dir) / "manifest.json")
    except (OSError, ValueError, TypeError):
        manifest = {}
    pages = set()
    entries = manifest.get("screenshots_kept_for_reasoning", []) if isinstance(manifest, dict) else []
    for entry in entries:
        try:
            pages.add(int(entry["page"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not pages:
        for path in (Path(packet_dir) / "screenshots").glob("page_*.png"):
            match = re.match(r"page_(\d+)", path.name)
            if match:
                pages.add(int(match.group(1)))
    return sorted(pages)


def _vision_result_counts(vision, validation, reasoning):
    result = vision.get("result", {}) if isinstance(vision, dict) else {}
    if not isinstance(result, dict):
        result = {}
    geometry = result.get("geometry_review", {})
    layered = result.get("layered_geometry", {})
    extraction = result.get("auto_extraction", {})
    manifest = load_json(reasoning["reasoning_packet_raw"]["manifest"])
    return {
        "validation_issues": int(validation.get("issue_count", 0) or 0),
        "geometry_review_pages": len(geometry.get("pages", [])) if isinstance(geometry, dict) else 0,
        "layered_geometry_pages": len(layered.get("pages", [])) if isinstance(layered, dict) else 0,
        "auto_extraction_entities": len(extraction.get("entities", [])) if isinstance(extraction, dict) else 0,
        "geometry_verification_status": manifest.get("geometry_verification_status", ""),
    }


def _public_vision_attempt(project, attempt):
    public = {key: value for key, value in attempt.items() if key != "raw_reply_path"}
    public["raw_reply_url"] = safe_link(Path(project["review_dir"]) / "chatgpt_runs" / attempt["attempt_id"] / "raw_reply.txt")
    return public


def _finalize_vision_attempt(project, attempt, *, outcome, detail, result_counts=None):
    attempt_dir = Path(project["review_dir"]) / "chatgpt_runs" / str(attempt.get("attempt_id", ""))
    metadata_path = attempt_dir / "attempt.json"
    current = load_json(metadata_path) if metadata_path.is_file() else dict(attempt)
    current.update({"outcome": outcome, "outcome_detail": str(detail or "")[:1000], "completed_at": timestamp()})
    if result_counts is not None:
        current["result_counts"] = result_counts
    _write_vision_attempt(metadata_path, current)
    return _public_vision_attempt(project, current)


def vision_response_attempt_history(project):
    attempts_root = Path(project["review_dir"]) / "chatgpt_runs"
    attempts = []
    if attempts_root.is_dir():
        for metadata_path in attempts_root.glob("*/attempt.json"):
            try:
                metadata = load_json(metadata_path)
            except (OSError, ValueError):
                continue
            if isinstance(metadata, dict):
                attempts.append(_public_vision_attempt(project, metadata))
    return sorted(attempts, key=lambda item: (item.get("created_at_epoch_ns", 0), item.get("attempt_id", "")), reverse=True)


def rebuild_reasoning_packet(project, requirements_path=None):
    review_dir = Path(project["review_dir"])
    vision_path = Path(project.get("vision_response") or review_dir / "vision_response.json")
    chatgpt_packet_dir = Path(project["chatgpt_packet"]["folder"])
    reasoning = create_reasoning_packet_from_vision(
        project["ai_input"],
        vision_path,
        chatgpt_packet_dir,
        review_dir / "reasoning_packet",
        zip_packet=True,
        vector_geometry_path=existing_path(project.get("vector_geometry"), review_dir / "vector_geometry.json"),
        dimension_wall_matches_path=existing_path(project.get("dimension_wall_matches"), review_dir / "dimension_wall_matches.json"),
        candidate_review_path=existing_path(project.get("candidate_review"), review_dir / "candidate_review.json"),
        design_requirements_path=requirements_path if requirements_path and Path(requirements_path).exists() else existing_path(project.get("design_requirements"), review_dir / "design_requirements.json"),
        heat_load_report_path=current_heat_load_report_path(project, requirements_path or review_dir / "design_requirements.json"),
        ventilation_report_path=current_ventilation_report_path(project, requirements_path or review_dir / "design_requirements.json"),
        thermal_evidence_path=existing_path(project.get("thermal_evidence"), review_dir / "thermal_evidence.json"),
        thermal_model_path=existing_path(project.get("thermal_model"), review_dir / "thermal_model.json"),
    )

    validation_path = vision_path.with_name("vision_validation.json")
    coordinate_path = vision_path.with_name("coordinate_review.json")
    geometry_confirmation_path = vision_path.with_name("geometry_confirmation.json")
    manifest = load_json(reasoning["manifest"])
    requirements = load_json(requirements_path) if requirements_path and Path(requirements_path).exists() else empty_design_requirements()
    heat_load_path = current_heat_load_report_path(project, requirements_path or review_dir / "design_requirements.json")
    ventilation_path = current_ventilation_report_path(project, requirements_path or review_dir / "design_requirements.json")
    response = {
        "id": project["id"],
        "status": "created",
        "geometry_verification_status": manifest.get("geometry_verification_status", "geometry_not_vision_verified"),
        "vision_response_url": safe_link(vision_path),
        "vision_validation_url": safe_link(validation_path),
        "coordinate_review_url": safe_link(coordinate_path),
        "geometry_confirmation_url": safe_link(geometry_confirmation_path) if geometry_confirmation_path.exists() else "",
        "reasoning_packet": link_pipeline_files(reasoning),
        "reasoning_manifest_url": safe_link(reasoning["manifest"]),
        "reasoning_prompt_url": safe_link(reasoning["prompt"]),
        "reasoning_zip_url": safe_link(reasoning["zip"]) if reasoning.get("zip") else "",
        "issue_count": load_json(validation_path).get("issue_count", 0),
        "requirements": requirements,
        "requirements_readiness": requirements_summary(requirements),
        "heat_load_report_url": safe_link(heat_load_path) if heat_load_path else "",
        "heat_load_status": "current" if heat_load_path else ("stale" if (review_dir / "heat_load_report.json").exists() else "not_calculated"),
        "ventilation_report_url": safe_link(ventilation_path) if ventilation_path else "",
        "ventilation_status": "current" if ventilation_path else ("stale" if (review_dir / "ventilation_report.json").exists() else "not_calculated"),
    }
    return {
        "response": response,
        "reasoning_packet_raw": reasoning,
        "vision_response_path": str(vision_path),
        "vision_validation_path": str(validation_path),
        "coordinate_review_path": str(coordinate_path),
        "geometry_confirmation_path": str(geometry_confirmation_path) if geometry_confirmation_path.exists() else "",
    }


def current_heat_load_report_path(project, requirements_path):
    requirements_path = Path(requirements_path)
    candidate = existing_path(project.get("heat_load_report"), requirements_path.with_name("heat_load_report.json"))
    if not candidate or not requirements_path.exists():
        return None
    report = load_json(candidate)
    requirements = load_json(requirements_path)
    if report.get("requirements_updated_at") != requirements.get("updated_at"):
        return None
    library, model = envelope_artifacts(project)
    return candidate if report.get("envelope_library_updated_at", "") == library.get("updated_at", "") and report.get("envelope_model_updated_at", "") == model.get("updated_at", "") else None


def current_ventilation_report_path(project, requirements_path):
    requirements_path = Path(requirements_path)
    candidate = existing_path(project.get("ventilation_report"), requirements_path.with_name("ventilation_report.json"))
    if not candidate or not requirements_path.exists():
        return None
    report = load_json(candidate)
    requirements = load_json(requirements_path)
    return candidate if report.get("requirements_updated_at") == requirements.get("updated_at") else None


def current_hourly_load_report_path(project):
    if not project.get("review_dir"):
        return None
    paths = hourly_paths(project)
    candidate = existing_path(project.get("hourly_load_report"), paths["report"])
    if not candidate or any(not paths[name].exists() for name in ("requirements", "schedules", "scenarios", "model")):
        return None
    report = load_json(candidate)
    if paths["calculation_input_evidence"].exists() and calculation_extraction_service.input_artifacts_current(
            Path(project["review_dir"]), load_json(paths["calculation_input_evidence"])) is False:
        return None
    fingerprints = report.get("input_fingerprints", {})
    expected = {
        "requirements_updated_at": load_json(paths["requirements"]).get("updated_at", ""),
        "schedule_library_updated_at": load_json(paths["schedules"]).get("updated_at", ""),
        "design_day_scenarios_updated_at": load_json(paths["scenarios"]).get("updated_at", ""),
        "hourly_load_model_updated_at": load_json(paths["model"]).get("updated_at", ""),
    }
    library, model = envelope_artifacts(project)
    expected["envelope_library_updated_at"] = library.get("updated_at", "")
    expected["envelope_model_updated_at"] = model.get("updated_at", "")
    expected["research_cache_fingerprint"] = draft_service.fingerprint(load_json(paths["research_cache"]) if paths["research_cache"].exists() else empty_research_cache())
    expected["evidence_fusion_fingerprint"] = load_json(paths["evidence_fusion"]).get("fingerprint", "") if paths["evidence_fusion"].exists() else ""
    if "ventilation_rules_resolution_fingerprint" in fingerprints:
        requirements = load_json(paths["requirements"])
        expected["ventilation_rules_resolution_fingerprint"] = au_ventilation_rules_service.resolve_project(project, requirements).get("fingerprint", "")
    raw_gate = load_json(paths["infiltration_method_gate"]) if paths["infiltration_method_gate"].exists() else empty_infiltration_method_gate()
    expected["infiltration_method_gate_updated_at"] = raw_gate.get("updated_at", "")
    glazing_gate = load_json(paths["glazing_method_gate"]) if paths["glazing_method_gate"].exists() else empty_glazing_method_gate()
    expected["glazing_method_gate_updated_at"] = glazing_gate.get("updated_at", "")
    shading_gate = load_json(paths["shading_method_gate"]) if paths["shading_method_gate"].exists() else empty_shading_method_gate()
    expected["shading_method_gate_updated_at"] = shading_gate.get("updated_at", "")
    ground_contact_gate = ground_contact_gate_for_project(project)
    expected["ground_contact_method_gate_updated_at"] = ground_contact_gate.get("updated_at", "")
    dynamic_mass_gate = load_json(paths["dynamic_thermal_mass_method_gate"]) if paths["dynamic_thermal_mass_method_gate"].exists() else empty_dynamic_thermal_mass_method_gate()
    expected["dynamic_thermal_mass_method_gate_updated_at"] = dynamic_mass_gate.get("updated_at", "")
    radiation_gate = load_json(paths["solar_radiation_method_gate"]) if paths["solar_radiation_method_gate"].exists() else empty_solar_radiation_method_gate()
    expected["solar_radiation_method_gate_updated_at"] = radiation_gate.get("updated_at", "")
    radiation_source = load_json(paths["solar_radiation_source"]) if paths["solar_radiation_source"].exists() else empty_solar_radiation_source()
    expected["solar_radiation_source_fingerprint"] = radiation_source.get("fingerprint", "")
    expected["opening_register_fingerprint"] = productization.fingerprint(opening_register_for_project(project))
    if paths["site_orientation"].exists():
        expected["site_orientation_fingerprint"] = validate_site_orientation(load_json(paths["site_orientation"]))["fingerprint"]
    coupling_gate = load_json(paths["room_to_room_coupling_method_gate"]) if paths["room_to_room_coupling_method_gate"].exists() else empty_room_coupling_method_gate()
    expected["room_to_room_coupling_method_gate_updated_at"] = coupling_gate.get("updated_at", "")
    expected["room_to_room_coupling_method_gate_fingerprint"] = room_coupling_gate_fingerprint(coupling_gate)
    moisture_gate = load_json(paths["internal_moisture_method_gate"]) if paths["internal_moisture_method_gate"].exists() else empty_moisture_method_gate()
    expected["internal_moisture_method_gate_updated_at"] = moisture_gate.get("updated_at", "")
    if paths["safety_factor_resolution"].exists() or "safety_factor_resolution_fingerprint" in fingerprints:
        expected["safety_factor_resolution_fingerprint"] = safety_factor_resolution.validate(load_json(paths["safety_factor_resolution"]) if paths["safety_factor_resolution"].exists() else safety_factor_resolution.empty_safety_factor_resolution()).get("fingerprint", "")
    if "calculator_input_set_fingerprint" in fingerprints:
        snapshot, _pointer = _load_input_snapshot(paths, fingerprints["calculator_input_set_fingerprint"])
        if not snapshot:
            return None
        expected["calculator_input_set_fingerprint"] = fingerprints["calculator_input_set_fingerprint"]
        expected["project_context_fingerprint"] = _input_context(paths).get("fingerprint", "")
        expected["calculator_input_overrides_fingerprint"] = _input_overrides(paths).get("fingerprint", "")
    if fingerprints != expected:
        return None
    evidence_fingerprints = report.get("evidence_fingerprints")
    if not isinstance(evidence_fingerprints, dict):
        return None
    review_dir = Path(project["review_dir"])
    for name in ("coverage", "thermal_model", "thermal_evidence", "building_evidence"):
        path = review_dir / (name + ".json")
        if evidence_fingerprints.get(name) != draft_service.fingerprint(load_json(path) if path.exists() else {}):
            return None
    return candidate


def parse_pasted_json(raw_json):
    text = raw_json if isinstance(raw_json, str) else json.dumps(raw_json)
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Vision response is not valid JSON: {error.msg}") from error


def existing_path(value, fallback):
    path = Path(value) if value else Path(fallback)
    return path if path.exists() else None


def api_saved_analysis(request):
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("id", [""])[0])
    if needs_analysis_rebuild(project):
        if not Path(project.get("pdf", "")).is_file():
            raise ValueError("This saved project cannot be rebuilt because its original PDF is missing. Upload it again.")
        project = analyse_project(project)
    return analysis_response(project)


def process_upload(request):
    filename, content = read_pdf_upload(request)
    if not filename:
        raise ValueError("No PDF was uploaded.")

    if Path(filename).suffix.lower() != ".pdf":
        raise ValueError("Upload must be a PDF.")

    UPLOADS.mkdir(parents=True, exist_ok=True)
    pdf_path = UPLOADS / safe_folder_name(Path(filename).name)
    with pdf_path.open("wb") as file:
        file.write(content)

    review_dir = WEB_REVIEW / safe_folder_name(pdf_path.stem)
    result = create_review_packet(pdf_path, review_dir, include_structure=True)

    packet = load_json(result["packet"])
    ai_output = Path(result["review_dir"]) / "ai_input.json"
    spatial_path = create_spatial_ocr(result["packet"], Path(result["review_dir"]) / "spatial_ocr.json")
    spatial_ocr = dict(load_json(spatial_path), source=str(spatial_path))
    ai_input = build_ai_packet(packet, spatial_ocr=spatial_ocr)
    ai_output.write_text(json.dumps(ai_input, indent=2), encoding="utf-8")
    coverage_output = Path(result["review_dir"]) / "drawing_coverage.json"
    write_drawing_coverage(coverage_output, build_drawing_coverage(ai_input))
    building_output = Path(result["review_dir"]) / "building_evidence.json"
    building_output.write_text(json.dumps(build_building_evidence(ai_input, load_json(coverage_output)), indent=2), encoding="utf-8")

    result["ai_input"] = str(ai_output)
    result["spatial_ocr"] = str(spatial_path)
    result["drawing_coverage"] = str(coverage_output)
    result["building_evidence"] = str(building_output)
    result["uploaded_pdf"] = str(pdf_path)
    return result


def analysis_response(project):
    packet = load_json(project["packet"])
    sheets = sheets_from_packet(packet, Path(project["review_dir"]))
    review_dir = Path(project["review_dir"])
    site_conditions_path = existing_path(project.get("site_design_conditions"), review_dir / "site_design_conditions.json")
    site_conditions = load_json(site_conditions_path) if site_conditions_path else empty_site_design_conditions()
    paths = hourly_paths(project)
    # Populate the guided workflow with discovered evidence immediately after
    # analysis. Resolver completion can refine these counts later, but an
    # analysed project should never present every domain as 0/0.
    building = load_json(review_dir / "building_evidence.json") if (review_dir / "building_evidence.json").exists() else {}
    calculation_evidence = load_json(review_dir / "calculation_input_evidence.json") if (review_dir / "calculation_input_evidence.json").exists() else {}
    opening_register = calculation_evidence.get("opening_register", {}) if isinstance(calculation_evidence, dict) else {}
    thermal_surfaces = building.get("surfaces", []) if isinstance(building, dict) else []
    openings = building.get("openings", []) if isinstance(building, dict) else []
    openings = openings or opening_register.get("openings", [])
    ahu_artifact = load_json(paths["ahu_resolution"]) if paths["ahu_resolution"].exists() else {}
    plant_artifact = load_json(paths["plant_resolution"]) if paths["plant_resolution"].exists() else {}
    room_use_artifact = load_json(paths["room_use_resolution"]) if paths["room_use_resolution"].exists() else {}
    thermal_artifact = load_json(paths["thermal_surface_resolution"]) if paths["thermal_surface_resolution"].exists() else {}
    airflow_artifact = load_json(paths["airflow_resolution"]) if paths["airflow_resolution"].exists() else {}
    room_inference = room_inference_service.get(sys.modules[__name__], project)
    def discovered_coverage(total, rows=None):
        rows = rows if isinstance(rows, list) else []
        resolved = sum(1 for row in rows if row.get("status") in {"resolved", "reviewed", "provisional"})
        included = sum(1 for row in rows if row.get("status") not in {"blocked", "excluded"})
        status = "needs_review" if not total else ("needs_review" if any(row.get("status") in {"blocked", "needs_review", "excluded"} for row in rows) else "provisional")
        return {"total": total, "resolved": min(total, resolved), "included": min(total, included), "status": status}
    room_rows = room_use_artifact.get("records", []) or building.get("spaces", [])
    if not room_rows:
        room_rows = [{"status": "provisional", "room_id": value} for value in room_inference.get("affected_room_ids", [])]
    surface_rows = thermal_artifact.get("surfaces", thermal_artifact.get("records", [])) or thermal_surfaces
    opening_rows = openings
    air_rows = airflow_artifact.get("records", [])
    def sheet_room_count(sheet):
        try:
            return max(0, int(sheet.get("room_count", 0) or 0))
        except (TypeError, ValueError):
            return 0
    room_total = len(room_rows) or sum(sheet_room_count(sheet) for sheet in sheets)
    workflow_coverage = {
        "rooms": discovered_coverage(room_total, room_rows),
        "surfaces": discovered_coverage(len(surface_rows), surface_rows),
        "openings": discovered_coverage(len(opening_rows), opening_rows),
        "air_systems": discovered_coverage(len(ahu_artifact.get("systems", [])), ahu_artifact.get("systems", [])),
        "plant_systems": discovered_coverage(len(plant_artifact.get("systems", [])), plant_artifact.get("systems", [])),
    }
    hourly_current = current_hourly_load_report_path(project)
    required_artifacts = workflow_required_artifacts(project, paths)
    vision_response_path = existing_path(project.get("vision_response"), review_dir / "vision_response.json")
    vision_response = load_json(vision_response_path) if vision_response_path else {}
    return {
        "id": project["id"],
        "name": project["name"],
        "pages_analysed": project["pages"],
        "relevant_count": len([sheet for sheet in sheets if sheet["kept_for_review"]]),
        "selected_count": len([sheet for sheet in sheets if sheet["relevant"]]),
        "workflow_coverage": workflow_coverage,
        "room_inference": room_inference,
        "required_artifacts": required_artifacts,
        "sheets": sheets,
        "selected_pages": selected_pages(project),
        "warnings": analysis_warnings(packet),
        "review_url": optional_link(project.get("html")),
        "packet_url": optional_link(project.get("packet")),
        "ai_input_url": optional_link(project.get("ai_input")),
        "drawing_coverage_url": optional_link(project.get("drawing_coverage")),
        "calculation_input_evidence_url": optional_link(project.get("calculation_input_evidence")),
        "evidence_fusion_url": optional_link(project.get("evidence_fusion") or project.get("architect_evidence_fusion")),
        "calculator_draft_url": optional_link(project.get("calculator_draft")),
        "thermal_evidence_url": optional_link(project.get("thermal_evidence")),
        "thermal_model_url": optional_link(project.get("thermal_model")),
        "chatgpt_packet": link_pipeline_files(project.get("chatgpt_packet", {})),
        "reasoning_packet": link_pipeline_files(project.get("reasoning_packet", {})),
        "has_reasoning_packet": bool(project.get("reasoning_packet")),
        "vision_evidence_source": vision_response.get("evidence_source", ""),
        "design_requirements": load_json(project["design_requirements"]) if project.get("design_requirements") and Path(project["design_requirements"]).exists() else empty_design_requirements(),
        "site_design_conditions_url": safe_link(site_conditions_path) if site_conditions_path else "",
        "site_design_conditions_status": site_design_conditions_summary(site_conditions)["status"],
        "schedule_library_url": safe_link(paths["schedules"]) if paths["schedules"].exists() else "",
        "schedule_library_status": schedule_library_summary(load_json(paths["schedules"]) if paths["schedules"].exists() else empty_schedule_library())["status"],
        "design_day_scenarios_url": safe_link(paths["scenarios"]) if paths["scenarios"].exists() else "",
        "design_day_scenarios_status": design_day_summary(load_json(paths["scenarios"]) if paths["scenarios"].exists() else empty_design_day_scenarios())["status"],
        "hourly_load_model_url": safe_link(paths["model"]) if paths["model"].exists() else "",
        "hourly_load_model_status": hourly_model_summary(load_json(paths["model"]) if paths["model"].exists() else empty_hourly_load_model(), load_json(paths["requirements"]) if paths["requirements"].exists() else None)["status"],
        "hourly_load_report_url": safe_link(hourly_current) if hourly_current else "",
        "hourly_load_report_status": "current" if hourly_current else ("stale" if paths["report"].exists() else "not_calculated"),
    }


def workflow_required_artifacts(project, paths=None):
    """Return UI-safe calculation prerequisites without exposing filesystem paths."""
    paths = paths or hourly_paths(project)
    requirements = existing_path(project.get("design_requirements"), paths["requirements"])
    candidates = [
        ("design_requirements", "Project inputs", requirements, "designRequirementsForm", "Complete the project inputs before calculating."),
        ("schedule_library", "Schedule library", paths["schedules"], "calculatorInputSection", "Create or review the schedule library."),
        ("design_day_scenarios", "Design-day weather", paths["scenarios"], "siteDesignWeatherSection", "Resolve a current design-day weather scenario."),
        ("hourly_load_model", "Hourly load model", paths["model"], "roomsSection", "Build the hourly room and zone model."),
    ]
    result = [{
        "key": key,
        "label": label,
        "exists": bool(path and Path(path).exists()),
        "hydrated": False,
        "provisional": False,
        "source": "existing" if path and Path(path).exists() else "",
        "input_fingerprint": "",
        "can_hydrate": False,
        "target_id": target,
        "action_label": f"Open {label}",
        "remediation": remediation,
    } for key, label, path, target, remediation in candidates]
    # The consolidated resolver records create-only hydration metadata in its
    # own artifact. Keep this helper backward-compatible for analysis responses
    # while exposing that richer state whenever it is available.
    register_path = Path(project.get("review_dir", "")) / "model_input_resolution.json"
    input_set_path = Path(project.get("review_dir", "")) / "ai_preliminary_input_set.json"
    try:
        register = load_json(register_path) if register_path.exists() else {}
        current_input = load_json(input_set_path) if input_set_path.exists() else {}
        current_fingerprint = current_input.get("input_fingerprint", "") if isinstance(current_input, dict) else ""
        by_key = {item.get("key"): item for item in register.get("required_artifacts", []) if isinstance(item, dict)}
        for item in result:
            item.update({key: value for key, value in by_key.get(item["key"], {}).items() if key in {"exists", "hydrated", "provisional", "source", "input_fingerprint", "can_hydrate", "status", "message", "remediation"}})
            if item.get("exists") and item.get("input_fingerprint") and current_fingerprint and item["input_fingerprint"] != current_fingerprint:
                item["status"] = "stale"
                item["remediation"] = "The preliminary input set changed. Resolve model inputs again before calculating."
    except (OSError, TypeError, json.JSONDecodeError):
        pass
    return result


def needs_analysis_rebuild(project):
    required_paths = ("packet", "review_dir", "ai_input", "spatial_ocr")
    return (
        not project.get("analysed")
        or project.get("analysis_version") != ANALYSIS_VERSION
        or any(not saved_path_exists(project.get(key)) for key in required_paths)
    )


def saved_path_exists(value):
    return bool(value) and Path(value).exists()


def sheets_from_packet(packet, review_dir):
    sheets = []
    kept_pages = packet.get("kept_pages", packet["primary_pages"] + packet["reference_pages"])
    kept_numbers = {page["page"] for page in kept_pages}

    for page in kept_pages:
        sheets.append(sheet_summary(page, review_dir))

    for page in packet.get("discarded_pages", []):
        if page["page"] not in kept_numbers:
            sheets.append(discarded_sheet(page))

    return sorted(sheets, key=lambda sheet: sheet["page"])


def sheet_summary(page, review_dir):
    extracted = page.get("extracted", {})
    visual = page.get("visual_features") or {}
    thermal_role = page.get("thermal_role", "not_calculation_evidence")
    selected_by_default = thermal_role != "not_calculation_evidence" or page.get("packet_role") in {
        "symbol_key_context",
        "equipment_schedule_context",
    }
    return {
        "page": page["page"],
        "type": page.get("type", ""),
        "title": page.get("title", f"Page {page['page']}"),
        "reason": page_reason(page),
        "confidence": page.get("confidence", 0.0),
        "relevant": page.get("review_bucket") == "primary",
        "selected_by_default": selected_by_default,
        "packet_role": page.get("packet_role", ""),
        "plan_role": page.get("plan_role", ""),
        "sheet_classification": page.get("sheet_classification", page.get("type", "other")),
        "thermal_role": thermal_role,
        "classification_evidence": page.get("classification_evidence", ""),
        "kept_for_review": True,
        "review_bucket": page.get("review_bucket", ""),
        "scale": extracted.get("scale"),
        "dimension_count": len(extracted.get("written_dimensions", [])),
        "room_count": len(extracted.get("rooms", [])),
        "level_name": extracted.get("level_name", ""),
        "level_status": "detected" if extracted.get("level_name") else "needs_confirmation",
        "visual": visual,
        "thumbnail": thumbnail_url(page, review_dir),
    }


def discarded_sheet(page):
    return {
        "page": page["page"],
        "type": page.get("type", "discarded"),
        "title": page.get("title", "Discarded page"),
        "reason": "Discarded as obvious non-HVAC context.",
        "confidence": 0.0,
        "relevant": False,
        "kept_for_review": False,
        "thumbnail": "",
    }


def page_reason(page):
    if page.get("packet_role") == "symbol_key_context":
        return "Supporting context: HVAC/RCP legend or symbol key."
    if page.get("packet_role") == "equipment_schedule_context":
        return "Supporting context: equipment, grille, diffuser, or fixture schedule."
    if page.get("review_bucket") == "unclassified":
        return "Kept for review because it was not confidently irrelevant."
    title_hits = page.get("matched_title_words", [])
    if title_hits:
        return "Matched drawing title: " + ", ".join(title_hits)
    support_hits = page.get("matched_support_words", [])
    if support_hits:
        return "Matched HVAC/context terms: " + ", ".join(support_hits[:4])
    return "Kept as possible HVAC design context."


def thumbnail_url(page, review_dir):
    path = page.get("thumbnail_path")
    return safe_link(review_dir / path) if path else ""


def analysis_warnings(packet):
    warnings = []
    if not packet.get("primary_pages"):
        warnings.append("No essential HVAC design pages were confidently identified.")
    if packet.get("discarded_pages"):
        warnings.append("Pages marked non-calculation evidence are still retained in the drawing-set register for review.")
    return warnings


def link_pipeline_files(status):
    linked = {}
    for key, value in status.items():
        if key in {"folder", "prompt", "context", "ai_input", "manifest", "zip"} or key.endswith("_url"):
            linked[key] = safe_link(value)
        elif key in {"screenshots", "vision_evidence"}:
            linked[key] = [safe_link(path) for path in value if path]
        else:
            linked[key] = value
    return linked


def upload_response(project):
    return {
        "id": project["id"],
        "name": project["name"],
        "pages": project["pages"],
        "size_bytes": project["size_bytes"],
    }


def api_ac_design_input(request):
    """Read-only: the saved cooling load as the AC system design starts from it (docs/ac-design-input.md)."""
    query = parse_qs(urlparse(request.path).query)
    project = project_by_id(query.get("project_id", [""])[0])
    security.require_project_role(project, request._identity(), "viewer")
    ensure_review_dir(project)
    from backend import ac_design_input_service
    return ac_design_input_service.api(sys.modules[__name__], project)


def api_room_join(request):
    """Join rooms the drawing reader split into pieces into one room, or split a joined room again."""
    from backend import room_join_service
    data = read_json_body(request)
    project = project_by_id(data.get("project_id") or "")
    ensure_review_dir(project)
    security.require_project_role(project, request._identity(), "editor")
    reviewer = " ".join(str(data.get("reviewer") or "").split())[:80] or "Check the house"
    return room_join_service.api(sys.modules[__name__], project, data, reviewer)


def normalise_site_address(address):
    address = str(address or "").casefold().strip()
    address = re.sub(r"\b(?:lot(?:\s+\w+)?|dp\s*\d+)\b.*$", "", address).strip()
    address = re.sub(r"\b(?:nsw|vic|qld|sa|wa|tas|act|nt)\s*\d{4}\b\W*$", "", address).strip()
    return " ".join(re.findall(r"\w+", address))


def _saved_cooling_load(project):
    if not project.get("review_dir"):
        return None, "none"
    from backend import ai_preliminary_service
    paths = ai_preliminary_service._paths(project)

    def total(report, *, final):
        peak = (report.get("included_scope_peak") or {}) if isinstance(report, dict) else {}
        value = peak.get("final_design_total_kw") if final else peak.get("design_total_kw")
        if value is None:
            value = peak.get("design_total_kw") if final else peak.get("final_design_total_kw")
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def stamp(path):
        try:
            stat = Path(path).stat()
            return [stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0)]
        except OSError:
            return None

    # The saved reports are several MB each: a fresh server would parse every job's report to draw the Jobs list.
    # The two totals are kept beside them, keyed to each report's saved version, so that happens once per save.
    cache_path = Path(paths["root"]) / "job_list_load.json"
    stamps = {"final": stamp(paths["report"]), "base": stamp(paths["base_report"])}
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    if cached.get("version") == 1 and cached.get("stamps") == stamps:
        final_kw, base_kw = cached.get("final_kw"), cached.get("base_kw")
    else:
        final_kw = ai_preliminary_service._file_derived(paths["report"], {}, "jobs_final_kw", lambda report: total(report, final=True))
        base_kw = None if final_kw is not None else ai_preliminary_service._file_derived(
            paths["base_report"], {}, "jobs_base_kw", lambda report: total(report, final=False))
        try:
            ai_preliminary_service._write(cache_path, {"version": 1, "stamps": stamps, "final_kw": final_kw, "base_kw": base_kw})
        except OSError:
            pass
    if final_kw is not None:
        return final_kw, "final"
    return (base_kw, "building_only") if base_kw is not None else (None, "none")


def group_site_jobs(items):
    groups = []
    by_address = {}
    for item in items:
        address = normalise_site_address(item.get("address") or item.get("found_site"))
        key = (bool(item.get("archived")), address)
        if address and key in by_address:
            groups[by_address[key]]["earlier_runs"].append(item)
        else:
            groups.append({**item, "earlier_runs": []})
            if address:
                by_address[key] = len(groups) - 1
    return groups


def project_list(identity=None):
    from backend import job_summary_service

    projects = list(load_projects().values())
    # Isolated local walkthroughs can leave metadata in the project registry;
    # they belong only in the test workspace, not the user's project sidebar.
    projects = [
        project for project in projects
        if isinstance(project, dict)
        and not project.get("test_run")
        and str(project.get("id") or "").strip()
        and str(project.get("name") or "").strip()
    ]
    projects.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    if identity is not None and not identity.development:
        projects = [project for project in projects if security.role_for_project(project, identity)]
    result = []
    for project in projects:
        item = {
            "id": project["id"],
            "name": project["name"],
            "pages": project.get("pages", 0),
            "analysed": project.get("analysed", False),
            "relevant": project.get("relevant", 0),
            "created_at": project.get("created_at", ""),
            "updated_at": project.get("updated_at", ""),
            "revision": project.get("analysis_version", "") or project.get("revision", ""),
            "archived": project.get("archived") is True,
            "can_edit": identity is None or identity.development or security.role_for_project(project, identity) in {"owner", "editor"},
            "can_delete": identity is None or identity.development or security.role_for_project(project, identity) == "owner",
        }
        # Keep the jobs page responsive when the registry contains many large
        # drawing sets. Full freshness checks run after a job is opened.
        try:
            summary = job_service.project_list_summary(sys.modules[__name__], project)
            item.update({key: summary.get(key) for key in ("stage", "needs_you", "drawings_confirmed", "phase1_complete",
                                                           "phase2_complete", "results_ready", "result_stale")})
            item["display_name"] = summary.get("name") or project["name"]
            item["address"] = summary.get("address", "")
            item["found_site"] = summary.get("found_site", "")
        except (OSError, KeyError, ValueError, TypeError):
            item.update({"stage": "drawings", "needs_you": {"drawings": 0, "phase1": 0, "phase2": 0, "results": 0},
                         "drawings_confirmed": False, "phase1_complete": False, "phase2_complete": False, "results_ready": False,
                         "address": "", "found_site": "", "result_stale": False,
                         "display_name": str(project["name"]).removesuffix(".pdf")})
        # The check screen's hold: "awaiting_start" / "started"; left out for a job uploaded before it existed.
        if "start_status" in project:
            item["start_status"] = project["start_status"]
        item["cooling_load_kw"], item["cooling_load_kind"] = _saved_cooling_load(project)
        try:
            busy = calculation_service._JOB.status(project).get("status") in {"queued", "running", "stopping"}
        except Exception:
            busy = False
        state = ("none" if item["cooling_load_kind"] == "none" or item["cooling_load_kw"] is None
                 else "working" if busy
                 else "building_only" if item["cooling_load_kind"] == "building_only"
                 else "stale" if item.get("result_stale") else "current")
        dwelling, windows = job_summary_service._window_state(project["review_dir"]) if project.get("review_dir") else (False, None)
        # Uncounted rooms come from the job page's own count, saved for these reports; without one the list doesn't
        # call the load ready, since it can't tell.
        uncounted = job_summary_service.saved_uncounted(project) if project.get("review_dir") else None
        ready, reason = job_summary_service._readiness(state, windows, uncounted, dwelling)
        if ready and uncounted is None:
            ready, reason = False, "Open the job to check that every cooled room is counted."
        item["cooling_load_ready"], item["cooling_load_not_ready_reason"] = ready, reason
        result.append(item)
    return group_site_jobs(result)


def api_project_archive(request):
    data = read_json_body(request)
    project = project_by_id(data.get("project_id", ""))
    security.require_project_role(project, request._identity(), "editor")
    if type(data.get("archived")) is not bool:
        raise ValueError("Archived must be true or false.")
    update_project({"id": project["id"], "archived": data["archived"]})
    return {"project_id": project["id"], "archived": data["archived"]}


def api_delete_job(request):
    """Delete an archived, idle job for good (backend/job_deletion_service.py). Owner only."""
    from backend import job_deletion_service
    data = read_json_body(request)
    project = project_by_id(data.get("project_id", ""))
    security.require_project_role(project, request._identity(), "owner")
    result = job_deletion_service.delete_job(sys.modules[__name__], project["id"], data.get("confirm", ""))
    LOGGER.info("job deleted: %s", project["id"])
    return result


def api_project_members(request):
    project_id = unquote(re.fullmatch(r"/api/projects/([^/]+)/members", urlparse(request.path).path).group(1))
    project = project_by_id(project_id)
    return {
        "project_id": project_id,
        "owner_id": project.get("owner_id", ""),
        "memberships": project.get("memberships", []),
    }


def api_save_project_members(request):
    match = re.fullmatch(r"/api/projects/([^/]+)/members", urlparse(request.path).path)
    if not match:
        raise ValueError("Project member route is invalid.")
    project_id = unquote(match.group(1))
    project = project_by_id(project_id)
    data = read_json_body(request)
    action = data.get("action", "upsert")
    user_id = str(data.get("user_id", "")).strip()
    if not user_id:
        raise ValueError("A Cognito user subject is required.")
    if user_id == project.get("owner_id"):
        raise ValueError("The project owner cannot be changed through member editing.")
    members = [member for member in project.get("memberships", []) if isinstance(member, dict) and member.get("user_id") != user_id]
    if action == "upsert":
        role = str(data.get("role", ""))
        if role not in {"editor", "viewer"}:
            raise ValueError("Members may be assigned editor or viewer access.")
        members.append({"user_id": user_id, "role": role})
    elif action != "remove":
        raise ValueError("Member action must be upsert or remove.")
    project["memberships"] = sorted(members, key=lambda member: (member["role"], member["user_id"]))
    project["updated_at"] = timestamp()
    update_project(project)
    return api_project_members(request)


def project_by_id(project_id):
    project = load_projects().get(project_id)
    if not project:
        raise ValueError("Project was not found.")
    return project


def write_drawing_coverage(path, coverage):
    """Write the drawing coverage unless the saved file already says the same thing apart from when it was made.

    The drawing review's input fingerprint includes this file, so rewriting identical content with a new
    generated_at marked the review out of date and made it run (and spend) again (2026-10-23, Casa Nova)."""
    path = Path(path)
    if path.is_file():
        try:
            saved = load_json(path)
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict) and {k: v for k, v in saved.items() if k != "generated_at"} == \
                {k: v for k, v in coverage.items() if k != "generated_at"}:
            return saved
    path.write_text(json.dumps(coverage, indent=2), encoding="utf-8")
    return coverage


_PROJECTS_LOCK = threading.RLock()


def _projects_lock_path() -> Path:
    digest = hashlib.sha256(str(PROJECTS_FILE.resolve()).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"archie-projects-{digest}.lock"


def update_project(project, removed=(), *, undo_start=False):
    """Save a job's record by merging into the stored one: a field the caller's copy lacks is kept, not deleted.

    Background steps each hold their own copy of the record, taken when they started. Replacing the stored record
    with a copy let a step that started before a field was added wipe it on its next save (2026-10-23: Casa Nova lost
    its prepared drawing set, so Phase 1 never started). A field is removed only when the caller names it in
    `removed`.

    start_status only goes forward: a copy taken before Start (room inference started during the local read) never
    puts a started job back on hold. undo_start=True is the one way back, for a Start that failed part-way."""
    with _PROJECTS_LOCK:
        PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _projects_lock_path().open("a+") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                projects = load_projects()
                previous = projects.get(project["id"])
                merged = {**(previous or {}), **project}
                if (not undo_start and (previous or {}).get("start_status") == "started"
                        and merged.get("start_status") == "awaiting_start"):
                    merged["start_status"] = "started"
                for key in removed:
                    merged.pop(key, None)
                projects[project["id"]] = merged
                save_projects(projects)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
    if merged.get("review_dir") and (previous is None or productization.fingerprint(previous) != productization.fingerprint(merged)):
        productization.append_audit_event(
            merged["review_dir"],
            action="project_metadata_updated",
            target="project.json",
            previous_fingerprint=productization.fingerprint(previous) if previous else "",
            new_fingerprint=productization.fingerprint(merged),
            result="success",
        )


def load_projects():
    if not PROJECTS_FILE.exists():
        return {}
    with PROJECTS_FILE.open(encoding="utf-8") as file:
        return json.load(file)


def save_projects(projects):
    PROJECTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Replaced whole: every step reads this file without the lock, and a reader caught mid-write got an empty file and
    # stopped that job's step (set 15, 2026-11-06). A crash mid-write would have lost every job's record.
    temporary = PROJECTS_FILE.with_name(f"{PROJECTS_FILE.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        temporary.write_text(json.dumps(projects, indent=2), encoding="utf-8")
        os.replace(temporary, PROJECTS_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def unique_project_id(filename):
    base = safe_folder_name(Path(filename).stem).replace(" ", "-").lower()
    return f"{base}-{int(time.time())}"


def timestamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def pdf_page_count(pdf_path):
    return count_pdf_pages(pdf_path)


def read_request_body(request, maximum_bytes):
    cached = getattr(request, "_archie_raw_body", None)
    if cached is not None:
        if len(cached) > maximum_bytes:
            raise ValueError("Request body exceeds the permitted size.")
        return cached
    try:
        length = int(request.headers.get("Content-Length", "0"))
    except (TypeError, ValueError) as error:
        raise ValueError("Request Content-Length is invalid.") from error
    if length < 0 or length > maximum_bytes:
        raise ValueError("Request body exceeds the permitted size.")
    body = request.rfile.read(length)
    if len(body) != length:
        raise ValueError("Request body was incomplete.")
    request._archie_raw_body = body
    return body


def read_json_body(request):
    maximum = MAX_ARCHIVE_BYTES * 2 if getattr(request, "path", "") == "/api/project-import" else MAX_JSON_BYTES
    body = read_request_body(request, maximum)
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Request JSON is invalid.") from error


def read_form_fields(request):
    body = read_request_body(request, MAX_JSON_BYTES).decode("utf-8")
    fields = {}
    for pair in body.split("&"):
        if "=" not in pair:
            continue
        key, value = pair.split("=", 1)
        fields[unquote_form(key)] = unquote_form(value)
    return fields


def unquote_form(value):
    from urllib.parse import unquote_plus

    return unquote_plus(value)


def read_pdf_upload(request):
    content_type = request.headers.get("Content-Type", "")
    boundary_match = re.search(r"boundary=(?P<boundary>[^;]+)", content_type)
    if not boundary_match:
        raise ValueError("Upload form is missing a multipart boundary.")

    body = read_request_body(request, MAX_PDF_BYTES)
    boundary = ("--" + boundary_match.group("boundary").strip('"')).encode()

    for part in body.split(boundary):
        if b'name="pdf"' not in part or b"filename=" not in part:
            continue
        headers, content = part.split(b"\r\n\r\n", 1)
        filename = filename_from_headers(headers.decode("utf-8", errors="ignore"))
        return filename, content.removesuffix(b"\r\n")

    return "", b""


def filename_from_headers(headers):
    match = re.search(r'filename="([^"]+)"', headers)
    return Path(match.group(1)).name if match else ""


def result_page(result):
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Processing Complete</title>
</head>
<body>
  <h1>Processing Complete</h1>
  <p>Uploaded PDF: {escape(result["uploaded_pdf"])}</p>
  <ul>
    <li><a href="{safe_link(result["html"])}">Open review page</a></li>
    <li><a href="{safe_link(result["packet"])}">Open packet.json</a></li>
    <li><a href="{safe_link(result["ai_input"])}">Open ai_input.json</a></li>
  </ul>
  <h2>Summary</h2>
  <ul>
    <li>Thumbnails: {result["thumbnail_count"]}</li>
    <li>Primary pages: {result["primary_count"]}</li>
    <li>Reference pages: {result["reference_count"]}</li>
    <li>Kept pages: {result["kept_count"]}</li>
    <li>Discarded pages: {result["discarded_count"]}</li>
  </ul>
  <p><a href="/">Process another PDF</a></p>
</body>
</html>
"""


def error_page(error):
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Processing Error</title>
</head>
<body>
  <h1>Processing Error</h1>
  <p>{escape(error)}</p>
  <p><a href="/">Try again</a></p>
</body>
</html>
"""


def safe_link(path):
    """Return an authorised artifact route, never a host filesystem path."""
    try:
        resolved = Path(path).resolve()
        relative = resolved.relative_to(WEB_REVIEW.resolve())
        parts = relative.parts
        if len(parts) < 2 or not resolved.is_file():
            return ""
        project_id = parts[0]
        artifact = Path(*parts[1:]).as_posix()
        return "/api/artifact?" + urlencode({"project_id": project_id, "artifact": artifact})
    except ValueError:
        return ""


def optional_link(path):
    return safe_link(path) if path else ""


def relative(path):
    return Path(path).resolve().relative_to(ROOT).as_posix()


def escape(value):
    return html.escape(str(value), quote=True)


def main():
    parser = argparse.ArgumentParser(description="Run the Mech Page Finder web app.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    configuration = security.config()
    configuration.validate_startup(args.host)
    if configuration.production:
        raise RuntimeError("Production hosting is blocked until the private S3/PostgreSQL storage adapter is enabled. See infra/aws/README.md.")

    global SERVER_HOST
    SERVER_HOST = args.host
    _register_stack_dump()
    # Background work in server threads held the interpreter lock, making requests take seconds; =0 restores threads.
    os.environ.setdefault("ARCHIE_JOBS_OUT_OF_PROCESS", "1")
    server = ArchieHTTPServer((args.host, args.port), Handler)
    print(f"Open http://{args.host}:{args.port}")
    if os.environ.get("ARCHIE_RECOVER_HANDOFFS", "").lower() != "off" and os.environ.get("ARCHIE_ENV") != "test":
        # A few seconds' grace so the first page load after a restart isn't competing with the recovery check.
        recover = threading.Timer(5.0, calculation_service.reconcile_finished_reviews, args=(sys.modules[__name__],))
        recover.daemon, recover.name = True, "archie-recover-handoffs"
        recover.start()
    server.serve_forever()


STACK_DUMP_FILE = ROOT / "output" / "server_stacks.log"
_STACK_DUMP_HANDLE = None


def _write_stack_dump(handle) -> None:
    threads = {thread.ident: thread.name for thread in threading.enumerate()}
    for thread_id, frame in sys._current_frames().items():
        handle.write(f"Thread {threads.get(thread_id, 'unknown')} (id={thread_id}):\n")
        handle.writelines(traceback.format_stack(frame))
        handle.write("\n")


def _register_stack_dump():
    """`kill -USR1 <server pid>` appends every thread's Python stack to output/server_stacks.log, and the server
    carries on. Added 2026-10-24 to find where background steps sat idle for minutes between AI calls."""
    global _STACK_DUMP_HANDLE
    import signal
    if not hasattr(signal, "SIGUSR1"):
        return
    STACK_DUMP_FILE.parent.mkdir(parents=True, exist_ok=True)
    _STACK_DUMP_HANDLE = STACK_DUMP_FILE.open("a", encoding="utf-8")

    def handle_stack_dump(_signum, _frame):
        _write_stack_dump(_STACK_DUMP_HANDLE)
        _STACK_DUMP_HANDLE.flush()

    signal.signal(signal.SIGUSR1, handle_stack_dump)


def is_loopback_bind():
    try:
        return ipaddress.ip_address(SERVER_HOST).is_loopback or SERVER_HOST == "localhost"
    except ValueError:
        return SERVER_HOST == "localhost"


if __name__ == "__main__":
    main()
