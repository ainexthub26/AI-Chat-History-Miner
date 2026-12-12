"""Offline browser interface for History Miner."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from history_miner_core.database import HistoryMinerDatabaseError, open_history_db
from history_miner_core.graph import resolve_active_path
from history_miner_core.pipeline import ingest_pipeline, inspect_pipeline
from history_miner_core.privacy import redact_for_display
from history_miner_core.search import search_messages

DEFAULT_MAX_UPLOAD_BYTES = 4 * 1024**3
COPY_CHUNK_BYTES = 1024**2
STATIC_ROOT = Path(__file__).with_name("history_miner_ui_static")
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/markdown.js": ("markdown.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
}
VISIBLE_ROLES = {"user-authored": "user", "assistant-visible": "assistant"}
CHATGPT_CITATIONS = re.compile(r"\ue200cite[^\ue200\ue201\r\n]*\ue201|[\ue200-\ue2ff]")
# ChatGPT Canvas wraps a document in ":::writing{variant=... title="..."}" ... ":::" lines.
CANVAS_OPEN = re.compile(r"^[ \t]*:::writing\{([^\r\n]*?)(\}[ \t]*)?$", re.MULTILINE)
CANVAS_CLOSE = re.compile(r"^[ \t]*:::[ \t]*$", re.MULTILINE)
CANVAS_TITLE = re.compile(r'\btitle="((?:[^"\\\r\n]|\\.)*)"')
CHATGPT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE | re.ASCII)
INSPECT_WARNINGS = {
    "COMPRESSION_RATIO_WARNING": "A member is highly compressed and is within the inspection limits.",
    "DUPLICATE_CONVERSATION_MEMBER_NAME": "Some archive members share a name. Entries retain their own provenance.",
    "DUPLICATE_CONVERSATION_SHARD_INDEX": "Some conversation files share a shard number.",
}
NOT_IMPORTED = ("EVIDENCE=NOT_RUN", "INDEX=NOT_RUN", "REPORTS=NOT_RUN", "HM_UPDATE=FAIL")


def json_bytes(payload: dict) -> bytes:
    # Keep markup inert on the wire, too. The client renders decoded strings as text.
    return (json.dumps(payload).replace("&", r"\u0026").replace("<", r"\u003c")
            .replace(">", r"\u003e").encode("ascii"))


def without_canvas_markup(text: str) -> str:
    opened = False

    def replace(match: re.Match) -> str:
        nonlocal opened
        if match[2] is None:
            if match.end() != len(text):  # Not Canvas markup: leave the line as written.
                return match[0]
            # Cut off inside the marker, as in a shortened snippet.
            return "..." if match[1].endswith("...") else ""
        opened = True
        title = CANVAS_TITLE.search(match[1])
        return re.sub(r"\\(.)", r"\1", title[1]) if title else ""

    text = CANVAS_OPEN.sub(replace, text)
    return CANVAS_CLOSE.sub("", text) if opened else text


def conversation_text(text: str) -> str:
    return redact_for_display(CHATGPT_CITATIONS.sub("", without_canvas_markup(text)))


def search(db: Path, query: str) -> list[dict]:
    with closing(open_history_db(db, writable=False)) as conn:
        conn.execute("BEGIN")
        hits = search_messages(conn, query, scope="visible", limit=50).hits
        results: dict[str, dict] = {}
        for hit in hits:
            if hit.conversation_id in results:
                continue
            row = conn.execute(
                "SELECT rowid, title, update_time_utc FROM conversations WHERE conversation_id = ?",
                (hit.conversation_id,),
            ).fetchone()
            results[hit.conversation_id] = {
                "id": row["rowid"],
                "chatgpt_id": hit.conversation_id if CHATGPT_ID.fullmatch(hit.conversation_id) else None,
                "title": conversation_text(row["title"] or ""),
                "updated": row["update_time_utc"],
                "match": hit.evidence_class,
                "snippet": conversation_text(hit.snippet),
            }
            if len(results) == 10:
                break
        return list(results.values())


def legacy_message_order(nodes: dict[str, dict]) -> tuple[str, ...]:
    # Older databases retain message parents but omit nodes that had no message.
    # A single chain has a unique order even if its endpoints were omitted.
    parents = {node["parent"] for node in nodes.values()}
    tips = nodes.keys() - parents
    if len(tips) != 1:
        return ()
    tip, = tips
    mapping = {node_id: {"parent": node["parent"] if node["parent"] in nodes else None}
               for node_id, node in nodes.items()}
    path = resolve_active_path(mapping, tip).active_node_ids
    return path if len(path) == len(nodes) else ()


def read_conversation(db: Path, local_id: str) -> dict | None:
    with closing(open_history_db(db, writable=False)) as conn:
        conn.execute("BEGIN")
        conversation = conn.execute(
            """
            SELECT conversation_id, preferred_conversation_observation_id,
                   title, update_time_utc, active_path_status
            FROM conversations WHERE rowid = ?
            """,
            (local_id,),
        ).fetchone()
        if conversation is None:
            return None
        if conversation["active_path_status"] != "resolved":
            return {"status": "AMBIGUOUS"}
        nodes = {
            row["node_id"]: dict(row)
            for row in conn.execute(
                """
                SELECT m.node_id, mv.parent_id AS parent, m.evidence_class, mv.text
                FROM messages m
                JOIN message_versions mv ON mv.message_version_id = m.preferred_message_version_id
                WHERE m.conversation_id = ? AND m.is_active_path = 1
                """,
                (conversation["conversation_id"],),
            )
        }
        stored_order = None
        if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'conversation_active_paths'").fetchone():
            stored_order = conn.execute(
                "SELECT node_order_json FROM conversation_active_paths WHERE conversation_observation_id = ?",
                (conversation["preferred_conversation_observation_id"],),
            ).fetchone()
    order = json.loads(stored_order[0]) if stored_order else legacy_message_order(nodes)
    if not order and nodes:
        return {"status": "ORDER_UNAVAILABLE"}
    messages = [
        {"role": VISIBLE_ROLES[node["evidence_class"]], "text": conversation_text(node["text"])}
        for node_id in order
        if (node := nodes.get(node_id)) and node["evidence_class"] in VISIBLE_ROLES and node["text"] is not None
    ]
    return {
        "status": "OK",
        "title": conversation_text(conversation["title"] or ""),
        "updated": conversation["update_time_utc"],
        "messages": messages,
    }


class HistoryMinerServer(ThreadingHTTPServer):
    def __init__(self, db: Path, reports: Path, max_upload_bytes: int):
        if max_upload_bytes <= 0:
            raise ValueError("HISTORY_MINER_MAX_UPLOAD_BYTES must be a positive integer")
        self.db = db.expanduser().resolve()
        self.reports = reports.expanduser().resolve()
        self.max_upload_bytes = max_upload_bytes
        self.token = secrets.token_urlsafe(32)
        self.import_lock = threading.Lock()
        self.stopping = False
        super().__init__(("127.0.0.1", 0), HistoryMinerHandler)
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}

    @property
    def launch_url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/#token={self.token}"

    def handle_error(self, request, client_address):
        # Do not log request URLs, export details or tracebacks.
        pass


class HistoryMinerHandler(BaseHTTPRequestHandler):
    timeout = 60

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0] not in self.server.allowed_hosts:
            self.error_json(403, "Host is not allowed.")
            return False
        if not self.path.startswith("/"):
            self.error_json(400, "Invalid request target.")
            return False
        self.target = urlsplit(self.path)
        if self.target.path.startswith("/api/"):
            tokens = self.headers.get_all("X-HM-Token", [])
            if len(tokens) != 1 or not tokens[0].isascii() or not secrets.compare_digest(tokens[0], self.server.token):
                self.error_json(403, "This session is unavailable. Reopen History Miner from its shortcut.")
                return False
        return True

    def log_message(self, format, *args):
        pass

    def start_response(self, status: int, media_type: str, length: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def send_json(self, status: int, payload: dict) -> None:
        body = json_bytes(payload)
        self.start_response(status, "application/json", len(body))
        self.wfile.write(body)

    def error_json(self, status: int, message: str) -> None:
        self.send_json(status, {"error": message})

    def do_GET(self) -> None:
        route = self.target.path
        if route in STATIC_FILES:
            name, media_type = STATIC_FILES[route]
            body = (STATIC_ROOT / name).read_bytes()
            self.start_response(200, media_type, len(body))
            self.wfile.write(body)
            return
        if route == "/api/status":
            self.send_json(200, {"has_database": self.server.db.is_file()})
            return
        if route not in {"/api/search", "/api/conversation"}:
            self.error_json(404, "Page not found.")
            return
        if not self.server.db.is_file():
            self.error_json(404, "No database yet. Import your ChatGPT export first.")
            return
        args = parse_qs(self.target.query)
        try:
            if route == "/api/search":
                query = args.get("q", [""])[0].strip()
                self.send_json(200, {"results": search(self.server.db, query) if query else []})
                return
            result = read_conversation(self.server.db, args.get("id", [""])[0])
        except (HistoryMinerDatabaseError, sqlite3.Error, OSError):
            self.error_json(500, "History Miner could not read the database.")
            return
        if result is None:
            self.error_json(404, "Conversation not found.")
        elif result["status"] == "AMBIGUOUS":
            self.error_json(409, "AMBIGUOUS: The active branch could not be determined.")
        elif result["status"] == "ORDER_UNAVAILABLE":
            self.error_json(409, "This older import lacks the message order. Re-import the original ZIP to restore it.")
        else:
            self.send_json(200, result)

    def do_POST(self) -> None:
        route = self.target.path
        if route not in {"/api/import", "/api/quit"}:
            self.error_json(404, "Page not found.")
            return
        if not self.server.import_lock.acquire(blocking=False):
            self.error_json(409, "An import is in progress. Wait for it to finish.")
            return
        try:
            if self.server.stopping:
                self.error_json(503, "History Miner is shutting down.")
            elif route == "/api/import":
                self.import_export()
            else:
                self.server.stopping = True
                try:
                    self.send_json(200, {"status": "stopped"})
                finally:
                    self.server.shutdown()
        finally:
            self.server.import_lock.release()

    def import_export(self) -> None:
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1:
            self.error_json(411, "The upload must have a known size.")
            return
        length = lengths[0]
        if not length.isascii() or not length.isdecimal() or len(length) > 20:
            self.error_json(400, "Invalid upload size.")
            return
        remaining = int(length)
        if remaining > self.server.max_upload_bytes:
            self.error_json(413, f"The upload exceeds {self.server.max_upload_bytes / 1024**3:g} GiB.")
            return
        if not remaining:
            self.error_json(400, "The upload is empty.")
            return
        if self.headers.get_content_type() not in {"application/zip", "application/octet-stream"}:
            self.error_json(415, "Choose a ChatGPT export ZIP file.")
            return

        result = None
        try:
            with TemporaryDirectory(prefix="history-miner-upload-") as directory:
                upload = Path(directory) / "upload.zip"
                with upload.open("wb") as output:
                    while remaining:
                        chunk = self.rfile.read(min(remaining, COPY_CHUNK_BYTES))
                        if not chunk:
                            self.error_json(400, "The upload ended before the whole file was received.")
                            return
                        output.write(chunk)
                        remaining -= len(chunk)
                self.start_response(200, "application/x-ndjson")
                result = self.run_import(upload)
        except OSError:
            if result is None:
                self.error_json(500, "History Miner could not receive or store the upload.")
                return
            result["lines"][-1:] = ["The temporary upload could not be removed.", "HM_UPDATE=FAIL"]
        self.send_event(**result)

    def send_event(self, stage: str, lines: list[str]) -> None:
        try:
            self.wfile.write(json_bytes({"stage": stage, "lines": lines}) + b"\n")
        except OSError:
            # The tab can close during import. Let the pipeline and cleanup finish.
            pass

    def run_import(self, upload: Path) -> dict:
        self.send_event("inspect", ["Inspecting the export…"])
        try:
            inspection = inspect_pipeline(upload)
        except Exception:
            return {"stage": "done", "lines": ["INSPECT=ERROR", *NOT_IMPORTED]}
        status = inspection["status"]
        warnings = inspection["warnings"]
        summary = f"INSPECT={status} conversations={inspection['conversation_count']} warnings={len(warnings)}"
        understood = bool(warnings) and all(
            warning["severity"] == "warning" and warning["code"] in INSPECT_WARNINGS
            for warning in warnings
        )
        if status != "READY" and not (status == "READY_WITH_WARNINGS" and understood):
            return {"stage": "done", "lines": [summary, "Export was not approved for ingest.", *NOT_IMPORTED]}

        lines = [summary]
        lines.extend(INSPECT_WARNINGS[warning["code"]] for warning in warnings if warning["code"] in INSPECT_WARNINGS)
        self.send_event("ingest", [*lines, "Importing conversations and generating reports…"])
        try:
            ingest = ingest_pipeline(upload, self.server.db, self.server.reports)
        except Exception:
            return {"stage": "done", "lines": [*lines, "EVIDENCE=UNCONFIRMED", "INDEX=UNCONFIRMED",
                                               "REPORTS=UNCONFIRMED", "HM_UPDATE=FAIL"]}
        lines.extend(f"{key.upper()}={ingest[key]}" for key in ("evidence", "index", "reports"))
        if backfilled := ingest["active_paths_backfilled"]:
            lines.append(f"ACTIVE_PATHS_BACKFILLED={backfilled}")
        passed = (ingest["evidence"] in {"COMMITTED", "UNCHANGED"}
                  and ingest["index"] in {"CURRENT", "UNAVAILABLE"} and ingest["reports"] == "CURRENT")
        lines.append(f"HM_UPDATE={'PASS' if passed else 'FAIL'}")
        return {"stage": "done", "lines": lines}


def create_server(db: Path, reports: Path, *, max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES) -> HistoryMinerServer:
    return HistoryMinerServer(db, reports, max_upload_bytes)


def main() -> None:
    home = Path(os.environ.get("HISTORY_MINER_HOME") or Path.home() / "HistoryMiner")
    db = Path(os.environ.get("HISTORY_MINER_DB") or home / "history.db")
    reports = Path(os.environ.get("HISTORY_MINER_REPORTS") or home / "reports")
    max_upload_bytes = int(os.environ.get("HISTORY_MINER_MAX_UPLOAD_BYTES") or DEFAULT_MAX_UPLOAD_BYTES)
    with create_server(db, reports, max_upload_bytes=max_upload_bytes) as server:
        threading.Thread(target=webbrowser.open, args=(server.launch_url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            # Give any import already in progress time to finish before closing.
            with server.import_lock:
                server.stopping = True


if __name__ == "__main__":
    main()
