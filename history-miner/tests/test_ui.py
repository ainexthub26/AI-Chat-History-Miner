from __future__ import annotations

import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from history_miner_ui import create_server, inspect_pipeline, without_canvas_markup

from .helpers import make_conversation, make_message, write_export_zip


class WebUITests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "data" / "history.db"
        self.reports = self.root / "reports"
        self.server = create_server(self.db, self.reports, max_upload_bytes=16_384)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self) -> None:
        if self.thread.is_alive():
            self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def request(self, method, path, *, body=None, headers=None):
        request_headers = {"X-HM-Token": self.server.token} if headers is None else headers
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def upload(self, body):
        return self.request(
            "POST", "/api/import", body=body,
            headers={"X-HM-Token": self.server.token, "Content-Type": "application/zip"},
        )

    def test_loopback_token_and_host(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertGreater(self.server.server_address[1], 0)
        for headers in ({}, {"X-HM-Token": "incorrect"},
                        {"X-HM-Token": self.server.token, "Host": "outside.example"}):
            with self.subTest(headers=list(headers)):
                status, response_headers, _ = self.request("GET", "/api/status", headers=headers)
                self.assertEqual(status, 403)
                self.assertNotIn("Access-Control-Allow-Origin", response_headers)
        status, _, _ = self.request("POST", "/api/quit", headers={})
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/", headers={"Host": "outside.example"})
        self.assertEqual(status, 403)
        status, headers, page = self.request("GET", "/", headers={
            "Host": f"localhost:{self.server.server_port}",
        })
        self.assertEqual(status, 200)
        self.assertIn(b"AI Chat History Miner", page)
        self.assertNotIn(self.server.token.encode(), page)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        for path in ("/app.js", "/markdown.js", "/style.css"):
            asset_status, _, asset = self.request("GET", path)
            self.assertEqual(asset_status, 200)
            self.assertTrue(asset)
        status, _, data = self.request("GET", "/api/status")
        self.assertEqual((status, json.loads(data)["has_database"]), (200, False))

    def test_import_search_and_conversation(self) -> None:
        secret = "sk-" + "proj-" + "x7" * 16
        conversation = make_conversation("synthetic", title="Offline <Notes>", text="Find the blue compass")
        root = conversation["current_node"]
        conversation["id"] = secret
        middle = "z-system"
        placeholder = "placeholder"
        tip = "a-assistant"
        branch = "alternate"
        conversation["update_time"] = 1700000000
        conversation["current_node"] = tip
        conversation["mapping"][root]["children"] = [middle, branch]
        conversation["mapping"][placeholder] = {
            "id": placeholder, "parent": middle, "children": [tip], "message": None,
        }
        reply = "<script>alert('fixture')</script>\n" + secret
        for node, parent, children, role, message in (
            (middle, root, [placeholder], "system", "hidden fixture"),
            (tip, placeholder, [], "assistant", reply),
            (branch, root, [], "assistant", "alternate fixture"),
        ):
            conversation["mapping"][node] = {
                "id": node, "parent": parent, "children": children,
                "message": make_message(node, role=role, text=message),
            }
        ambiguous = make_conversation("ambiguous", text="Do not show this fixture")
        ambiguous["current_node"] = "missing"
        ambiguous["update_time"] = 1700000000
        export = write_export_zip(self.root / "fixture.zip", {"conversations.json": [conversation, ambiguous]})
        status, _, body = self.upload(export.read_bytes())
        self.assertEqual(status, 200)
        events = [json.loads(line) for line in body.splitlines()]
        self.assertEqual([event["stage"] for event in events], ["inspect", "ingest", "done"])
        self.assertEqual(events[-1]["lines"], [
            "INSPECT=READY conversations=2 warnings=0", "EVIDENCE=COMMITTED",
            "INDEX=CURRENT", "REPORTS=CURRENT", "HM_UPDATE=PASS",
        ])
        self.assertTrue(self.db.is_file())
        self.assertTrue((self.reports / "current.json").is_file())

        status, _, body = self.request("GET", "/api/search?q=blue+compass")
        self.assertEqual(status, 200)
        self.assertFalse(secret.encode() in body)
        hit, = json.loads(body)["results"]
        self.assertIsInstance(hit["id"], int)
        self.assertEqual(hit["title"], "Offline <Notes>")
        self.assertTrue(hit["updated"].startswith("2023-11-14"))
        self.assertEqual(hit["match"], "user-authored")
        self.assertEqual(hit["snippet"], "Find the blue compass")

        status, headers, body = self.request("GET", f"/api/conversation?id={hit['id']}")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertNotIn(b"<script>", body)
        self.assertFalse(secret.encode() in body)
        messages = json.loads(body)["messages"]
        self.assertEqual([message["role"] for message in messages], ["user", "assistant"])
        self.assertEqual(messages[0]["text"], "Find the blue compass")
        self.assertTrue(messages[1]["text"].startswith("<script>alert('fixture')</script>\n"))
        self.assertTrue(messages[1]["text"].endswith("[REDACTED]"))
        with closing(sqlite3.connect(self.db)) as conn:
            ambiguous_id, = conn.execute("SELECT rowid FROM conversations WHERE conversation_id = 'ambiguous'").fetchone()
        status, _, body = self.request("GET", f"/api/conversation?id={ambiguous_id}")
        self.assertEqual(status, 409)
        self.assertIn(b"AMBIGUOUS", body)
        self.assertNotIn(b"Do not show", body)

    def test_legacy_database_with_message_free_root(self) -> None:
        conversation = make_conversation("legacy", text="Find the legacy landmark")
        conversation["update_time"] = 1700000000
        first = conversation["current_node"]
        conversation["mapping"][first]["parent"] = "empty-root"
        conversation["mapping"]["empty-root"] = {"parent": None, "children": [first], "message": None}
        export = write_export_zip(self.root / "legacy.zip", {"conversations.json": [conversation]})
        status, _, body = self.upload(export.read_bytes())
        self.assertEqual(status, 200)
        self.assertIn(b"HM_UPDATE=PASS", body)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DROP TABLE IF EXISTS conversation_active_paths")
        _, _, body = self.request("GET", "/api/search?q=legacy+landmark")
        hit, = json.loads(body)["results"]
        status, _, body = self.request("GET", f"/api/conversation?id={hit['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["messages"], [{"role": "user", "text": "Find the legacy landmark"}])

    def test_conversation_omits_citation_markers_without_changing_evidence(self) -> None:
        original = "Archive note \ue200cite\ue202turn0view0\ue202turn1search4\ue201kept. \ue2ff"
        conversation = make_conversation("cited", text=original)
        conversation["update_time"] = 1700000000
        export = write_export_zip(self.root / "cited.zip", {"conversations.json": [conversation]})
        status, _, body = self.upload(export.read_bytes())
        self.assertEqual(status, 200)
        self.assertIn(b"HM_UPDATE=PASS", body)
        _, _, body = self.request("GET", "/api/search?q=archive+note")
        hit, = json.loads(body)["results"]
        self.assertEqual(hit["snippet"], "Archive note kept. ")
        self.assertFalse(any("\ue200" <= character <= "\ue2ff" for character in hit["title"] + hit["snippet"]))
        status, _, body = self.request("GET", f"/api/conversation?id={hit['id']}")
        self.assertEqual(status, 200)
        message, = json.loads(body)["messages"]
        self.assertEqual(message["text"], "Archive note kept. ")
        with closing(sqlite3.connect(self.db)) as conn:
            stored, = conn.execute("SELECT text FROM message_versions WHERE conversation_id = 'cited'").fetchone()
            self.assertEqual(stored, original)

    def test_conversation_omits_canvas_markup_without_changing_evidence(self) -> None:
        original = ('Here it is.\n:::writing{variant="document" id="64725" title="Plan \\"A\\""}\n'
                    "Canvas body\n:::\nDone.")
        conversation = make_conversation("canvas", text=original)
        conversation["update_time"] = 1700000000
        export = write_export_zip(self.root / "canvas.zip", {"conversations.json": [conversation]})
        status, _, body = self.upload(export.read_bytes())
        self.assertEqual(status, 200)
        self.assertIn(b"HM_UPDATE=PASS", body)
        expected = 'Here it is.\nPlan "A"\nCanvas body\n\nDone.'
        _, _, body = self.request("GET", "/api/search?q=canvas+body")
        hit, = json.loads(body)["results"]
        self.assertEqual(hit["snippet"], expected)
        status, _, body = self.request("GET", f"/api/conversation?id={hit['id']}")
        self.assertEqual(status, 200)
        message, = json.loads(body)["messages"]
        self.assertEqual(message["text"], expected)
        with closing(sqlite3.connect(self.db)) as conn:
            stored, = conn.execute("SELECT text FROM message_versions WHERE conversation_id = 'canvas'").fetchone()
            self.assertEqual(stored, original)

    def test_canvas_markup_edge_cases(self) -> None:
        self.assertEqual(without_canvas_markup('Intro\n:::writing{variant="docu...'), "Intro\n...")
        self.assertEqual(without_canvas_markup(":::writing{variant=\"email\"}\nHi\n:::"), "\nHi\n")
        self.assertEqual(without_canvas_markup("A note\n:::\nkept"), "A note\n:::\nkept")
        self.assertEqual(without_canvas_markup("Inline :::writing{x} stays"), "Inline :::writing{x} stays")
        self.assertEqual(without_canvas_markup(":::writing{x} not canvas\nend"), ":::writing{x} not canvas\nend")

    def test_reimport_backfills_legacy_message_order_without_revising_evidence(self) -> None:
        conversation = make_conversation("legacy", text="Find the legacy landmark")
        conversation["update_time"] = 1700000000
        first = conversation["current_node"]
        conversation["current_node"] = "answer"
        conversation["mapping"][first]["children"] = ["placeholder"]
        conversation["mapping"]["placeholder"] = {
            "parent": first, "children": ["answer"], "message": None,
        }
        conversation["mapping"]["answer"] = {
            "parent": "placeholder", "children": [],
            "message": make_message("answer", role="assistant", text="Here it is."),
        }
        export = write_export_zip(self.root / "legacy.zip", {"conversations.json": [conversation]}).read_bytes()
        status, _, body = self.upload(export)
        self.assertEqual(status, 200)
        self.assertIn(b"EVIDENCE=COMMITTED", body)
        with closing(sqlite3.connect(self.db)) as conn:
            original_paths = conn.execute("SELECT * FROM conversation_active_paths").fetchall()
            self.assertEqual(len(original_paths), 1)
            conn.execute("DELETE FROM conversation_active_paths")
            conn.commit()
            evidence = {
                table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("meta", "runs", "conversation_observations", "message_versions")
            }
        report_files = {path: path.read_bytes() for path in self.reports.rglob("*") if path.is_file()}
        _, _, body = self.request("GET", "/api/search?q=legacy+landmark")
        hit, = json.loads(body)["results"]
        view = f"/api/conversation?id={hit['id']}"
        self.assertEqual(self.request("GET", view)[0], 409)

        status, _, body = self.upload(export)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.splitlines()[-1])["lines"], [
            "INSPECT=READY conversations=1 warnings=0", "EVIDENCE=UNCHANGED", "INDEX=CURRENT",
            "REPORTS=CURRENT", "ACTIVE_PATHS_BACKFILLED=1", "HM_UPDATE=PASS",
        ])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT * FROM conversation_active_paths").fetchall(), original_paths)
            for table, rows in evidence.items():
                self.assertEqual(conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall(), rows)
        self.assertEqual({path: path.read_bytes() for path in self.reports.rglob("*") if path.is_file()}, report_files)
        status, _, body = self.request("GET", view)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["messages"], [
            {"role": "user", "text": "Find the legacy landmark"},
            {"role": "assistant", "text": "Here it is."},
        ])
        with patch("history_miner_core.pipeline.parse_conversation", side_effect=AssertionError("Unneeded reparse")):
            _, _, body = self.upload(export)
        self.assertIn(b"EVIDENCE=UNCHANGED", body)
        self.assertIn(b"HM_UPDATE=PASS", body)
        self.assertNotIn(b"ACTIVE_PATHS_BACKFILLED", body)

    def test_blocked_zip_never_runs_ingest_and_cleans_up(self) -> None:
        with patch("history_miner_ui.inspect_pipeline", wraps=inspect_pipeline) as inspect:
            with patch("history_miner_ui.ingest_pipeline") as ingest:
                status, _, body = self.upload(b"not a zip")
        self.assertEqual(status, 200)
        result = json.loads(body.splitlines()[-1])
        self.assertIn("INSPECT=BLOCKED", result["lines"][0])
        self.assertEqual(result["lines"][-1], "HM_UPDATE=FAIL")
        ingest.assert_not_called()
        self.assertFalse(self.db.exists())
        self.assertFalse(inspect.call_args.args[0].exists())

    def test_known_inspect_warning_allows_ingest(self) -> None:
        export = write_export_zip(self.root / "warnings.zip", {
            "conversations-01.json": [make_conversation("one")],
            "conversations-1.json": [make_conversation("two")],
        })
        status, _, body = self.upload(export.read_bytes())
        self.assertEqual(status, 200)
        self.assertIn(b"INSPECT=READY_WITH_WARNINGS", body)
        self.assertIn(b"HM_UPDATE=PASS", body)
        self.assertTrue(self.db.is_file())

    def test_unknown_inspect_warning_never_runs_ingest(self) -> None:
        with patch("history_miner_ui.inspect_pipeline", return_value={
            "status": "READY_WITH_WARNINGS", "conversation_count": 1,
            "warnings": [{"code": "NEW_WARNING", "severity": "warning"}],
        }), patch("history_miner_ui.ingest_pipeline") as ingest:
            status, _, body = self.upload(b"fixture")
        self.assertEqual(status, 200)
        self.assertIn(b"HM_UPDATE=FAIL", body)
        ingest.assert_not_called()

    def test_upload_limit(self) -> None:
        status, _, _ = self.upload(b"x" * (self.server.max_upload_bytes + 1))
        self.assertEqual(status, 413)
        self.assertFalse(self.db.exists())

    def test_quit_stops_server(self) -> None:
        status, _, _ = self.request("POST", "/api/quit", body=b"")
        self.assertEqual(status, 200)
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())

    def test_quit_waits_for_the_user_to_finish_an_import(self) -> None:
        export = write_export_zip(self.root / "fixture.zip", {
            "conversations.json": [make_conversation("in-progress")],
        })
        entered = threading.Event()
        resume = threading.Event()
        upload_result = []

        def paused_inspect(path):
            entered.set()
            if not resume.wait(5):
                raise TimeoutError("Test did not resume inspection")
            return inspect_pipeline(path)

        with patch("history_miner_ui.inspect_pipeline", side_effect=paused_inspect):
            worker = threading.Thread(target=lambda: upload_result.append(self.upload(export.read_bytes())))
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                status, _, _ = self.request("POST", "/api/quit", body=b"")
                self.assertEqual(status, 409)
                self.assertTrue(self.thread.is_alive())
            finally:
                resume.set()
                worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertIn(b"HM_UPDATE=PASS", upload_result[0][2])
        self.test_quit_stops_server()
