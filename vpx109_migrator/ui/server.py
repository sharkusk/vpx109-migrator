"""HTTP server, PIN/CSRF authentication, static asset serving, and Web UI CLI entrypoint."""

from __future__ import annotations

import argparse
import html
import json
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import vpx109_migrator as core
from .helpers import (
    _describe_paths,
    _open_local_path,
    browse_native_path,
    detect_lan_ips,
    list_cabinet_fs,
)
from .state import MigratorAppState

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_ASSETS: dict[str, tuple[str, str]] = {
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def render_pin_login_html(error_msg: str = "") -> str:
    """Dark-mode 6-digit PIN gate shown to remote LAN browsers before unlocking the UI."""

    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    tpl = (_STATIC_DIR / "login.html").read_text(encoding="utf-8")
    return tpl.replace("__ERR_HTML__", err_html)


def render_spa_html(
    csrf_token: str, *, lan_mode: bool = False, lan_urls: list[str] | None = None
) -> str:
    """Return the dark-mode single-page web application HTML from static templates."""

    token_json = json.dumps(csrf_token)
    mode_badge = (
        '<span class="badge b-shared">LAN Remote Mode</span>'
        if lan_mode
        else '<span class="badge b-split">Local Web UI</span>'
    )
    lan_hint = ""
    if lan_mode and lan_urls:
        escaped_urls = ", ".join(f"<code>{html.escape(u)}</code>" for u in lan_urls)
        lan_hint = f" &middot; Remote URL: {escaped_urls}"
    tpl = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return (
        tpl.replace("__MODE_BADGE__", mode_badge)
        .replace("__VERSION__", html.escape(core.__version__))
        .replace("__LAN_HINT__", lan_hint)
        .replace("__CSRF_TOKEN_JSON__", token_json)
    )


def make_handler(state: MigratorAppState, shutdown_fn: Any) -> type[BaseHTTPRequestHandler]:
    class MigratorHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal output quiet unless debugging
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(
            self, body: str, status: int = HTTPStatus.OK, extra_headers: list[tuple[str, str]] | None = None
        ) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra_headers or []:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_redirect(self, location: str, extra_headers: list[tuple[str, str]] | None = None) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            for k, v in extra_headers or []:
                self.send_header(k, v)
            self.end_headers()

        def _send_bytes(
            self, raw: bytes, content_type: str, filename: str | None = None
        ) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(raw)

        def _is_loopback_client(self) -> bool:
            ip = (self.client_address[0] if self.client_address else "") or ""
            return ip in {"127.0.0.1", "::1"} or ip.startswith("::ffff:127.0.0.1")

        def _is_authorized(self) -> bool:
            if not state.lan_mode or not state.access_pin:
                return True
            if self._is_loopback_client() and not state.require_pin_always:
                return True
            cookie_hdr = self.headers.get("Cookie", "")
            if not cookie_hdr:
                return False
            jar = SimpleCookie()
            try:
                jar.load(cookie_hdr)
            except Exception:
                return False
            morsel = jar.get("vpx109_auth")
            if morsel is None:
                return False
            return secrets.compare_digest(morsel.value, state.session_cookie_value)

        def _auth_cookie_header(self) -> tuple[str, str]:
            return ("Set-Cookie", f"vpx109_auth={state.session_cookie_value}; HttpOnly; SameSite=Strict; Path=/")

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > 5_000_000:
                raise ValueError("Request body too large.")
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Invalid JSON payload: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object.")
            return data

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-CSRF-Token", "")
            return bool(token) and secrets.compare_digest(token, state.csrf_token)

        def _send_file_range(self, file_path: Path, content_type: str) -> None:
            try:
                total_size = file_path.stat().st_size
            except OSError:
                self._send_json({"error": "Preview media not found."}, HTTPStatus.NOT_FOUND)
                return
            rng_hdr = (self.headers.get("Range") or "").strip()
            start = 0
            end = max(0, total_size - 1)
            status = HTTPStatus.OK
            if rng_hdr.startswith("bytes=") and total_size > 0:
                spec = rng_hdr[6:].split(",", 1)[0].strip()
                if "-" in spec:
                    s_raw, e_raw = spec.split("-", 1)
                    try:
                        if s_raw == "" and e_raw:
                            suffix = int(e_raw)
                            start = max(0, total_size - suffix)
                            end = total_size - 1
                        else:
                            start = int(s_raw) if s_raw else 0
                            end = int(e_raw) if e_raw else total_size - 1
                        if start < 0 or start >= total_size or end < start:
                            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                            self.send_header("Content-Range", f"bytes */{total_size}")
                            self.end_headers()
                            return
                        end = min(end, total_size - 1)
                        status = HTTPStatus.PARTIAL_CONTENT
                    except ValueError:
                        start, end, status = 0, total_size - 1, HTTPStatus.OK
            length = (end - start + 1) if total_size > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(length))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
            self.end_headers()
            if length <= 0:
                return
            try:
                with file_path.open("rb") as fh:
                    fh.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in {"/", "/index.html"}:
                if not self._is_authorized():
                    qs = parse_qs(parsed.query)
                    pin_q = (qs.get("pin", [""])[0] or "").strip()
                    if pin_q and secrets.compare_digest(pin_q, state.access_pin):
                        self._send_redirect("/", [self._auth_cookie_header()])
                        return
                    self._send_html(render_pin_login_html())
                    return
                self._send_html(
                    render_spa_html(
                        state.csrf_token,
                        lan_mode=state.lan_mode,
                        lan_urls=state.lan_urls if self._is_loopback_client() else None,
                    )
                )
                return

            if not self._is_authorized():
                self._send_json({"error": "PIN authentication required."}, HTTPStatus.UNAUTHORIZED)
                return
            if path in _STATIC_ASSETS:
                fname, ctype = _STATIC_ASSETS[path]
                self._send_bytes((_STATIC_DIR / fname).read_bytes(), ctype)
                return

            if path == "/api/state":
                self._send_json(state.get_state_payload(include_tables=True))
                return
            if path == "/api/job":
                with state.lock:
                    job_copy = dict(state.job)
                if job_copy["status"] == "running":
                    self._send_json({"job": job_copy})
                else:
                    full = state.get_state_payload(include_tables=True)
                    self._send_json(
                        {
                            "job": full["job"],
                            "scan_summary": full["scan_summary"],
                            "tables": full["tables"],
                            "checklist": full["checklist"],
                        }
                    )
                return
            if path == "/api/retired":
                self._send_json(state.list_retired())
                return
            if path == "/api/manage109/deleted":
                try:
                    self._send_json(state.manage109_list_deleted())
                except (
                    FileNotFoundError,
                    FileExistsError,
                    ValueError,
                    RuntimeError,
                    OSError,
                ) as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if path == "/api/manage109/preview-default":
                qs = parse_qs(urlparse(self.path).query)
                kind = (qs.get("kind") or [""])[0].strip()
                path_ov = (qs.get("path") or [""])[0].strip()
                prev = state.get_default_bg_preview(kind, path_override=path_ov)
                if prev is None:
                    self._send_json({"error": "No default background preview available."}, HTTPStatus.NOT_FOUND)
                    return
                if "bytes" in prev:
                    self._send_bytes(prev["bytes"], prev["mime"])
                else:
                    self._send_file_range(prev["file"], prev["mime"])
                return
            if path == "/api/manage109/dmd-preview":
                qs = parse_qs(urlparse(self.path).query)
                stem = (qs.get("stem") or [""])[0].strip()
                target = (qs.get("target") or [""])[0].strip()
                force_frame = (qs.get("frame") or ["0"])[0].strip() in {"1", "true", "yes"}
                if not stem or not target:
                    self._send_json({"error": "stem and target are required."}, HTTPStatus.BAD_REQUEST)
                    return
                prev = state.get_manage109_dmd_preview(stem, target, force_frame=force_frame)
                if prev is None:
                    self._send_json({"error": "No preview media available."}, HTTPStatus.NOT_FOUND)
                    return
                if "bytes" in prev:
                    self._send_bytes(prev["bytes"], prev["mime"])
                else:
                    self._send_file_range(prev["file"], prev["mime"])
                return
            if path == "/api/report/html":
                with state.lock:
                    hp = state.last_report_paths.get("html_path", "")
                if not hp or not Path(hp).is_file():
                    self._send_json({"error": "No HTML report exported yet."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(Path(hp).read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/api/report/csv":
                with state.lock:
                    cp = state.last_report_paths.get("csv_path", "")
                if not cp or not Path(cp).is_file():
                    self._send_json({"error": "No CSV report exported yet."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(
                    Path(cp).read_bytes(), "text/csv; charset=utf-8", filename=Path(cp).name
                )
                return
            if path == "/api/vps/status":
                try:
                    qs = parse_qs(parsed.query)
                    dest_ov = (qs.get("dest_tables") or [""])[0].strip() or None
                    self._send_json(state.get_vps_status(dest_tables=dest_ov))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if path == "/api/vps/search":
                qs = parse_qs(parsed.query)
                q_val = (qs.get("q") or qs.get("query") or [""])[0]
                rom_val = (qs.get("rom") or [""])[0]
                fmt_val = (qs.get("format") or qs.get("table_format") or ["VPX"])[0]
                sort_val = qs.get("sort", ["relevance"])[0]
                lim_raw = (qs.get("limit") or ["50"])[0].strip()
                try:
                    lim_val = max(1, min(500, int(lim_raw))) if lim_raw else 50
                except ValueError:
                    self._send_json({"error": "limit must be an integer."}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(
                    state.vps_search(
                        query=q_val,
                        rom=rom_val,
                        table_format=fmt_val,
                        limit=lim_val,
                        sort_by=sort_val,
                    )
                )
                return
            if path == "/api/vps/game":
                qs = parse_qs(parsed.query)
                vps_id = (qs.get("vps_id") or qs.get("id") or [""])[0].strip()
                stem = (qs.get("stem") or [""])[0].strip()
                if not vps_id:
                    self._send_json({"error": "vps_id is required."}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    self._send_json(state.vps_game_details(vps_id, stem=stem))
                except ValueError as exc:
                    status = (
                        HTTPStatus.NOT_FOUND
                        if "not found" in str(exc).casefold()
                        else HTTPStatus.BAD_REQUEST
                    )
                    self._send_json({"error": str(exc)}, status)
                return
            if path == "/api/install/session/status":
                self._send_json(state.install_session_status())
                return
            if path == "/api/updates/status":
                self._send_json(state.get_update_status())
                return
            if path == "/api/dof/status":
                qs = parse_qs(parsed.query)
                dof_dir_ov = (qs.get("dof_config_dir") or [""])[0].strip() or None
                self._send_json(state.dof_status(dof_config_dir=dof_dir_ov))
                return
            if path == "/api/vpxmedia/status":
                self._send_json(state.vpxmedia_status())
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/auth":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 4096)) if length > 0 else b""
                ctype = (self.headers.get("Content-Type") or "").casefold()
                pin_val = ""
                is_json = "application/json" in ctype
                if is_json:
                    try:
                        pin_val = str(json.loads(raw.decode("utf-8")).get("pin") or "").strip()
                    except Exception:
                        pin_val = ""
                else:
                    form = parse_qs(raw.decode("utf-8", errors="ignore"))
                    pin_val = (form.get("pin", [""])[0] or "").strip()
                if state.access_pin and secrets.compare_digest(pin_val, state.access_pin):
                    if is_json:
                        raw_ok = json.dumps({"ok": True}).encode("utf-8")
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw_ok)))
                        k, v = self._auth_cookie_header()
                        self.send_header(k, v)
                        self.end_headers()
                        self.wfile.write(raw_ok)
                    else:
                        self._send_redirect("/", [self._auth_cookie_header()])
                    return
                time.sleep(0.35)
                if is_json:
                    self._send_json({"error": "Incorrect PIN."}, HTTPStatus.UNAUTHORIZED)
                else:
                    self._send_html(render_pin_login_html("Incorrect PIN. Check the cabinet console and try again."), HTTPStatus.UNAUTHORIZED)
                return

            if not self._is_authorized():
                self._send_json({"error": "PIN authentication required."}, HTTPStatus.UNAUTHORIZED)
                return
            if not self._check_csrf():
                self._send_json({"error": "Invalid or missing CSRF token."}, HTTPStatus.FORBIDDEN)
                return
            try:
                body = self._read_json_body()
                if path == "/api/fs-list":
                    res = list_cabinet_fs(
                        raw_path=str(body.get("path") or ""),
                        kind=str(body.get("kind") or "dir"),
                    )
                    self._send_json(res)
                    return
                if path == "/api/discover":
                    sr = (body.get("scan_root") or "").strip()
                    db = (body.get("source_popper_db") or "").strip()
                    cur_dest = body.get("current_dest")
                    if isinstance(cur_dest, str):
                        with state.lock:
                            state.paths["dest_tables"] = cur_dest.strip()
                    res = state.discover(
                        scan_root=Path(sr) if sr else None,
                        explicit_popper_db=Path(db) if db else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/check-paths":
                    paths = body.get("paths") or {}
                    with state.lock:
                        meta = _describe_paths(paths, state.provenance)
                    self._send_json({"path_meta": meta})
                    return
                if path == "/api/browse":
                    picked = browse_native_path(
                        kind=str(body.get("kind") or "dir"),
                        initial=str(body.get("initial") or ""),
                        title=str(body.get("title") or "Select folder"),
                    )
                    self._send_json({"path": picked or ""})
                    return
                if path in ("/api/load-config", "/api/config/load"):
                    cfg_raw = (body.get("config_path") or "").strip()
                    if not cfg_raw:
                        raise ValueError("Config path is empty.")
                    cfg = Path(cfg_raw)
                    if not cfg.is_file():
                        raise ValueError(f"Config file not found: {cfg}")
                    self._send_json(state.load_config(cfg))
                    return
                if path in ("/api/save-config", "/api/config/save"):
                    cfg_raw = (body.get("config_path") or core.DEFAULT_CONFIG_NAME).strip()
                    res = state.save_config(
                        Path(cfg_raw),
                        body.get("paths") or {},
                        body.get("options") or {},
                    )
                    self._send_json(res)
                    return
                if path == "/api/settings/update":
                    res = state.update_settings(
                        body.get("paths") or {},
                        body.get("options") or {},
                        pac_key=body.get("pac_key") if "pac_key" in body else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/scan":
                    res = state.start_scan(
                        body.get("paths") or {},
                        body.get("options") or {},
                        media_only=bool(body.get("media_only", False)),
                        pac_key=body.get("pac_key") if "pac_key" in body else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/set-mode":
                    res = state.set_transfer_mode(str(body.get("mode") or "copy"))
                    self._send_json(res)
                    return
                if path == "/api/reset-scan":
                    res = state.clear_scan()
                    self._send_json(res)
                    return
                if path == "/api/cancel":
                    state.cancel_job()
                    self._send_json({"ok": True})
                    return
                if path == "/api/check-vpx109-ini":
                    res = state.check_vpx109_ini(
                        str(body.get("ini_path") or ""),
                        cabinet_profile=body.get("cabinet_profile"),
                    )
                    self._send_json(res)
                    return
                if path == "/api/fix-vpx109-ini":
                    fix_ids = body.get("fix_ids") or []
                    if not isinstance(fix_ids, list):
                        raise ValueError("fix_ids must be a list.")
                    res = state.apply_vpx109_ini_fixes(
                        [str(x) for x in fix_ids],
                        ini_path_str=str(body.get("ini_path") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/table-status":
                    res = state.set_table_status(
                        str(body.get("stem") or ""),
                        str(body.get("status") or ""),
                        note=str(body.get("note") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/refresh-transition":
                    self._send_json(state.refresh_transition())
                    return
                if path == "/api/popper-add-109":
                    stems_arg = body.get("stems")
                    res = state.popper_add_109(
                        dry_run=bool(body.get("dry_run", True)),
                        emu_name=str(body.get("emu_name") or core.DEFAULT_POPPER_109_EMU_NAME),
                        copy_playlists=bool(body.get("copy_playlists", True)),
                        clear_keep_displays=bool(body.get("clear_keep_displays", True)),
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                    )
                    self._send_json(res)
                    return
                if path == "/api/popper/launch-script":
                    res = state.popper_launch_script_action(
                        dry_run=bool(body.get("dry_run", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/popper/repair-gamenames":
                    raw_gids = body.get("game_ids")
                    gids = [int(g) for g in raw_gids] if isinstance(raw_gids, list) else None
                    res = state.popper_repair_gamenames_action(
                        dry_run=bool(body.get("dry_run", True)),
                        game_ids=gids,
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-plan":
                    stems_arg = body.get("stems")
                    res = state.plan_retire(
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                        retire_popper_db=bool(body.get("retire_popper_db", True)),
                        retire_pupvideos=bool(body.get("retire_pupvideos", True)),
                        merge_stats=bool(body.get("merge_stats", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-execute":
                    stems_arg = body.get("stems")
                    res = state.execute_retire(
                        stems=[str(s) for s in stems_arg] if isinstance(stems_arg, list) else None,
                        retire_popper_db=bool(body.get("retire_popper_db", True)),
                        retire_pupvideos=bool(body.get("retire_pupvideos", True)),
                        merge_stats=bool(body.get("merge_stats", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/retire-restore":
                    res = state.restore_retired(
                        str(body.get("batch") or ""),
                        str(body.get("stem") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/export":
                    stems = body.get("stems")
                    res = state.export_reports(stems=stems if isinstance(stems, list) else None)
                    self._send_json(res)
                    return
                if path == "/api/execute":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    res = state.start_execute([str(s) for s in stems])
                    self._send_json(res)
                    return
                if path == "/api/manage109/scan":
                    cached_only = bool(body.get("cached_only"))
                    force_full = bool(body.get("force_full"))
                    if bool(body.get("async")) and not cached_only:
                        res = state.start_manage109_scan(
                            dest_tables=body.get("dest_tables"),
                            popper_media=body.get("popper_media"),
                            popper_db=body.get("popper_db"),
                            dmd_origin=body.get("dmd_origin"),
                            cabinet_profile=body.get("cabinet_profile"),
                            force_full=force_full,
                        )
                    else:
                        res = state.manage109_scan(
                            dest_tables=body.get("dest_tables"),
                            popper_media=body.get("popper_media"),
                            popper_db=body.get("popper_db"),
                            dmd_origin=body.get("dmd_origin"),
                            cabinet_profile=body.get("cabinet_profile"),
                            force_full=force_full,
                            cached_only=cached_only,
                        )
                    self._send_json(res)
                    return
                if path == "/api/manage109/display":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    overrides = body.get("overrides")
                    if overrides is not None and not isinstance(overrides, dict):
                        raise ValueError("overrides must be an object mapping table stem to mode.")
                    fb_overrides = body.get("fallback_overrides")
                    if fb_overrides is not None and not isinstance(fb_overrides, dict):
                        raise ValueError("fallback_overrides must be an object mapping table stem to fallback mode.")
                    dmd_overrides = body.get("dmd_overrides")
                    if dmd_overrides is not None and not isinstance(dmd_overrides, dict):
                        raise ValueError("dmd_overrides must be an object mapping table stem to 'show' or 'hide'.")
                    pup_off_arg = body.get("pup_off_fallback")
                    res = state.manage109_display(
                        fulldmd_mode=str(body.get("fulldmd_mode") or "pup-video"),
                        stems=[str(s) for s in stems],
                        overrides={str(k): str(v) for k, v in overrides.items()} if overrides else None,
                        pup_off_fallback=bool(pup_off_arg) if pup_off_arg is not None else None,
                        fallback_overrides={str(k): str(v) for k, v in fb_overrides.items()} if fb_overrides else None,
                        dmd_overrides={str(k): str(v) for k, v in dmd_overrides.items()} if dmd_overrides else None,
                        dry_run=bool(body.get("dry_run", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/global-defaults":
                    dmd_rect_arg = body.get("dmd_rect")
                    res = state.manage109_save_global_defaults(
                        default_dmd_bg=body.get("default_dmd_bg") if "default_dmd_bg" in body else None,
                        default_nodmd_bg=body.get("default_nodmd_bg") if "default_nodmd_bg" in body else None,
                        dmd_rect=[int(v) for v in dmd_rect_arg] if isinstance(dmd_rect_arg, list) else None,
                        nixie_layout_folder=body.get("nixie_layout_folder") if "nixie_layout_folder" in body else None,
                        pup_off_fallback=bool(body["pup_off_fallback"]) if "pup_off_fallback" in body else None,
                        keep_existing_dmd_image=bool(body.get("keep_existing_dmd_image", False)),
                        keep_existing_nodmd_image=bool(body.get("keep_existing_nodmd_image", False)),
                        update_vpx109_ini=bool(body.get("update_vpx109_ini", True)),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/b2s-overlays":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    res = state.manage109_b2s_overlays(
                        action=str(body.get("action") or "reapply"),
                        stems=[str(s) for s in stems],
                        dry_run=bool(body.get("dry_run", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/sync-b2spro-inis":
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    res = state.manage109_sync_b2spro_inis(
                        stems=[str(s) for s in stems_arg] if stems_arg is not None else None,
                        dry_run=bool(body.get("dry_run", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/sync-media":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    res = state.manage109_sync_media(
                        stems=[str(s) for s in stems],
                        update_media=bool(body.get("update_media", False)),
                        skip_menu_media=bool(body.get("skip_menu_media", False)),
                        dry_run=bool(body.get("dry_run", True)),
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                        hardlink_media=(
                            bool(body["hardlink_media"])
                            if ("hardlink_media" in body and body["hardlink_media"] is not None)
                            else None
                        ),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/convert-pac":
                    stems = body.get("stems") or []
                    if not isinstance(stems, list):
                        raise ValueError("stems must be a list.")
                    res = state.manage109_convert_pac(
                        pac_key=str(body.get("pac_key") or ""),
                        stems=[str(s) for s in stems],
                        remove_pac=bool(body.get("remove_pac", False)),
                        save_vni_key=bool(body.get("save_vni_key", False)),
                        dry_run=bool(body.get("dry_run", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/dmd-position":
                    stem = str(body.get("stem") or "").strip()
                    target = str(body.get("target") or "").strip()
                    if not stem or not target:
                        raise ValueError("stem and target are required.")
                    res = state.manage109_update_dmd_position(
                        stem=stem,
                        target=target,
                        x=int(body.get("x", 0)),
                        y=int(body.get("y", 0)),
                        w=int(body.get("w", 0)),
                        h=int(body.get("h", 0)),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/dmd-presets":
                    res = state.manage109_custom_dmd_preset(
                        action=str(body.get("action") or ""),
                        label=str(body.get("label") or ""),
                        scope=str(body.get("scope") or "scoreview"),
                        canvas=body.get("canvas") if isinstance(body.get("canvas"), list) else None,
                        rect=body.get("rect") if isinstance(body.get("rect"), list) else None,
                        preset_id=str(body.get("id") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/vps/refresh":
                    res = state.vps_refresh(
                        force=bool(body.get("force", False)),
                        dest_tables=body.get("dest_tables"),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/table-metadata":
                    res = state.manage109_table_metadata(str(body.get("stem") or ""))
                    self._send_json(res)
                    return
                if path == "/api/manage109/vps-suggest":
                    res = state.manage109_vps_suggest(str(body.get("stem") or ""))
                    self._send_json(res)
                    return
                if path == "/api/manage109/vps-link":
                    upd_raw = body.get("updated_at")
                    rel_raw = body.get("release_date")
                    inst_raw = body.get("installed_at")
                    year_raw = body.get("year")
                    players_raw = body.get("players")
                    authors_raw = body.get("authors")
                    if isinstance(authors_raw, list):
                        authors_val = [str(a).strip() for a in authors_raw if str(a).strip()]
                    elif isinstance(authors_raw, str):
                        authors_val = [a.strip() for a in authors_raw.split(",") if a.strip()]
                    else:
                        authors_val = []
                    features_raw = body.get("features")
                    if isinstance(features_raw, list):
                        features_val = [str(f).strip() for f in features_raw if str(f).strip()]
                    elif isinstance(features_raw, str):
                        features_val = [f.strip() for f in features_raw.split(",") if f.strip()]
                    else:
                        features_val = []
                    theme_raw = body.get("theme")
                    if isinstance(theme_raw, list):
                        theme_val = ", ".join(str(t).strip() for t in theme_raw if str(t).strip())
                    else:
                        theme_val = str(theme_raw or "")
                    designer_raw = body.get("designer")
                    if isinstance(designer_raw, list):
                        designer_val = ", ".join(str(d).strip() for d in designer_raw if str(d).strip())
                    else:
                        designer_val = str(designer_raw or "")
                    sync_fields_val = (
                        core.normalize_vps_sync_fields(body["sync_fields"])
                        if ("sync_fields" in body and body["sync_fields"] is not None)
                        else None
                    )
                    res = state.manage109_vps_link(
                        str(body.get("stem") or ""),
                        vps_id=str(body.get("vps_id") or ""),
                        vps_file_id=str(body.get("vps_file_id") or ""),
                        version=str(body.get("version") or ""),
                        updated_at=(
                            int(upd_raw)
                            if (upd_raw is not None and upd_raw != "" and not isinstance(upd_raw, bool))
                            else None
                        ),
                        release_date=(
                            int(rel_raw)
                            if (rel_raw is not None and rel_raw != "" and not isinstance(rel_raw, bool))
                            else None
                        ),
                        installed_at=(
                            int(inst_raw)
                            if (inst_raw is not None and inst_raw != "" and not isinstance(inst_raw, bool))
                            else None
                        ),
                        manual_version=bool(body.get("manual_version", False)),
                        authors=authors_val,
                        title=str(body.get("title") or ""),
                        manufacturer=str(body.get("manufacturer") or ""),
                        year=(
                            int(year_raw)
                            if (year_raw is not None and year_raw != "" and not isinstance(year_raw, bool))
                            else None
                        ),
                        ipdb_id=str(body.get("ipdb_id") or ""),
                        update_popper=bool(body.get("update_popper", False)),
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                        sync_fields=sync_fields_val,
                        fill_blank_only=bool(body.get("fill_blank_only", False)),
                        game_type=str(body.get("game_type") or ""),
                        theme=theme_val,
                        designer=designer_val,
                        players=(
                            int(players_raw)
                            if (players_raw is not None and players_raw != "" and not isinstance(players_raw, bool))
                            else None
                        ),
                        features=features_val,
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/rom-alias":
                    res = state.manage109_set_rom_alias(
                        str(body.get("stem") or ""),
                        target_rom=str(body.get("target_rom") or ""),
                        script_rom=str(body.get("script_rom") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/play":
                    res = state.play_109_table(
                        str(body.get("stem") or "").strip(),
                        pup_off=bool(body.get("pup_off", False)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/install/session/start":
                    paths_arg = body.get("paths")
                    if paths_arg is not None and not isinstance(paths_arg, list):
                        raise ValueError("paths must be a list.")
                    vps_meta_s = body.get("vps_meta") if isinstance(body.get("vps_meta"), dict) else {}
                    res = state.install_session_start(
                        vps_id=str(body.get("vps_id") or vps_meta_s.get("vps_id") or ""),
                        vps_file_id=str(body.get("vps_file_id") or vps_meta_s.get("vps_file_id") or ""),
                        existing_folder=str(body.get("existing_folder") or ""),
                        mode=str(body.get("mode") or "new"),
                        folder_name=str(body.get("folder_name") or ""),
                        downloads_dir=body.get("downloads_dir"),
                        central_rom_dir=body.get("central_rom_dir"),
                        dest_tables=body.get("dest_tables"),
                        popper_db=body.get("popper_db"),
                        popper_media=body.get("popper_media"),
                        watch_downloads=bool(body.get("watch_downloads", False)),
                        preserve_existing_rom=bool(body.get("preserve_existing_rom", True)),
                        rom_alias_target=str(body.get("rom_alias_target") or ""),
                        library_sort_tables=(
                            bool(body["library_sort_tables"])
                            if ("library_sort_tables" in body and body["library_sort_tables"] is not None)
                            else None
                        ),
                        imported_files_action=(
                            str(body["imported_files_action"])
                            if ("imported_files_action" in body and body["imported_files_action"] is not None)
                            else None
                        ),
                        import_archive_dir=(
                            str(body["import_archive_dir"])
                            if ("import_archive_dir" in body and body["import_archive_dir"] is not None)
                            else None
                        ),
                        paths=[str(p) for p in (paths_arg or [])],
                    )
                    self._send_json(res)
                    return
                if path == "/api/install/session/add-files":
                    paths_arg = body.get("paths")
                    if paths_arg is None and isinstance(body.get("path"), str):
                        paths_arg = [body["path"]]
                    if not isinstance(paths_arg, list):
                        raise ValueError("paths must be a list.")
                    res = state.install_session_add_files([str(p) for p in paths_arg])
                    self._send_json(res)
                    return
                if path == "/api/install/session/remove-item":
                    item_id = str(body.get("id") or body.get("item_id") or "").strip()
                    res = state.install_session_remove_item(item_id)
                    self._send_json(res)
                    return
                if path in {"/api/install/session/update-item", "/api/install/session/update"}:
                    item_id = str(body.get("id") or body.get("item_id") or "").strip()
                    if item_id and bool(body.get("remove", False)):
                        res = state.install_session_remove_item(item_id)
                    elif item_id:
                        res = state.install_session_update_item(
                            item_id,
                            kind=body.get("kind") if "kind" in body else None,
                            slot=body.get("slot") if "slot" in body else None,
                            enabled=bool(body["enabled"]) if "enabled" in body else None,
                            keep_original_name=(
                                bool(body["keep_original_name"])
                                if "keep_original_name" in body
                                else None
                            ),
                        )
                    else:
                        res = state.install_session_update(
                            enable_all=bool(body["enable_all"]) if "enable_all" in body else None,
                            base_vpx_override=(
                                str(body.get("base_vpx_override") or "")
                                if "base_vpx_override" in body
                                else None
                            ),
                            preserve_existing_rom=(
                                bool(body["preserve_existing_rom"])
                                if "preserve_existing_rom" in body
                                else None
                            ),
                            rom_alias_target=(
                                str(body.get("rom_alias_target") or "")
                                if "rom_alias_target" in body
                                else None
                            ),
                            library_sort_tables=(
                                bool(body["library_sort_tables"])
                                if ("library_sort_tables" in body and body["library_sort_tables"] is not None)
                                else None
                            ),
                            mode=(str(body.get("mode") or "new") if "mode" in body else None),
                            existing_folder=(
                                str(body.get("existing_folder") or "")
                                if "existing_folder" in body
                                else None
                            ),
                            folder_name=(
                                str(body.get("folder_name") or "")
                                if "folder_name" in body
                                else None
                            ),
                            imported_files_action=(
                                str(body["imported_files_action"])
                                if ("imported_files_action" in body and body["imported_files_action"] is not None)
                                else None
                            ),
                            import_archive_dir=(
                                str(body["import_archive_dir"])
                                if ("import_archive_dir" in body and body["import_archive_dir"] is not None)
                                else None
                            ),
                        )
                    self._send_json(res)
                    return
                if path == "/api/install/session/watch":
                    res = state.install_session_set_watch(
                        bool(body.get("watching", True)),
                        downloads_dir=body.get("downloads_dir"),
                    )
                    self._send_json(res)
                    return
                if path == "/api/install/session/preview":
                    pl_raw = body.get("popper_playlists") or []
                    if not isinstance(pl_raw, list):
                        raise ValueError("popper_playlists must be a list.")
                    vps_meta_raw = body.get("vps_meta")
                    if vps_meta_raw is not None and not isinstance(vps_meta_raw, dict):
                        raise ValueError("vps_meta must be an object.")
                    res = state.install_session_preview(
                        folder_name=str(body.get("folder_name") or ""),
                        keep_original_vpx_name=bool(body.get("keep_original_vpx_name", True)),
                        existing_folder=body.get("existing_folder") if "existing_folder" in body else None,
                        mode=(str(body["mode"]) if ("mode" in body and body["mode"] is not None) else None),
                        base_vpx_override=body.get("base_vpx_override") if "base_vpx_override" in body else None,
                        vps_id=body.get("vps_id") if "vps_id" in body else None,
                        vps_file_id=body.get("vps_file_id") if "vps_file_id" in body else None,
                        vps_meta=vps_meta_raw,
                        update_popper=bool(body.get("update_popper", True)),
                        popper_playlists=[int(pid) for pid in pl_raw],
                        sync_media_to_popper=bool(body.get("sync_media_to_popper", True)),
                        pac_key=str(body.get("pac_key") or ""),
                        preserve_existing_rom=bool(body.get("preserve_existing_rom", True)),
                        rom_alias_target=body.get("rom_alias_target") if "rom_alias_target" in body else None,
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                        library_sort_tables=(
                            bool(body["library_sort_tables"])
                            if ("library_sort_tables" in body and body["library_sort_tables"] is not None)
                            else None
                        ),
                        sync_fields=(
                            core.normalize_vps_sync_fields(body["sync_fields"])
                            if ("sync_fields" in body and body["sync_fields"] is not None)
                            else None
                        ),
                        fill_blank_only=(
                            bool(body["fill_blank_only"])
                            if ("fill_blank_only" in body and body["fill_blank_only"] is not None)
                            else None
                        ),
                        hardlink_media=(
                            bool(body["hardlink_media"])
                            if ("hardlink_media" in body and body["hardlink_media"] is not None)
                            else None
                        ),
                        imported_files_action=(
                            str(body["imported_files_action"])
                            if ("imported_files_action" in body and body["imported_files_action"] is not None)
                            else None
                        ),
                        import_archive_dir=(
                            str(body["import_archive_dir"])
                            if ("import_archive_dir" in body and body["import_archive_dir"] is not None)
                            else None
                        ),
                    )
                    self._send_json(res)
                    return
                if path == "/api/install/session/execute":
                    pl_raw = body.get("popper_playlists") or []
                    if not isinstance(pl_raw, list):
                        raise ValueError("popper_playlists must be a list.")
                    vps_meta_raw = body.get("vps_meta")
                    if vps_meta_raw is not None and not isinstance(vps_meta_raw, dict):
                        raise ValueError("vps_meta must be an object.")
                    res = state.install_session_execute(
                        folder_name=str(body.get("folder_name") or ""),
                        keep_original_vpx_name=bool(body.get("keep_original_vpx_name", True)),
                        existing_folder=body.get("existing_folder") if "existing_folder" in body else None,
                        mode=(str(body["mode"]) if ("mode" in body and body["mode"] is not None) else None),
                        base_vpx_override=body.get("base_vpx_override") if "base_vpx_override" in body else None,
                        vps_id=body.get("vps_id") if "vps_id" in body else None,
                        vps_file_id=body.get("vps_file_id") if "vps_file_id" in body else None,
                        vps_meta=vps_meta_raw,
                        update_popper=bool(body.get("update_popper", True)),
                        popper_playlists=[int(pid) for pid in pl_raw],
                        sync_media_to_popper=bool(body.get("sync_media_to_popper", True)),
                        pac_key=str(body.get("pac_key") or ""),
                        run_scoreview_setup=bool(body.get("run_scoreview_setup", True)),
                        replan=bool(body.get("replan", False)),
                        preserve_existing_rom=bool(body.get("preserve_existing_rom", True)),
                        rom_alias_target=body.get("rom_alias_target") if "rom_alias_target" in body else None,
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                        library_sort_tables=(
                            bool(body["library_sort_tables"])
                            if ("library_sort_tables" in body and body["library_sort_tables"] is not None)
                            else None
                        ),
                        sync_fields=(
                            core.normalize_vps_sync_fields(body["sync_fields"])
                            if ("sync_fields" in body and body["sync_fields"] is not None)
                            else None
                        ),
                        fill_blank_only=(
                            bool(body["fill_blank_only"])
                            if ("fill_blank_only" in body and body["fill_blank_only"] is not None)
                            else None
                        ),
                        hardlink_media=(
                            bool(body["hardlink_media"])
                            if ("hardlink_media" in body and body["hardlink_media"] is not None)
                            else None
                        ),
                        imported_files_action=(
                            str(body["imported_files_action"])
                            if ("imported_files_action" in body and body["imported_files_action"] is not None)
                            else None
                        ),
                        import_archive_dir=(
                            str(body["import_archive_dir"])
                            if ("import_archive_dir" in body and body["import_archive_dir"] is not None)
                            else None
                        ),
                    )
                    self._send_json(res)
                    return
                if path in {"/api/install/session/stop", "/api/install/session/clear"}:
                    self._send_json(state.install_session_stop())
                    return
                if path == "/api/manage109/rename/preview":
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    renames_arg = body.get("renames")
                    if renames_arg is not None and not isinstance(renames_arg, list):
                        raise ValueError("renames must be a list.")
                    lib_sort_arg = body.get("library_sort")
                    res = state.manage109_rename_preview(
                        mode=str(body.get("mode") or "bulk"),
                        style=str(body.get("style") or "library"),
                        library_sort=(
                            bool(lib_sort_arg)
                            if ("library_sort" in body and lib_sort_arg is not None)
                            else None
                        ),
                        vps_only=bool(body.get("vps_only", False)),
                        stems=[str(s) for s in stems_arg] if stems_arg is not None else None,
                        old_folder=str(body.get("old_folder") or ""),
                        new_folder=str(body.get("new_folder") or ""),
                        renames=renames_arg,
                        rename_table_media=bool(body.get("rename_table_media", True)),
                        rename_popper_media=bool(body.get("rename_popper_media", True)),
                        update_info=bool(body.get("update_info", True)),
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/rename/execute":
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    sel_arg = body.get("selected_folders")
                    if sel_arg is not None and not isinstance(sel_arg, list):
                        raise ValueError("selected_folders must be a list.")
                    renames_arg = body.get("renames")
                    if renames_arg is not None and not isinstance(renames_arg, list):
                        raise ValueError("renames must be a list.")
                    lib_sort_arg = body.get("library_sort")
                    res = state.manage109_rename_execute(
                        mode=str(body.get("mode") or "bulk"),
                        style=str(body.get("style") or "library"),
                        library_sort=(
                            bool(lib_sort_arg)
                            if ("library_sort" in body and lib_sort_arg is not None)
                            else None
                        ),
                        vps_only=bool(body.get("vps_only", False)),
                        stems=[str(s) for s in stems_arg] if stems_arg is not None else None,
                        old_folder=str(body.get("old_folder") or ""),
                        new_folder=str(body.get("new_folder") or ""),
                        renames=renames_arg,
                        selected_folders=[str(s) for s in sel_arg] if sel_arg is not None else None,
                        rename_table_media=bool(body.get("rename_table_media", True)),
                        rename_popper_media=bool(body.get("rename_popper_media", True)),
                        update_info=bool(body.get("update_info", True)),
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                    )
                    self._send_json(res)
                    return
                if path == "/api/manage109/delete/preview":
                    stems_arg = body.get("stems")
                    if not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    try:
                        res = state.manage109_delete_preview(
                            [str(s) for s in stems_arg],
                            mode=str(body.get("mode") or "trash"),
                            remove_popper_db=bool(body.get("remove_popper_db", True)),
                            remove_popper_media=bool(body.get("remove_popper_media", True)),
                        )
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/delete/execute":
                    stems_arg = body.get("stems")
                    if not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    try:
                        res = state.manage109_delete_execute(
                            [str(s) for s in stems_arg],
                            mode=str(body.get("mode") or "trash"),
                            remove_popper_db=bool(body.get("remove_popper_db", True)),
                            remove_popper_media=bool(body.get("remove_popper_media", True)),
                            confirm_permanent=bool(body.get("confirm_permanent", False)),
                        )
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/deleted/restore":
                    try:
                        res = state.manage109_restore_deleted(
                            str(body.get("batch_id") or ""),
                            str(body.get("stem") or ""),
                            restore_popper_db=bool(body.get("restore_popper_db", True)),
                            restore_popmedia=bool(body.get("restore_popmedia", True)),
                        )
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/deleted/purge":
                    try:
                        res = state.manage109_purge_deleted(
                            str(body.get("batch_id") or ""),
                        )
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/info/get":
                    try:
                        res = state.manage109_get_info(str(body.get("stem") or ""))
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/info/save":
                    fields_arg = body.get("fields")
                    if not isinstance(fields_arg, dict):
                        raise ValueError("fields must be a dictionary.")
                    try:
                        res = state.manage109_save_info(
                            str(body.get("stem") or ""),
                            fields_arg,
                            update_popper=bool(body.get("update_popper", True)),
                        )
                    except (
                        FileNotFoundError,
                        FileExistsError,
                        ValueError,
                        RuntimeError,
                        OSError,
                    ) as exc:
                        raise ValueError(str(exc)) from exc
                    self._send_json(res)
                    return
                if path == "/api/manage109/media-sync/preview":
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    preview_kwargs: dict[str, Any] = {
                        "stems": [str(s) for s in stems_arg] if stems_arg is not None else None,
                        "direction": str(body.get("direction") or "both"),
                        "conflict_policy": str(body.get("conflict_policy") or "newest"),
                        "archive_superseded": bool(body.get("archive_superseded", True)),
                        "include_metadata": bool(body.get("include_metadata", False)),
                        "popper_media": body.get("popper_media"),
                        "popper_db": body.get("popper_db"),
                        "dest_tables": body.get("dest_tables"),
                        "title_sort_style": (str(body.get("title_sort_style") or "").strip() or None),
                        "hardlink_media": (
                            bool(body["hardlink_media"])
                            if ("hardlink_media" in body and body["hardlink_media"] is not None)
                            else None
                        ),
                        "dedup_identical_hardlinks": bool(body.get("dedup_identical_hardlinks", False)),
                        "verify_same_size_crc": bool(body.get("verify_same_size_crc", False)),
                    }
                    if bool(body.get("async", False)):
                        res = state.start_media_sync_preview(**preview_kwargs)
                    else:
                        res = state.media_sync_preview(**preview_kwargs)
                    self._send_json(res)
                    return
                if path == "/api/manage109/media-sync/execute":
                    sel_arg = body.get("selected_ids")
                    if sel_arg is not None and not isinstance(sel_arg, list):
                        raise ValueError("selected_ids must be a list.")
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    res = state.media_sync_execute(
                        selected_ids=[str(sid) for sid in sel_arg] if sel_arg is not None else None,
                        stems=[str(s) for s in stems_arg] if stems_arg is not None else None,
                        direction=(
                            str(body["direction"])
                            if "direction" in body and body["direction"] is not None
                            else None
                        ),
                        conflict_policy=(
                            str(body["conflict_policy"])
                            if "conflict_policy" in body and body["conflict_policy"] is not None
                            else None
                        ),
                        archive_superseded=(
                            bool(body["archive_superseded"])
                            if "archive_superseded" in body and body["archive_superseded"] is not None
                            else None
                        ),
                        include_metadata=(
                            bool(body["include_metadata"])
                            if "include_metadata" in body and body["include_metadata"] is not None
                            else None
                        ),
                        popper_media=body.get("popper_media") if "popper_media" in body else None,
                        popper_db=body.get("popper_db") if "popper_db" in body else None,
                        dest_tables=body.get("dest_tables") if "dest_tables" in body else None,
                        title_sort_style=(str(body.get("title_sort_style") or "").strip() or None),
                        hardlink_media=(
                            bool(body["hardlink_media"])
                            if ("hardlink_media" in body and body["hardlink_media"] is not None)
                            else None
                        ),
                        dedup_identical_hardlinks=(
                            bool(body["dedup_identical_hardlinks"])
                            if (
                                "dedup_identical_hardlinks" in body
                                and body["dedup_identical_hardlinks"] is not None
                            )
                            else None
                        ),
                        verify_same_size_crc=(
                            bool(body["verify_same_size_crc"])
                            if (
                                "verify_same_size_crc" in body
                                and body["verify_same_size_crc"] is not None
                            )
                            else None
                        ),
                    )
                    self._send_json(res)
                    return
                if path == "/api/open-file":
                    target_raw = (body.get("path") or "").strip()
                    if not target_raw:
                        raise ValueError("No path specified.")
                    resolved = str(Path(target_raw).resolve())
                    with state.lock:
                        allowed = resolved in state.allowed_open_paths
                    if not allowed:
                        raise ValueError("Refusing to open a path not generated by this session.")
                    ok = _open_local_path(Path(resolved))
                    self._send_json({"opened": ok})
                    return
                if path == "/api/shutdown":
                    self._send_json({"ok": True})
                    threading.Thread(target=shutdown_fn, daemon=True).start()
                    return
                if path == "/api/updates/check":
                    res = state.check_for_updates(
                        include_prereleases=(
                            bool(body["include_prereleases"])
                            if "include_prereleases" in body and body["include_prereleases"] is not None
                            else None
                        ),
                        stable_only=(
                            bool(body["stable_only"])
                            if "stable_only" in body and body["stable_only"] is not None
                            else None
                        ),
                        force=bool(body.get("force", False)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/updates/apply":
                    try:
                        res = state.apply_update(
                            include_prereleases=(
                                bool(body["include_prereleases"])
                                if "include_prereleases" in body and body["include_prereleases"] is not None
                                else None
                            ),
                            stable_only=(
                                bool(body["stable_only"])
                                if "stable_only" in body and body["stable_only"] is not None
                                else None
                            ),
                            restart=bool(body.get("restart", True)),
                            shutdown_fn=shutdown_fn,
                        )
                    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/dof/key":
                    try:
                        res = state.dof_set_api_key(
                            api_key=str(body.get("api_key") or ""),
                            clear=bool(body.get("clear", False)),
                            save_to_config=(
                                bool(body["save_to_config"])
                                if "save_to_config" in body and body["save_to_config"] is not None
                                else None
                            ),
                            verify=bool(body.get("verify", True)),
                        )
                    except (ValueError, RuntimeError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/dof/check":
                    res = state.dof_check_updates(
                        api_key=(str(body["api_key"]) if body.get("api_key") else None),
                        auto=bool(body.get("auto", False)),
                        dof_config_dir=(
                            str(body["dof_config_dir"]) if body.get("dof_config_dir") else None
                        ),
                    )
                    self._send_json(res)
                    return
                if path == "/api/dof/sync":
                    try:
                        res = state.dof_sync_config(
                            api_key=(str(body["api_key"]) if body.get("api_key") else None),
                            dof_config_dir=(
                                str(body["dof_config_dir"]) if body.get("dof_config_dir") else None
                            ),
                            save_api_key=(
                                bool(body["save_api_key"])
                                if "save_api_key" in body and body["save_api_key"] is not None
                                else None
                            ),
                            sync_secondary=(
                                bool(body["sync_secondary"])
                                if "sync_secondary" in body and body["sync_secondary"] is not None
                                else None
                            ),
                        )
                    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/vpxmedia/api-key":
                    try:
                        res = state.vpxmedia_set_api_key(
                            api_key=(
                                str(body["api_key"])
                                if "api_key" in body and body["api_key"] is not None
                                else None
                            ),
                            save_to_config=(
                                bool(body["save_to_config"])
                                if "save_to_config" in body and body["save_to_config"] is not None
                                else None
                            ),
                            clear=bool(body.get("clear", False)),
                        )
                    except (ValueError, RuntimeError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/vpxmedia/table-search":
                    mtypes_arg = body.get("media_types")
                    if mtypes_arg is not None and not isinstance(mtypes_arg, list):
                        raise ValueError("media_types must be a list.")
                    try:
                        res = state.vpxmedia_table_search(
                            folder_name=str(body.get("folder_name") or ""),
                            vps_id=str(body.get("vps_id") or ""),
                            query=str(body.get("query") or ""),
                            media_types=[str(t) for t in mtypes_arg] if mtypes_arg is not None else (),
                        )
                    except (ValueError, RuntimeError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/vpxmedia/install-item":
                    raw_size = body.get("size")
                    try:
                        size_val = int(raw_size) if raw_size is not None and raw_size != "" else 0
                    except (TypeError, ValueError):
                        raise ValueError("size must be an integer.")
                    try:
                        res = state.vpxmedia_install_item(
                            folder_name=str(body.get("folder_name") or ""),
                            media_type=str(body.get("media_type") or ""),
                            url=str(body.get("url") or ""),
                            size=size_val,
                            sha1=str(body.get("sha1") or ""),
                            source_name=str(body.get("source_name") or ""),
                            mirror_to_popper=(
                                bool(body["mirror_to_popper"])
                                if "mirror_to_popper" in body and body["mirror_to_popper"] is not None
                                else None
                            ),
                            convert_for_popper=(
                                bool(body["convert_for_popper"])
                                if "convert_for_popper" in body and body["convert_for_popper"] is not None
                                else None
                            ),
                        )
                    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/vpxmedia/bulk-plan":
                    stems_arg = body.get("stems")
                    if stems_arg is not None and not isinstance(stems_arg, list):
                        raise ValueError("stems must be a list.")
                    mtypes_arg = body.get("media_types")
                    if mtypes_arg is not None and not isinstance(mtypes_arg, list):
                        raise ValueError("media_types must be a list.")
                    try:
                        res = state.vpxmedia_bulk_plan(
                            stems=[str(s) for s in stems_arg] if stems_arg is not None else None,
                            media_types=[str(t) for t in mtypes_arg] if mtypes_arg is not None else None,
                            animated_policy=str(body.get("animated_policy") or "any"),
                            refresh_library=bool(body.get("refresh_library", True)),
                            update_previously_synced=bool(body.get("update_previously_synced", False)),
                            mirror_to_popper=(
                                bool(body["mirror_to_popper"])
                                if "mirror_to_popper" in body and body["mirror_to_popper"] is not None
                                else None
                            ),
                            convert_for_popper=(
                                bool(body["convert_for_popper"])
                                if "convert_for_popper" in body and body["convert_for_popper"] is not None
                                else None
                            ),
                        )
                    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                if path == "/api/vpxmedia/bulk-execute":
                    items_arg = body.get("items")
                    if not isinstance(items_arg, list):
                        raise ValueError("items must be a list.")
                    try:
                        res = state.vpxmedia_bulk_execute(
                            items=items_arg,
                            mirror_to_popper=(
                                bool(body["mirror_to_popper"])
                                if "mirror_to_popper" in body and body["mirror_to_popper"] is not None
                                else None
                            ),
                            convert_for_popper=(
                                bool(body["convert_for_popper"])
                                if "convert_for_popper" in body and body["convert_for_popper"] is not None
                                else None
                            ),
                        )
                    except (ValueError, RuntimeError, FileNotFoundError, OSError) as exc:
                        self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(res)
                    return
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                traceback.print_exc()
                self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return MigratorHandler


def serve_web_ui(
    *,
    config_path: Path | None = None,
    scan_root: Path | None = None,
    no_config: bool = False,
    port: int = 0,
    host: str | None = None,
    lan: bool = False,
    pin: str | None = None,
    open_browser: bool = True,
) -> int:
    """Start the local (or LAN remote) Web UI HTTP server and block until stopped."""

    bind_host = host or ("0.0.0.0" if lan else "127.0.0.1")
    lan_mode = bool(lan or bind_host not in {"127.0.0.1", "localhost", "::1"})
    state = MigratorAppState(
        config_path=config_path,
        scan_root=scan_root,
        no_config=no_config,
        lan_mode=lan_mode,
        access_pin=pin,
    )
    server_holder: list[ThreadingHTTPServer] = []

    def stop_server() -> None:
        state.stop()
        if server_holder:
            server_holder[0].shutdown()

    handler_cls = make_handler(state, stop_server)
    bind_port = port
    if lan_mode and bind_port == 0:
        # Prefer a memorable port (8090) in LAN mode; fall back to an ephemeral port if busy.
        try:
            httpd = ThreadingHTTPServer((bind_host, 8090), handler_cls)
        except OSError:
            httpd = ThreadingHTTPServer((bind_host, 0), handler_cls)
    else:
        httpd = ThreadingHTTPServer((bind_host, bind_port), handler_cls)

    server_holder.append(httpd)
    actual_port = httpd.server_address[1]
    cmd = [
        sys.executable,
        str(state.app_root / "migrate_vpx109.py"),
        "--web",
        "--port",
        str(actual_port),
        "--no-browser",
    ]
    if host:
        cmd.extend(["--host", str(host)])
    if lan:
        cmd.append("--lan")
    if lan_mode and state.access_pin:
        cmd.extend(["--pin", str(state.access_pin)])
    if config_path is not None:
        cmd.extend(["--config", str(config_path)])
    if no_config:
        cmd.append("--no-config")
    if scan_root is not None:
        cmd.extend(["--scan-root", str(scan_root)])
    state.restart_cmd = cmd
    local_url = f"http://127.0.0.1:{actual_port}/"

    if lan_mode:
        ips = detect_lan_ips()
        state.lan_urls = [f"http://{ip}:{actual_port}/" for ip in ips]
        print("VPX 10.9 Migrator Web UI (LAN Remote Mode)")
        print(f"  Local:  {local_url}")
        if state.lan_urls:
            for u in state.lan_urls:
                print(f"  LAN:    {u}")
        else:
            print(f"  LAN:    http://<this-pc-ip>:{actual_port}/")
        print(f"  PIN:    {state.access_pin}   (required on remote devices; localhost needs no PIN)")
        print("  Note:   If Windows Firewall prompts, allow access on Private networks.")
    else:
        print(f"VPX 10.9 Migrator Web UI running at {local_url}")
    print("Press Ctrl+C (or click 'Stop Server' in the browser) to exit.")
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(local_url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Web UI server...")
    finally:
        state.stop()
        httpd.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local / LAN Web UI for VPX 10.8 -> 10.9 Migrator.")
    parser.add_argument("--version", action="version", version=f"vpx109-migrator {core.__version__}")
    parser.add_argument("--config", default=None, help=f"INI config file (default: ./{core.DEFAULT_CONFIG_NAME})")
    parser.add_argument("--no-config", action="store_true", help="Ignore ./migrate_vpx109.ini")
    parser.add_argument("--scan-root", default=None, help="Optional backup drive/folder root to auto-discover")
    parser.add_argument("--port", type=int, default=0, help="Server port (default: auto-pick, or 8090 in --lan mode)")
    parser.add_argument("--lan", action="store_true", help="Allow remote control over your local network (protected by a 6-digit PIN)")
    parser.add_argument("--host", default=None, help="Bind address (default: 127.0.0.1, or 0.0.0.0 with --lan)")
    parser.add_argument("--pin", default=None, help="Custom session PIN for --lan mode (default: random 6-digit PIN)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web browser")
    parser.add_argument("--self-test", action="store_true", help="Run Web UI API self-test and exit")
    args = parser.parse_args(argv)
    if args.self_test:
        from ..tests.test_ui import run_ui_self_test

        return run_ui_self_test()
    return serve_web_ui(
        config_path=Path(args.config) if args.config else None,
        scan_root=Path(args.scan_root) if args.scan_root else None,
        no_config=bool(args.no_config),
        port=int(args.port),
        host=args.host,
        lan=bool(args.lan),
        pin=args.pin,
        open_browser=not bool(args.no_browser),
    )
