import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from reader.app import create_app


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "reader.sqlite3"

    def client(self):
        return TestClient(create_app(self.database), base_url="http://localhost")

    def test_fresh_demo_workspace(self):
        with self.client() as client:
            self.assertEqual(client.get("/healthz").json(), {"status": "ok"})
            response = client.get("/api/v1/meters")
            self.assertEqual(response.status_code, 200)
            records = response.json()["meters"]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["mode"], "demo")
            self.assertEqual(records[0]["name"], "Demo meter")
            self.assertEqual(records[0]["baseline_m3"], "12.345678")
            self.assertEqual(client.get(f"/api/v1/meters/{records[0]['id']}").json(), records[0])

    def test_create_edit_and_restart(self):
        with self.client() as client:
            response = client.post("/api/v1/meters", json={"name": "  Kitchen  ", "baseline_m3": "00012.000010"})
            self.assertEqual(response.status_code, 201)
            meter = response.json()
            self.assertEqual(meter, {"id": meter["id"], "name": "Kitchen", "mode": "demo", "baseline_m3": "12.00001", "source_id": None, "acquisition_enabled": False})
            path = f"/api/v1/meters/{meter['id']}"
            self.assertEqual(client.patch(path, json={"name": "Kitchen updated"}).json(), {**meter, "name": "Kitchen updated"})
        with self.client() as client:
            self.assertEqual(len(client.get("/api/v1/meters").json()["meters"]), 2)
            self.assertEqual(client.get(path).json(), {**meter, "name": "Kitchen updated"})
            response = client.patch(path, json={"baseline_m3": None})
            self.assertEqual(response.json(), {**meter, "name": "Kitchen updated", "baseline_m3": None})
            self.assertEqual(client.get("/api/v1/meters/nonexistent").status_code, 404)

    def test_exact_volume_and_invalid_changes_never_mutate(self):
        with self.client() as client:
            response = client.post("/api/v1/meters", json={"name": "Limit", "baseline_m3": "9223372036854.775807"})
            self.assertEqual(response.status_code, 201)
            meter = response.json()
            self.assertEqual(meter["baseline_m3"], "9223372036854.775807")
            path = f"/api/v1/meters/{meter['id']}"
            for value in ("9223372036854.775808", "1.0000001", "-1", "1e2", "1,23", 1.1, True, "", "１２", {}, "NaN"):
                with self.subTest(value=value):
                    self.assertEqual(client.patch(path, json={"baseline_m3": value}).status_code, 422)
            for payload in ({"mode": "production"}, {}, {"name": None}, {"name": "x"*101}, {"name": "\u0000"}, {"baseline_m3": "1", "name": ""}):
                with self.subTest(payload=payload):
                    self.assertEqual(client.patch(path, json=payload).status_code, 422)
            self.assertEqual(client.get(path).json(), meter)
            self.assertEqual(client.patch(path, json={"baseline_m3": "0.000000"}).json()["baseline_m3"], "0")
            self.assertEqual(client.patch(path, json={"baseline_m3": "0.000001"}).json()["baseline_m3"], "0.000001")

    def test_untrusted_web_requests_and_ambiguous_json_never_mutate(self):
        with self.client() as client:
            payload = {"name": "Test", "baseline_m3": "1"}
            url = "/api/v1/meters"
            self.assertEqual(client.post(url, json=payload, headers={"Origin": "https://evil.example"}).status_code, 403)
            self.assertEqual(client.post(url, json=payload, headers={"Origin": "null"}).status_code, 403)
            self.assertEqual(client.post(url, json=payload, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
            self.assertEqual(client.post(url, data=payload).status_code, 415)
            self.assertEqual(client.post(url, content=b'{"name":"a","name":"b","baseline_m3":null}', headers={"Content-Type": "application/json"}).status_code, 422)
            self.assertEqual(client.post(url, content=b"x"*8193, headers={"Content-Type": "application/json"}).status_code, 413)
            self.assertEqual(client.get(url, headers={"Host": "attacker.example"}).status_code, 400)
            self.assertEqual(client.post(url, json=payload, headers={"Host": "attacker.example", "Origin": "http://attacker.example"}).status_code, 400)
            self.assertEqual(len(client.get(url).json()["meters"]), 1)
            response = client.post(url, json=payload, headers={"Origin": "http://localhost"})
            self.assertEqual(response.status_code, 201)
            self.assertNotIn("access-control-allow-origin", response.headers)
            self.assertEqual(client.get(url, headers={"Host": "192.168.10.5:8080"}).status_code, 200)

    def test_workspace_assets_only_and_private_browser_headers(self):
        web = Path(self.temp.name) / "web"
        web.mkdir()
        (web / "index.html").write_text("<html>workspace</html>", encoding="utf-8")
        (web / "app.js").write_text("console.log('workspace')", encoding="utf-8")
        (web / "styles.css").write_text("body {}", encoding="utf-8")
        (web / "calibration-geometry.mjs").write_text("export const geometry = 1;", encoding="utf-8")
        (web / "recognition-diagnostic.mjs").write_text("export const diagnostic = 1;", encoding="utf-8")
        (web / "private.txt").write_text("not public", encoding="utf-8")
        with TestClient(create_app(self.database, web_dir=web), base_url="http://localhost") as client:
            response = client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn("workspace", response.text)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.get("/app.js").status_code, 200)
            self.assertEqual(client.get("/styles.css").status_code, 200)
            geometry=client.get("/calibration-geometry.mjs")
            self.assertEqual(geometry.status_code,200)
            self.assertIn("application/javascript",geometry.headers["content-type"])
            diagnostic=client.get("/recognition-diagnostic.mjs")
            self.assertEqual(diagnostic.status_code,200)
            self.assertIn("application/javascript",diagnostic.headers["content-type"])
            self.assertEqual(client.get("/private.txt").status_code, 404)
            self.assertEqual(client.get("/data/reader.sqlite3").status_code, 404)

    def test_explicit_dns_host_and_exact_port_origin(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"WMR_ALLOWED_HOSTS": "reader.local"}):
            app = create_app(self.database)
        with TestClient(app, base_url="http://reader.local:8080") as client:
            url = "/api/v1/meters"
            self.assertEqual(client.get(url).status_code, 200)
            self.assertEqual(client.get(url, headers={"Host": "reader.local.evil.example"}).status_code, 400)
            data = {"name": "Explicit host", "baseline_m3": None}
            self.assertEqual(client.post(url, json=data, headers={"Origin": "http://reader.local"}).status_code, 403)
            self.assertEqual(client.post(url, json=data, headers={"Origin": "http://reader.local:8080"}).status_code, 201)
            self.assertEqual(client.get(url, headers={"Host": "[fd00::1]:8080"}).status_code, 200)

    def test_streamed_oversize_and_invalid_id(self):
        with self.client() as client:
            url = "/api/v1/meters"
            response = client.post(url, content=iter([b"x"*4096, b"x"*4096, b"x"]),
                                   headers={"Content-Type": "application/json"})
            self.assertEqual(response.status_code, 413)
            self.assertEqual(client.patch(url + "/invalid", json={"name":"untouched"}).status_code, 404)
            self.assertEqual(len(client.get(url).json()["meters"]), 1)

    def test_names_are_canonical_for_the_browser_after_restart(self):
        with self.client() as client:
            response = client.post("/api/v1/meters", json={
                "name": "\ufeff\u2003Kitchen\u00a0\ufeff", "baseline_m3": None})
            self.assertEqual(response.status_code, 201)
            meter = response.json()
            self.assertEqual(meter["name"], "Kitchen")
            path = f"/api/v1/meters/{meter['id']}"
            response = client.patch(path, json={"name": "\ufeff" + "💧" * 100 + "\ufeff"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["name"], "💧" * 100)
            for name in ("\ufeff\u2003", "\u0085Kitchen", "Kitchen\u0085",
                         "\u001cKitchen", "Kitchen\u001d", "\u001eKitchen", "Kitchen\u001f",
                         "💧" * 101):
                with self.subTest(name=name):
                    self.assertEqual(client.patch(path, json={"name": name}).status_code, 422)
        with self.client() as client:
            self.assertEqual(client.get(path).json()["name"], "💧" * 100)
            self.assertIn({"id": meter["id"], "name": "💧" * 100, "mode": "demo", "baseline_m3": None, "source_id": None, "acquisition_enabled": False},
                          client.get("/api/v1/meters").json()["meters"])
