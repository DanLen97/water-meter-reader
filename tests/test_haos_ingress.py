"""HA ingress request boundary; no real Home Assistant or network traffic."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from reader.app import create_app
from reader.security import HA_SUPERVISOR_IP

PREFIX="/api/hassio_ingress/synthetic_token-123"
HOST="ha.example.test:8443"
HEADERS={"host":HOST,"x-hass-source":"core.ingress","x-forwarded-host":HOST,
         "x-forwarded-proto":"https","x-forwarded-prefix":PREFIX,"x-ingress-path":PREFIX}
MUTATION={**HEADERS,"origin":"https://"+HOST,"sec-fetch-site":"same-origin","x-wmr-intent":"same-origin"}

class IngressTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/"db.sqlite3"

    def client(self,peer=HA_SUPERVISOR_IP,mode="haos"):
        with patch.dict("os.environ",{"WMR_DEPLOYMENT":mode},clear=False):
            app=create_app(self.db,start_scheduler=False)
        return TestClient(app,base_url="http://localhost",client=(peer,12345))

    def test_authenticated_peer_and_prefix_assets_json_and_mutation(self):
        with self.client() as c:
            for path in ("/","/app.js","/styles.css","/attempt-evidence.mjs","/reading-chart.mjs","/ui-icons.mjs","/api/v1/meters","/api/v1/recognition-engine","/api/v1/home-assistant"):
                r=c.get(path,headers=HEADERS);self.assertEqual(r.status_code,200,r.text[:200])
                self.assertIn("frame-ancestors 'self'",r.headers["content-security-policy"])
                self.assertEqual(r.headers["cache-control"],"no-store")
                self.assertNotIn("access-control-allow-origin",r.headers)
            result=c.post("/api/v1/meters",json={"name":"Synthetic ingress meter","baseline_m3":"0"},headers=MUTATION)
            self.assertEqual(result.status_code,201,result.text)
            schedule=c.get("/api/v1/meters/"+result.json()["id"]+"/reading",headers=HEADERS)
            self.assertEqual(schedule.status_code,200,schedule.text)
            self.assertEqual(schedule.json()["schedule"],{"state":"paused","next_attempt_at_ms":None,"next_attempt_in_ms":None})
            evidence="/api/v1/meters/"+result.json()["id"]+"/attempts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/digit-evidence"
            unavailable=c.get(evidence,headers=HEADERS)
            self.assertEqual(unavailable.status_code,404)
            self.assertEqual(unavailable.headers["cache-control"],"no-store")
            self.assertEqual(c.get(evidence,headers={**HEADERS,"sec-fetch-site":"cross-site"}).status_code,403)
            self.assertEqual(c.get(evidence+"/0/sheet",headers=HEADERS).status_code,404)
            r=c.patch("/api/v1/home-assistant",json={"expected_revision":0,"url":"mqtt://192.168.10.2"},headers=MUTATION)
            self.assertEqual(r.status_code,200,r.text)
            self.assertFalse(r.json()["enabled"])
            # Legacy single header is safe from Core and remains supported.
            legacy=dict(HEADERS);legacy.pop("x-forwarded-prefix")
            self.assertEqual(c.get("/api/v1/meters",headers=legacy).status_code,200)
            modern=dict(HEADERS);modern.pop("x-ingress-path")
            self.assertEqual(c.get("/api/v1/meters",headers=modern).status_code,200)

    def test_no_direct_lan_loopback_or_forwarded_peer_spoof(self):
        for peer in ("172.30.32.3","127.0.0.1","192.168.10.5","::ffff:172.30.32.2"):
            with self.subTest(peer=peer),self.client(peer) as c:
                for path in ("/","/healthz","/api/v1/meters","/api/v1/home-assistant"):
                    r=c.get(path,headers={**HEADERS,"x-forwarded-for":HA_SUPERVISOR_IP})
                    self.assertEqual(r.status_code,403)
                r=c.post("/api/v1/meters",json={"name":"spoof"},headers=MUTATION)
                self.assertEqual(r.status_code,403)

    def test_malformed_header_prefix_and_authority_fail_closed(self):
        cases=[({"x-hass-source":"direct"},403),({"x-forwarded-prefix":PREFIX+"/"},400),
               ({"x-forwarded-prefix":"//evil.test","x-ingress-path":"//evil.test"},400),
               ({"x-forwarded-prefix":"/api/hassio_ingress/abc/../x","x-ingress-path":"/api/hassio_ingress/abc/../x"},400),
               ({"x-forwarded-prefix":"/api/hassio_ingress/abc%2F","x-ingress-path":"/api/hassio_ingress/abc%2F"},400),
               ({"host":"ha..test","x-forwarded-host":"ha..test"},400),
               ({"host":"ha.example.test@evil.test"},400),({"x-forwarded-host":"evil.test"},400),
               ({"x-forwarded-proto":"https,http"},400)]
        with self.client() as c:
            for changes,status in cases:
                with self.subTest(changes=changes):
                    self.assertEqual(c.get("/api/v1/meters",headers={**HEADERS,**changes}).status_code,status)
            for missing in ("x-hass-source","x-forwarded-host","x-forwarded-proto"):
                h=dict(HEADERS);h.pop(missing)
                self.assertIn(c.get("/api/v1/meters",headers=h).status_code,(400,403))
            for duplicate in ("host","x-forwarded-prefix","x-forwarded-proto","x-ingress-path"):
                h=list(HEADERS.items())+[(duplicate,HEADERS[duplicate])]
                self.assertEqual(c.get("/api/v1/meters",headers=h).status_code,400)
            self.assertEqual(c.get(PREFIX+"/api/v1/meters",headers=HEADERS).status_code,400)
            self.assertEqual(c.get("/api/v1/meters/",headers=HEADERS,follow_redirects=False).status_code,404)

    def test_mutation_requires_matching_origin_intent_and_same_origin_site(self):
        with self.client() as c:
            for changes in ({"origin":"https://evil.test"},{"origin":"http://"+HOST},{"origin":"null"},
                           {"sec-fetch-site":"same-site"},{"sec-fetch-site":"cross-site"},
                           {"x-wmr-intent":"wrong"}):
                r=c.post("/api/v1/meters",json={"name":"bad"},headers={**MUTATION,**changes})
                self.assertEqual(r.status_code,403,r.text)
            for missing in ("origin","x-wmr-intent"):
                h=dict(MUTATION);h.pop(missing)
                r=c.post("/api/v1/meters",json={"name":"bad"},headers=h)
                self.assertEqual(r.status_code,403,r.text)
            r=c.post("/api/v1/meters",json={"name":"bad"},headers=list(MUTATION.items())+[("origin",MUTATION["origin"])])
            self.assertEqual(r.status_code,403)
            self.assertEqual(c.get("/api/v1/meters",headers={**HEADERS,"sec-fetch-site":"cross-site"}).status_code,403)
            self.assertNotIn("bad",c.get("/api/v1/meters",headers=HEADERS).text)

    def test_standalone_keeps_existing_policy_and_frame_denial(self):
        with self.client("192.168.10.5","standalone") as c:
            self.assertEqual(c.get("/api/v1/meters",headers=HEADERS).status_code,400)
            result=c.get("/");self.assertEqual(result.status_code,200)
            self.assertIn("frame-ancestors 'none'",result.headers["content-security-policy"])
            self.assertEqual(c.post("/api/v1/meters",json={"name":"standalone","baseline_m3":"0"}).status_code,201)
            self.assertEqual(c.post("/api/v1/meters",json={"name":"bad"},headers={"origin":"http://evil.test"}).status_code,403)
