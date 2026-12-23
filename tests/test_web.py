"""API handler tests: dispatch() is called directly, plus one real socket round trip."""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path

from carshop import schema
from carshop.web import server
from carshop.workspace import Workspace
from tests.test_pictures import JPEG, PNG, WEBP

JSON = "application/json"


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Workspace(Path(self._tmp.name) / "ws")
        self.ws.init(sample=True)

    def call(self, method, path, body=None):
        data = b"" if body is None else json.dumps(body).encode()
        response = server.dispatch(self.ws, method, path, data, JSON)
        return response, (json.loads(response.body) if response.content_type.startswith(JSON) else None)


class ReadEndpointTests(ApiTestCase):
    def test_state_matches_core(self):
        response, state = self.call("GET", "/api/state")
        self.assertEqual(response.status, 200)
        for key in ("offers", "best", "round", "actions", "trade", "dealers"):
            self.assertIn(key, state)
        self.assertIn("dealer_discount", state["offers"][0])

    def test_schema_lists_every_table(self):
        _, payload = self.call("GET", "/api/schema")
        self.assertEqual(set(payload["tables"]), set(schema.TABLES))
        self.assertIn("buyer", payload["config"])

    def test_tactics_and_brief_and_draft(self):
        self.assertEqual(self.call("GET", "/api/tactics")[0].status, 200)
        dealer_id = self.ws.read_table("dealers")[0]["id"]
        _, brief = self.call("GET", f"/api/brief/{dealer_id}")
        self.assertEqual(brief["dealer"]["id"], dealer_id)
        self.assertEqual(self.call("GET", f"/api/draft/{dealer_id}?round=2")[0].status, 200)
        self.assertEqual(self.call("GET", f"/api/draft/{dealer_id}?round=9")[0].status, 400)

    def test_unknown_dealer_and_route_are_404(self):
        self.assertEqual(self.call("GET", "/api/brief/nope")[0].status, 404)
        self.assertEqual(self.call("GET", "/api/draft/nope")[0].status, 404)
        self.assertEqual(self.call("GET", "/api/nothing")[0].status, 404)
        self.assertEqual(self.call("GET", "/api/widgets/x")[0].status, 404)

    def test_csv_export_zip_has_every_table(self):
        response, _ = self.call("GET", "/api/export.zip")
        self.assertEqual(response.content_type, "application/zip")
        names = set(zipfile.ZipFile(BytesIO(response.body)).namelist())
        self.assertEqual(names, {f"{t}.csv" for t in schema.TABLES})


class WriteEndpointTests(ApiTestCase):
    def test_create_update_delete_task(self):
        response, row = self.call("POST", "/api/tasks", {"title": "Call back"})
        self.assertEqual(response.status, 201)
        self.assertEqual(row["status"], "open")
        _, updated = self.call("PATCH", f"/api/tasks/{row['id']}", {"status": "done"})
        self.assertEqual(updated["status"], "done")
        self.assertEqual(self.call("DELETE", f"/api/tasks/{row['id']}")[0].status, 200)
        self.assertEqual(self.call("DELETE", f"/api/tasks/{row['id']}")[0].status, 404)

    def test_validation_errors_are_400_with_all_messages(self):
        response, payload = self.call(
            "POST", "/api/offers", {"dealer_id": "ghost", "otd": "abc", "round": "7"}
        )
        self.assertEqual(response.status, 400)
        self.assertGreaterEqual(len(payload["errors"]), 3)

    def test_update_missing_row_is_404_and_unknown_table_404(self):
        self.assertEqual(self.call("PATCH", "/api/offers/zzz", {"notes": "x"})[0].status, 404)
        self.assertEqual(self.call("POST", "/api/bogus", {})[0].status, 404)

    def test_vehicles_use_the_same_endpoints(self):
        body = {"id": "civic", "make": "Honda", "model": "Civic", "target_otd": "$25,000"}
        response, row = self.call("POST", "/api/vehicles", body)
        self.assertEqual(response.status, 201)
        self.assertEqual(row["target_otd"], "25000")
        self.assertIn("civic", {v["id"] for v in self.call("GET", "/api/state")[1]["vehicles"]})
        self.assertEqual(self.call("DELETE", "/api/vehicles/civic")[0].status, 200)

    def test_dealer_with_offers_cannot_be_deleted(self):
        dealer_id = self.ws.read_table("offers")[0]["dealer_id"]
        response, payload = self.call("DELETE", f"/api/dealers/{dealer_id}")
        self.assertEqual(response.status, 400)
        self.assertIn("offers", payload["errors"][0])

    def test_config_update_is_all_or_nothing(self):
        before = self.ws.read_config()["buyer"]["first_name"]
        response, _ = self.call("PUT", "/api/config", {"buyer.first_name": "Zed", "rounds.current": "9"})
        self.assertEqual(response.status, 400)
        self.assertEqual(self.ws.read_config()["buyer"]["first_name"], before)
        response, config = self.call("PUT", "/api/config", {"buyer.first_name": "Zed", "rounds.current": 3})
        self.assertEqual(config["buyer"]["first_name"], "Zed")
        self.assertEqual(config["rounds"]["current"], 3)

    def test_the_payment_plan_is_saved_and_read_back(self):
        plan = {"payment_plan.down_payment": "12,000", "payment_plan.payoff_months": "24"}
        self.assertEqual(self.call("PUT", "/api/config", plan)[0].status, 200)
        _, state = self.call("GET", "/api/state")
        self.assertEqual(state["config"]["payment_plan"], {"down_payment": "12000", "payoff_months": 24})
        _, schema_payload = self.call("GET", "/api/schema")
        self.assertIn("payment_plan", schema_payload["config"])

    def test_writes_require_json_and_valid_json(self):
        plain = server.dispatch(self.ws, "POST", "/api/tasks", b'{"title": "x"}', "text/plain")
        self.assertEqual(plain.status, 415)
        broken = server.dispatch(self.ws, "POST", "/api/tasks", b"{oops", JSON)
        self.assertEqual(broken.status, 400)
        self.assertEqual(self.call("POST", "/api/tasks", ["not", "an", "object"])[0].status, 400)


class LineItemTests(ApiTestCase):
    def test_added_fee_is_flagged_and_otd_recalculated(self):
        offer = next(o for o in self.ws.read_table("offers") if o["otd"] and o["otd_kind"] == "itemized")
        paperwork = [
            {"category": "price", "label": "Sale price", "amount": offer["sale_price"] or offer["otd"]}
        ]
        _, clean = self.call("POST", f"/api/line-items/{offer['id']}", {"paperwork": paperwork})
        extra = [*paperwork, {"category": "fee", "label": "Etch protection", "amount": "499"}]
        response, result = self.call("POST", f"/api/line-items/{offer['id']}", {"paperwork": extra})
        self.assertEqual(response.status, 200)
        self.assertIn("new_fee", {f["kind"] for f in result["flags"]})
        self.assertAlmostEqual(result["paperwork_otd"] - clean["paperwork_otd"], 499)

    def test_bad_inputs(self):
        self.assertEqual(self.call("POST", "/api/line-items/zzz", {"paperwork": []})[0].status, 404)
        offer_id = self.ws.read_table("offers")[0]["id"]
        self.assertEqual(self.call("POST", f"/api/line-items/{offer_id}", {"paperwork": "x"})[0].status, 400)


class StaticTests(ApiTestCase):
    def test_index_and_assets(self):
        for path, kind in (("/", "text/html"), ("/app.js", "javascript"), ("/style.css", "text/css")):
            response = server.dispatch(self.ws, "GET", path)
            self.assertEqual(response.status, 200, path)
            self.assertIn(kind, response.content_type)

    def test_path_traversal_is_refused(self):
        for path in ("/../server.py", "/%2e%2e/server.py", "/static/../../__init__.py"):
            self.assertEqual(server.dispatch(self.ws, "GET", path).status, 404, path)

    def test_visit_and_brief_routes_exist_per_dealer(self):
        for kind in ("visit", "brief"):
            response = server.dispatch(self.ws, "GET", f"/{kind}/d1")
            self.assertEqual(response.status, 200)
            self.assertIn(b"html", response.body)

    def test_visit_and_brief_serve_real_pages_with_assets(self):
        for kind, script in (("visit", b"/visit.js"), ("brief", b"/brief.js")):
            body = server.dispatch(self.ws, "GET", f"/{kind}/d1").body
            self.assertNotIn(b"Not built yet", body)
            self.assertIn(script, body)
            self.assertEqual(server.dispatch(self.ws, "GET", script.decode()).status, 200)
            self.assertEqual(server.dispatch(self.ws, "GET", f"/{kind}.css").status, 200)


class ContentTypeTests(ApiTestCase):
    def post(self, content_type):
        return server.dispatch(self.ws, "POST", "/api/tasks", b'{"title": "csrf"}', content_type)

    def test_only_the_json_media_type_is_accepted(self):
        before = len(self.ws.read_table("tasks"))
        for content_type in ("text/plain; charset=application/json", "text/plain", "application/jsonx", ""):
            with self.subTest(content_type):
                self.assertEqual(self.post(content_type).status, 415)
        self.assertEqual(len(self.ws.read_table("tasks")), before)
        for content_type in ("application/json", "Application/JSON; charset=utf-8"):
            with self.subTest(content_type):
                self.assertEqual(self.post(content_type).status, 201)


class OriginAndHostTests(unittest.TestCase):
    HOSTS = {"127.0.0.1", "localhost", "laptop.tail1234.ts.net"}

    def status(self, method, host, origin=None):
        response = server.check_request_origin(method, host, origin, self.HOSTS)
        return response.status if response else None

    def test_hosts_are_allowlisted_by_name_ignoring_port(self):
        for host in ("127.0.0.1:8765", "localhost:8765", "LOCALHOST", "laptop.tail1234.ts.net"):
            self.assertIsNone(self.status("GET", host), host)
        for host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example", ""):
            self.assertEqual(self.status("GET", host), 403, host)

    def test_cross_origin_writes_are_refused(self):
        host = "127.0.0.1:8765"
        for origin in ("http://evil.example", "null", "http://127.0.0.1:9999", "http://localhost:8765"):
            self.assertEqual(self.status("POST", host, origin), 403, origin)
        self.assertIsNone(self.status("POST", host))
        self.assertIsNone(self.status("POST", host, "http://127.0.0.1:8765"))
        self.assertIsNone(self.status("PATCH", "laptop.tail1234.ts.net", "https://laptop.tail1234.ts.net"))

    def test_extra_hosts_come_from_the_environment(self):
        with unittest.mock.patch.dict("os.environ", {server.ALLOWED_HOSTS_ENV: "a.ts.net, B.ts.net"}):
            self.assertEqual(server.allowed_hosts(), {"127.0.0.1", "localhost", "a.ts.net", "b.ts.net"})


class SocketTests(ApiTestCase):
    def test_binds_loopback_and_serves_state(self):
        httpd = server.make_server(self.ws, port=0)
        self.addCleanup(httpd.server_close)
        self.assertEqual(httpd.server_address[0], "127.0.0.1")
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        with urllib.request.urlopen(base + "/api/state") as res:
            self.assertIn("offers", json.loads(res.read()))
        request = urllib.request.Request(
            base + "/api/tasks", json.dumps({"title": "x"}).encode(), {"Content-Type": JSON}, method="POST"
        )
        with urllib.request.urlopen(request) as res:
            self.assertEqual(res.status, 201)
        bad = urllib.request.Request(base + "/api/offers", b"{}", {"Content-Type": JSON}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(bad)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 400)

    def test_bad_content_length_is_a_400_not_a_dropped_connection(self):
        import http.client

        httpd = server.make_server(self.ws, port=0)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)
        for length in ("abc", "-5"):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            conn.putrequest("POST", "/api/tasks")
            conn.putheader("Content-Type", JSON)
            conn.putheader("Content-Length", length)
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 400)
            conn.close()

    def test_unexpected_failure_is_a_500_json_error(self):
        with unittest.mock.patch.object(Workspace, "read_table", side_effect=OSError("disk gone")):
            response, body = self.call("GET", "/api/tasks")
        self.assertEqual(response.status, 500)
        self.assertIn("disk gone", body["errors"][0])

    def test_an_os_error_answer_gives_the_reason_without_the_path(self):
        failure = PermissionError(errno.EACCES, "Permission denied", str(self.ws.path / "pictures.csv"))
        with unittest.mock.patch.object(Workspace, "read_table", side_effect=failure):
            for path in ("/api/tasks", "/pictures/p1"):
                response, body = self.call("GET", path)
                self.assertEqual(response.status, 500, path)
                self.assertEqual(body["errors"], ["server error: Permission denied"], path)

    def test_rebinding_host_and_cross_site_write_get_403_over_the_socket(self):
        httpd = server.make_server(self.ws, port=0)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        before = len(self.ws.read_table("tasks"))

        def code(path, headers, data=None):
            request = urllib.request.Request(base + path, data, headers, method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(request) as res:
                    return res.status
            except urllib.error.HTTPError as exc:
                exc.close()
                return exc.code

        self.assertEqual(code("/api/state", {"Host": "evil.example"}), 403)
        write = {"Content-Type": JSON, "Origin": "http://evil.example"}
        self.assertEqual(code("/api/tasks", write, b'{"title": "x"}'), 403)
        self.assertEqual(len(self.ws.read_table("tasks")), before)


class PictureRouteTests(ApiTestCase):
    """Over a socket, so paths and headers arrive as a browser or an attacker would send them."""

    def setUp(self):
        super().setUp()
        httpd = server.make_server(self.ws, port=0)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]
        self.file = self.ws.pictures_dir / "p1.png"
        self.secret = self.ws.path.parent / "secret.png"
        self.secret.write_bytes(PNG)

    def request(self, path, method="GET", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        return response, response.read()

    def set_file(self, name):
        rows = self.ws.read_table("pictures")
        rows[0]["file"] = name
        self.ws.write_table("pictures", rows)

    def assert_not_found(self, path="/pictures/p1"):
        response, body = self.request(path)
        self.assertEqual(response.status, 404, path)
        self.assertNotIn(b"PNG", body, path)
        self.assertNotIn(str(self.ws.path).encode(), body, path)

    def test_picture_is_served_with_its_headers(self):
        response, body = self.request("/pictures/p1")
        self.assertEqual(response.status, 200)
        self.assertEqual(body, self.file.read_bytes())
        expected = {
            "Content-Type": "image/png",
            "Content-Length": str(len(body)),
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'none'",
            "Cache-Control": "no-cache",
            "ETag": f'"{hashlib.sha256(body).hexdigest()}"',
        }
        self.assertEqual({name: response.headers[name] for name in expected}, expected)

    def test_type_and_bytes_are_read_from_the_file_at_each_request(self):
        for data, kind in ((JPEG, "image/jpeg"), (WEBP, "image/webp"), (PNG, "image/png")):
            self.file.write_bytes(data)
            response, body = self.request("/pictures/p1")
            self.assertEqual((response.headers["Content-Type"], body), (kind, data))

    def test_a_browser_holding_the_current_bytes_gets_an_empty_304(self):
        first, body = self.request("/pictures/p1")
        etag = first.headers["ETag"]
        for held in (etag, f"W/{etag}", f'"other", {etag}', "*"):
            with self.subTest(held):
                response, sent = self.request("/pictures/p1", headers={"If-None-Match": held})
                self.assertEqual((response.status, sent), (304, b""))
                for name in ("ETag", "Cache-Control", "X-Content-Type-Options", "Content-Security-Policy"):
                    self.assertEqual(response.headers[name], first.headers[name], name)
        response, sent = self.request("/pictures/p1", headers={"If-None-Match": '"other", W/"older"'})
        self.assertEqual((response.status, sent), (200, body))

    def test_changed_or_refused_bytes_are_never_a_304(self):
        held = {"If-None-Match": self.request("/pictures/p1")[0].headers["ETag"]}
        self.file.write_bytes(JPEG)
        response, sent = self.request("/pictures/p1", headers=held)
        self.assertEqual((response.status, sent), (200, JPEG))
        self.file.write_bytes(b"<html>")
        for tag in (held["If-None-Match"], f'"{hashlib.sha256(b"<html>").hexdigest()}"', "*"):
            self.assertEqual(self.request("/pictures/p1", headers={"If-None-Match": tag})[0].status, 404, tag)

    def test_a_file_that_is_not_a_usable_picture_is_refused(self):
        too_big = JPEG + bytes(schema.MAX_PICTURE_BYTES)
        for data in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html>", PNG[:-4], b"", too_big):
            with self.subTest(size=len(data), start=data[:5]):
                self.file.write_bytes(data)
                self.assert_not_found()

    def test_a_path_in_the_request_is_never_opened(self):
        for path in (
            "/pictures/../../secret.png",
            "/pictures/..%2f..%2fsecret.png",
            "/pictures/%2e%2e%2f%2e%2e%2fsecret.png",
            "/pictures/%252e%252e%252fsecret.png",
            "/pictures/..%5c..%5csecret.png",
            "/pictures/%2f" + str(self.secret).lstrip("/"),
            "/pictures/p1.png",
            "/pictures/p1%00",
        ):
            self.assert_not_found(path)

    def test_unknown_empty_and_non_numeric_ids_are_not_found(self):
        for path in (
            "/pictures/p999",
            "/pictures/",
            "/pictures",
            "/pictures/abc",
            "/pictures/1",
            "/pictures/P1",
        ):
            self.assert_not_found(path)

    def test_a_row_naming_a_file_outside_the_folder_is_refused(self):
        for name in ("../../secret.png", str(self.secret), "../pictures.csv", ""):
            with self.subTest(name):
                self.set_file(name)
                self.assert_not_found()

    def test_a_missing_file_is_not_found(self):
        self.file.unlink()
        self.assert_not_found()

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_a_symlinked_file_or_folder_is_refused(self):
        self.file.unlink()
        self.file.symlink_to(self.secret)
        self.assert_not_found()
        folder = self.ws.pictures_dir
        moved = folder.rename(folder.with_name("moved"))
        folder.symlink_to(moved, target_is_directory=True)
        self.assert_not_found("/pictures/p2")

    def test_bad_host_is_refused(self):
        response, body = self.request("/pictures/p1", headers={"Host": "evil.example"})
        self.assertEqual(response.status, 403)
        self.assertNotIn(b"PNG", body)

    def test_other_methods_are_refused_as_elsewhere(self):
        for method, status in (("POST", 405), ("PUT", 405), ("DELETE", 405), ("HEAD", 501)):
            self.assertEqual(self.request("/pictures/p1", method)[0].status, status, method)
        self.assertTrue(self.file.is_file())


if __name__ == "__main__":
    unittest.main()
