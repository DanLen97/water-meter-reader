import base64
import hashlib
import io
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from reader.app import create_app


def jpeg(width=32, height=24, orientation=None):
    data = io.BytesIO()
    picture=Image.new("RGB",(width,height),(32,90,150))
    if orientation is not None:
        exif=Image.Exif()
        exif[274]=orientation
        picture.save(data,"JPEG",exif=exif)
    else:
        picture.save(data,"JPEG")
    return data.getvalue()


class CameraApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "reader.sqlite3"

    def client(self, **kwargs):
        return TestClient(create_app(self.database, **kwargs), base_url="http://localhost")

    def add_source(self, client, url="http://192.168.1.115/snapshot", **kwargs):
        response = client.post("/api/v1/sources", json={"name":"Demo camera", "url":url, **kwargs})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_multiple_sources_credentials_selection_and_restart(self):
        with self.client() as client:
            self.assertEqual(client.get("/api/v1/sources").json(), {"sources":[]})
            a = self.add_source(client, username="camera-user", password="camera-secret")
            b = self.add_source(client, "https://10.2.3.4:8443/frame")
            self.assertEqual(a, {"id": a["id"], "name":"Demo camera",
                                 "url":"http://192.168.1.115/snapshot", "has_credentials":True,"revision":0})
            self.assertFalse(b["has_credentials"])
            self.assertNotEqual(a["id"], b["id"])
            self.assertEqual(client.get(f"/api/v1/sources/{a['id']}").json(), a)
            meter = client.get("/api/v1/meters").json()["meters"][0]
            self.assertIsNone(meter["source_id"])
            path = f"/api/v1/meters/{meter['id']}"
            self.assertEqual(client.patch(path, json={"source_id":a["id"]}).json()["source_id"], a["id"])
            self.assertEqual(client.patch(path, json={"source_id":"00000000-0000-4000-8000-000000000099"}).status_code, 422)
            self.assertEqual(client.patch(f"/api/v1/sources/{a['id']}", json={"name":"Tank camera"}).json()["has_credentials"], True)
        with self.client() as client:
            records = client.get("/api/v1/sources").json()["sources"]
            self.assertEqual(records, [{**a,"name":"Tank camera","revision":1}, b])
            self.assertEqual(client.get(path).json()["source_id"], a["id"])
            created=client.post("/api/v1/meters",json={"name":"Linked","baseline_m3":None,"source_id":b["id"]})
            self.assertEqual(created.status_code,201)
            self.assertEqual(created.json()["source_id"],b["id"])
            self.assertEqual(client.patch(path, json={"source_id":None}).json()["source_id"], None)
            self.assertEqual(client.patch(f"/api/v1/sources/{a['id']}", json={"username":None,"password":None}).json()["has_credentials"], False)
            self.assertNotIn("camera-secret", client.get("/api/v1/sources").text)

    def test_invalid_urls_and_credentials_do_not_change_source(self):
        with self.client() as client:
            row = self.add_source(client, username="u", password="p")
            path = f"/api/v1/sources/{row['id']}"
            for url in (
                "file:///etc/passwd", "ftp://192.168.1.1/snapshot", "http://127.0.0.1/",
                "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://8.8.8.8/",
                "http://camera.local/", "http://2130706433/", "http://0177.0.0.1/",
                "http://192.168.1.115@8.8.8.8/", "http://secret:token@192.168.1.115/",
                "http://192.168.1.115/?token=secret", "http://192.168.1.115/#secret",
                "http://192.168.1.115:0/", "http://192.168.1.115:99999/",
                "http://192.168.1.115//\u0009x", "http://192.168.1.115/invalid%xx",
                "http://192.168.1.115/a" + "x"*1024, "http://192.168.1.115/a%0d",
                "http://192.168.1.115/a%5c",
            ):
                with self.subTest(url=url):
                    response = client.patch(path, json={"url":url})
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertNotIn("token=secret", response.text)
            for data in ({"username":"new"}, {"password":"new"}, {"username":None,"password":"x"},
                         {"username":"bad:colon","password":"x"}, {"username":"a","password":"\u0000"}):
                self.assertEqual(client.patch(path, json=data).status_code, 422)
            self.assertEqual(client.patch(path, json={"url":"https://192.168.1.115/snapshot"}).status_code, 422)
            self.assertEqual(client.patch(path, json={"url":"http://192.168.1.116/snapshot"}).status_code, 422)
            self.assertEqual(client.patch(path, json={"url":"http://192.168.1.115:8080/snapshot"}).status_code, 422)
            self.assertEqual(client.get(path).json(), row)
            self.assertEqual(client.patch(path, json={"url":"http://192.168.1.115/new"}).status_code, 200)
            result=client.patch(path,json={"url":"https://[fd00::7]:8443/image","username":None,"password":None})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["url"],"https://[fd00::7]:8443/image")
            self.assertFalse(result.json()["has_credentials"])

    def test_previous_demo_database_upgrade_retains_identity(self):
        import sqlite3
        previous = sqlite3.connect(self.database)
        try:
            previous.execute("CREATE TABLE meters (id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, baseline_ml INTEGER)")
            previous.execute("INSERT INTO meters VALUES (?,?,?)", ("9a000000-0000-4000-8000-000000000001","Previous demo",1234567))
            previous.execute("PRAGMA user_version=1")
            previous.commit()
        finally:
            previous.close()
        with self.client() as client:
            self.assertEqual(client.get("/api/v1/meters").json(), {"meters":[{
                "id":"9a000000-0000-4000-8000-000000000001", "name":"Previous demo",
                "baseline_m3":"1.234567", "mode":"demo", "source_id":None, "acquisition_enabled":False
            }]})
            self.assertEqual(client.get("/api/v1/sources").json(), {"sources":[]})

    def start_fixture(self):
        image = jpeg()
        calls = []
        arrived = threading.Event()
        release = threading.Event()
        arrived_count = 0
        count_lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, body, *, status=200, content_type="image/jpeg", headers=None, length=True):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                if length:
                    self.send_header("Content-Length", str(len(body)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def do_GET(self):
                nonlocal arrived_count
                calls.append((self.path, self.headers.get("Authorization")))
                if self.path == "/auth" and self.headers.get("Authorization") != "Basic " + base64.b64encode(b"camera-user:camera-secret").decode():
                    return self.reply(b"private credential detail",status=401,content_type="text/plain")
                if self.path == "/redirect":
                    return self.reply(b"",status=302,headers={"Location":"/redirect-target"})
                if self.path == "/slow":
                    time.sleep(4.5)
                if self.path == "/trickle":
                    self.send_response(200)
                    self.send_header("Content-Type","image/jpeg")
                    self.send_header("Content-Length",str(len(image)))
                    self.end_headers()
                    try:
                        for start in range(0,len(image),32):
                            self.wfile.write(image[start:start+32])
                            self.wfile.flush()
                            time.sleep(.25)
                    except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                        pass
                    return
                if self.path == "/block":
                    with count_lock:
                        arrived_count += 1
                        if arrived_count >= 2:
                            arrived.set()
                    release.wait(5)
                if self.path == "/text":
                    return self.reply(image,content_type="text/html")
                if self.path == "/invalid":
                    return self.reply(b"\xff\xd8garbage\xff\xd9")
                if self.path == "/truncated":
                    return self.reply(image[:-20])
                if self.path == "/oversize":
                    return self.reply(b"x" * (5*1024*1024+1), length=False)
                if self.path == "/declared-oversize":
                    return self.reply(b"x",headers={"Content-Length":str(5*1024*1024+1)},length=False)
                if self.path == "/disconnect":
                    import socket
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if self.path == "/exif":
                    return self.reply(jpeg(64,48,6))
                if self.path == "/dimensions":
                    return self.reply(jpeg(4097, 1))
                if self.path == "/pixels":
                    return self.reply(jpeg(3000, 2000))
                if self.path == "/encoded":
                    return self.reply(image,headers={"Content-Encoding":"gzip"})
                if self.path == "/failure":
                    return self.reply(b"private response content",status=500,content_type="text/plain")
                return self.reply(image)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        return f"http://127.0.0.1:{server.server_port}", image, calls, arrived, release

    def test_controlled_http_capture_is_raw_auth_bound_and_never_redirects(self):
        from reader.camera import CameraPolicy
        origin, image, calls, _, _ = self.start_fixture()
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True)) as client:
            source = self.add_source(client, origin+"/auth", username="camera-user", password="camera-secret")
            url = f"/api/v1/sources/{source['id']}"
            response = client.post(url+"/capture",json={})
            self.assertEqual(response.status_code,200,response.text[:100] if response.status_code!=200 else "")
            self.assertEqual(response.headers["content-type"],"image/jpeg")
            self.assertEqual(response.headers["cross-origin-resource-policy"],"same-origin")
            self.assertEqual(response.content,image)
            meter_id=client.get("/api/v1/meters").json()["meters"][0]["id"]
            self.assertEqual(client.get(f"/api/v1/meters/{meter_id}/reference").status_code,404)
            self.assertEqual(calls, [("/auth","Basic " + base64.b64encode(b"camera-user:camera-secret").decode())])
            self.assertEqual(client.patch(url,json={"url":origin+"/redirect"}).status_code,200)
            result=client.post(url+"/capture",json={})
            self.assertEqual(result.status_code,502)
            self.assertEqual(result.json()["code"],"camera_redirect")
            self.assertNotIn("/redirect-target",str(calls))
            self.assertEqual(client.patch(url,json={"url":origin+"/auth","username":"u","password":"wrong"}).status_code,200)
            result=client.post(url+"/capture",json={})
            self.assertEqual((result.status_code,result.json()["code"]),(502,"camera_auth"))
            self.assertNotIn("private credential detail",result.text)
            self.assertNotIn(origin,result.text)
            self.assertNotIn("wrong",client.get(url).text)
            self.assertEqual(client.patch(url,json={"username":None,"password":None,"url":origin+"/ok"}).status_code,200)
            self.assertEqual(client.post(url+"/capture",json={}).content,image)
            self.assertEqual(calls[-1],("/ok",None))
            self.assertEqual(client.post(url+"/capture",json={},headers={"Origin":"http://evil.example"}).status_code,403)
            self.assertEqual(client.post(url+"/capture",data={}).status_code,415)

    def test_bad_camera_images_failures_and_timeout_are_redacted(self):
        from reader.camera import CameraPolicy
        origin, image, calls, _, _ = self.start_fixture()
        # Normal response tests should not depend on subsecond HTTP client startup.
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True), camera_timeout_seconds=3) as client:
            source = self.add_source(client, origin+"/ok")
            path = f"/api/v1/sources/{source['id']}"
            for endpoint, code, status in (
                ("/text","image_type",502), ("/invalid","image_invalid",502),
                ("/truncated","image_invalid",502), ("/oversize","image_size",502),
                ("/declared-oversize","image_size",502), ("/disconnect","camera_connection",502),
                ("/dimensions","image_dimensions",502), ("/pixels","image_dimensions",502),
                ("/encoded","image_type",502), ("/failure","camera_http",502),
            ):
                with self.subTest(endpoint=endpoint):
                    self.assertEqual(client.patch(path,json={"url":origin+endpoint}).status_code,200)
                    response=client.post(path+"/capture",json={})
                    self.assertEqual(response.status_code,status,response.text)
                    self.assertEqual(response.json()["code"],code)
                    self.assertNotIn(origin,response.text)
                    self.assertNotIn("private response content",response.text)
        # Separate intentional deadline failures from ordinary response parsing.
        # Both endpoints deliberately take longer than the three-second total
        # capture deadline, and the fixture must actually receive each request.
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True),camera_timeout_seconds=3) as client:
            for endpoint in ("/slow","/trickle"):
                with self.subTest(endpoint=endpoint):
                    self.assertEqual(client.patch(path,json={"url":origin+endpoint}).status_code,200)
                    response=client.post(path+"/capture",json={})
                    self.assertEqual((response.status_code,response.json()["code"]),(504,"camera_timeout"))
                    self.assertTrue(any(received==endpoint for received,_ in calls))
                    self.assertNotIn(origin,response.text)
                    self.assertNotIn("private response content",response.text)
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True),camera_timeout_seconds=3) as client:
            self.assertEqual(client.patch(path,json={"url":origin+"/ok"}).status_code,200)
            self.assertEqual(client.post(path+"/capture",json={}).content,image)
            self.assertEqual(client.get("/api/v1/meters").json()["meters"][0]["baseline_m3"],"12.345678")
        with self.client() as client:
            # A test fixture persisted URL is never reachable in production.
            response=client.post(path+"/capture",json={})
            self.assertEqual((response.status_code,response.json()["code"]),(422,"invalid_source"))

    def test_capture_is_bounded_and_other_configuration_remains_responsive(self):
        from concurrent.futures import ThreadPoolExecutor
        from reader.camera import CameraPolicy
        origin, image, _, arrived, release = self.start_fixture()
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True)) as client:
            first=self.add_source(client,origin+"/block")
            second=self.add_source(client,origin+"/block")
            third=self.add_source(client,origin+"/ok")
            def capture(source):
                return client.post(f"/api/v1/sources/{source['id']}/capture",json={})
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures=[executor.submit(capture,first),executor.submit(capture,second)]
                try:
                    self.assertTrue(arrived.wait(3))
                    listing=client.get("/api/v1/meters")
                    self.assertEqual(listing.status_code,200)
                    meter_id=listing.json()["meters"][0]["id"]
                    config_path=f"/api/v1/meters/{meter_id}/configuration"
                    revision=client.get(config_path).json()["revision"]
                    self.assertEqual(client.patch(config_path,json={"expected_revision":revision,
                        "step":"source","name":"Edited during camera capture"}).status_code,200)
                    busy=capture(third)
                    self.assertEqual((busy.status_code,busy.json()["code"]),(429,"camera_busy"))
                finally:
                    release.set()
                for future in futures:
                    self.assertEqual(future.result(timeout=3).content,image)
            self.assertEqual(capture(third).content,image)

    def test_demo_reference_upload_is_independent_raw_and_durable(self):
        image=jpeg(64,48)
        digest=hashlib.sha256(image).hexdigest()
        headers={"Content-Type":"image/jpeg","X-WMR-Upload":"1","Origin":"http://localhost"}
        with self.client() as client:
            source=self.add_source(client)
            meter=client.get("/api/v1/meters").json()["meters"][0]
            other=client.post("/api/v1/meters",json={"name":"Other demo","baseline_m3":None}).json()
            path=f"/api/v1/meters/{meter['id']}"
            self.assertEqual(client.patch(path,json={"source_id":source["id"]}).status_code,200)
            self.assertEqual(client.get(path+"/reference").status_code,404)
            self.assertEqual(client.post(path+"/reference",content=image,headers={**headers,"X-WMR-Upload":"0"}).status_code,403)
            self.assertEqual(client.post(path+"/reference",content=image,headers={**headers,"Origin":"http://evil.example"}).status_code,403)
            response=client.post(path+"/reference",content=image,headers=headers)
            self.assertEqual(response.status_code,204)
            self.assertEqual(response.headers["etag"],f'"{digest}"')
            self.assertEqual(response.headers["x-wmr-image-width"],"64")
            self.assertEqual(response.headers["x-wmr-image-height"],"48")
            result=client.get(path+"/reference")
            self.assertEqual(result.content,image)
            self.assertEqual(result.headers["content-type"],"image/jpeg")
            self.assertEqual(result.headers["cross-origin-resource-policy"],"same-origin")
            self.assertEqual(client.get(f"/api/v1/meters/{other['id']}/reference").status_code,404)
            bad=client.post(path+"/reference",content=b"not a jpeg",headers=headers)
            self.assertEqual((bad.status_code,bad.json()["code"]),(422,"image_invalid"))
            self.assertEqual(client.post(path+"/reference",content=image,headers={**headers,"Content-Type":"image/png"}).status_code,415)
            self.assertEqual(client.post(path+"/reference",content=b"x"*(5*1024*1024+1),headers=headers).status_code,413)
            self.assertEqual(client.get(path+"/reference").content,image)
        with self.client() as client:
            result=client.get(path+"/reference")
            self.assertEqual(result.headers["etag"],f'"{digest}"')
            self.assertEqual(result.content,image)
            self.assertEqual(client.get(path).json()["source_id"],source["id"])
            self.assertEqual(client.get(path).json()["baseline_m3"],"12.345678")
            replacement=jpeg(32,32)
            self.assertEqual(client.post(path+"/reference",content=replacement,headers=headers).status_code,204)
            result=client.get(path+"/reference")
            self.assertEqual(result.content,replacement)
            self.assertNotEqual(result.headers["etag"],f'"{digest}"')

    def test_exif_orientation_dimensions_are_upright_and_raw_unchanged(self):
        from reader.camera import CameraPolicy
        origin, _, _, _, _ = self.start_fixture()
        raw=jpeg(64,48,6)
        digest=hashlib.sha256(raw).hexdigest()
        headers={"Content-Type":"image/jpeg","X-WMR-Upload":"1"}
        with self.client(camera_policy=CameraPolicy(allow_loopback_for_tests=True)) as client:
            source=self.add_source(client,origin+"/exif")
            response=client.post(f"/api/v1/sources/{source['id']}/capture",json={})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.content,raw)
            self.assertEqual(response.headers["etag"],f'"{digest}"')
            self.assertEqual((response.headers["x-wmr-image-width"],response.headers["x-wmr-image-height"]),("48","64"))
            meter=client.get("/api/v1/meters").json()["meters"][0]
            path=f"/api/v1/meters/{meter['id']}/reference"
            response=client.post(path,content=raw,headers=headers)
            self.assertEqual(response.status_code,204)
            self.assertEqual((response.headers["x-wmr-image-width"],response.headers["x-wmr-image-height"]),("48","64"))
        with self.client() as client:
            result=client.get(path)
            self.assertEqual(result.content,raw)
            self.assertEqual(result.headers["etag"],f'"{digest}"')
            self.assertEqual((result.headers["x-wmr-image-width"],result.headers["x-wmr-image-height"]),("48","64"))

    def test_image_slots_remain_held_until_actual_asgi_send_or_cancel(self):
        import asyncio
        from reader.camera import CameraPolicy
        origin, image, _, _, _=self.start_fixture()
        app=create_app(self.database,camera_policy=CameraPolicy(allow_loopback_for_tests=True),
                       image_send_timeout_seconds=.5)
        with TestClient(app,base_url="http://localhost") as client:
            source=self.add_source(client,origin+"/ok")
            meter=client.get("/api/v1/meters").json()["meters"][0]
            reference=f"/api/v1/meters/{meter['id']}/reference"
            capture=f"/api/v1/sources/{source['id']}/capture"
            self.assertEqual(client.post(reference,content=image,headers={"Content-Type":"image/jpeg","X-WMR-Upload":"1"}).status_code,204)

        async def exercise():
            started=[asyncio.Event(),asyncio.Event()]
            permit=asyncio.Event()
            async def request(path,method="GET",index=None):
                body=b"{}" if method=="POST" else b""
                headers=[(b"host",b"localhost")]
                if body:
                    headers.extend([(b"content-type",b"application/json"),(b"content-length",b"2")])
                scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.4"},
                       "http_version":"1.1","method":method,"scheme":"http",
                       "path":path,"raw_path":path.encode(),"query_string":b"",
                       "headers":headers,"client":("127.0.0.1",12345),"server":("localhost",80),
                       "root_path":""}
                request_pending=True
                messages=[]
                async def receive():
                    nonlocal request_pending
                    if request_pending:
                        request_pending=False
                        return {"type":"http.request","body":body,"more_body":False}
                    await asyncio.Event().wait()
                async def send(message):
                    if index is not None and message["type"]=="http.response.body" and message.get("body"):
                        started[index].set()
                        await permit.wait()
                    messages.append(message)
                await app(scope,receive,send)
                return next(m["status"] for m in messages if m["type"]=="http.response.start")

            # Wait for the slower actual camera response before starting the
            # reference send lease; both must be blocked before its deadline.
            tasks=[asyncio.create_task(request(capture,"POST",index=1))]
            try:
                await asyncio.wait_for(started[1].wait(),3)
                tasks.insert(0,asyncio.create_task(request(reference,index=0)))
                await asyncio.wait_for(started[0].wait(),1)
                # The real outer send is now blocked for both image responses,
                # not merely their internal Response objects.
                self.assertEqual(await asyncio.wait_for(request(reference),2),429)
                tasks[0].cancel()
                try:
                    await asyncio.wait_for(tasks[0],2)
                except asyncio.CancelledError:
                    pass
                self.assertEqual(await asyncio.wait_for(request(reference),2),200)
            finally:
                permit.set()
                await asyncio.gather(*tasks,return_exceptions=True)
            self.assertEqual(await asyncio.wait_for(request(reference),2),200)
            # If a blocked reader never disconnects, the production send
            # deadline must still terminate it and restore the lease.
            permit.clear()
            started[0].clear()
            task=asyncio.create_task(request(reference,index=0))
            try:
                await asyncio.wait_for(started[0].wait(),1)
                before=time.monotonic()
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(task,2)
                self.assertLess(time.monotonic()-before,1.5)
            finally:
                permit.set()
                await asyncio.gather(task,return_exceptions=True)
            self.assertEqual(await asyncio.wait_for(request(reference),2),200)
        asyncio.run(exercise())
