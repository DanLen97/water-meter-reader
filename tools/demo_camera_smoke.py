"""Disposable Compose demo smoke: actual Reader HTTP source, setup and attempt.

Run inside an isolated Reader container with an empty database and no model.
This deliberately proves rejection/nonpublication, not recognition accuracy.
"""
import argparse
import base64
import hashlib
import ipaddress
import json
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image
from io import BytesIO

BASE = "http://127.0.0.1:8080/api/v1"
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("camera_ip",nargs="?",default="172.31.246.2")
parser.add_argument("--disposable",action="store_true",help="Confirm this is a fresh disposable Reader")
parser.add_argument("--verify-restart",action="store_true",help="Check saved synthetic result, without writes")
args=parser.parse_args()
SOURCE_IP=args.camera_ip
ip=ipaddress.IPv4Address(SOURCE_IP)
rfc1918=("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")
assert any(ip in ipaddress.ip_network(net) for net in rfc1918), "demo IP must be private"

def request(path, body=None, method=None, status=200):
    req=Request(BASE+path,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type":"application/json"} if body is not None else {},
                method=method)
    with urlopen(req, timeout=15) as result:
        assert result.status==status,(path,result.status)
        if result.headers.get_content_type()=="image/jpeg":
            raw=result.read()
            with Image.open(BytesIO(raw),formats=["JPEG"]) as image:
                image.load()
                assert image.size==(960,640),image.size
            return raw
        return json.load(result)

if request("/home-assistant")["enabled"] or request("/recognition-engine")["phase"]["available"]:
    raise SystemExit("Refuse to run on Reader with HA or recognition enabled")
sources=request("/sources")["sources"]
existing_meters=request("/meters")["meters"]
if any(m["acquisition_enabled"] for m in existing_meters):
    raise SystemExit("Reader must be idle")
if args.verify_restart:
    matching=[m for m in existing_meters if m["name"]=="Synthetic demo smoke"]
    if (len(sources)!=1 or sources[0]["name"]!="Synthetic camera smoke" or
            sources[0]["url"]!=f"http://{SOURCE_IP}:8081/snapshot.jpg" or len(matching)!=1):
        raise SystemExit("No unique disposable smoke configuration")
    meter=matching[0]["id"]
    saved=request(f"/meters/{meter}/configuration")
    state=request(f"/meters/{meter}/reading")
    assert saved["calibration_status"]=="confirmed" and not saved["operation"]["enabled"]
    assert state["last_accepted"] is None
    attempt=state["latest_attempt"]
    assert attempt["status"]=="rejected" and attempt["has_diagnostic"]
    request(f"/meters/{meter}/reference")
    request(f"/meters/{meter}/attempts/{attempt['observation_id']}/diagnostic/original")
    print("Demo restart: source, reference, rejected diagnostic and paused state persisted; no accepted reading.")
    raise SystemExit(0)
# A fresh Reader has at most its unconfigured seed. Never create a synthetic
# meter in another idle Reader merely because it has no camera sources.
seed_only=(not existing_meters or (len(existing_meters)==1 and
    existing_meters[0]["id"]=="00000000-0000-4000-8000-000000000001" and
    existing_meters[0]["name"]=="Demo meter" and existing_meters[0]["source_id"] is None))
if not args.disposable or sources or not seed_only:
    raise SystemExit("Refuse to modify a non-disposable Reader; use --disposable only on a fresh isolated project")

source=request("/sources",{"name":"Synthetic camera smoke","url":f"http://{SOURCE_IP}:8081/snapshot.jpg"},status=201)
capture=request(f"/sources/{source['id']}/capture",{})
regions=[]
for i in range(8):
    # Independently calculate exact known synthetic face regions, in the same
    # millionth-unit normalized geometry used by the setup wizard.
    x=206+69*i
    regions.append({"id":f"roller-{i}","exponent":4-i,
                    "rect":{"x":round(x*1_000_000/960),"y":362500,
                            "width":66666,"height":150000}})
config=request("/meters/setup",{
    "name":"Synthetic demo smoke","source_id":source["id"],"source_revision":source["revision"],
    "reference_jpeg_base64":base64.b64encode(capture).decode("ascii"),
    "orientation":{"quarter_turns":0,"fine_millidegrees":0},
    "digits":regions,"dials":[],
    "operation":{"interval_seconds":300,"frames_per_attempt":2,"retry_count":0,
                 "max_rate_m3_per_hour":"10","baseline_m3":"123.456","ha_included":False,
                 "enabled":False},
    "confirm_calibration":True,"confirm_baseline":True,
},status=201)
meter=config["id"]
assert request(f"/meters/{meter}/reference")==capture
assert config["calibration_status"]=="confirmed"
assert config["resolution_ml"]=="1000",config["resolution_ml"]
config=request(f"/meters/{meter}/acquisition",{"expected_revision":config["revision"],"enabled":True},
               method="PATCH")
assert config["operation"]["enabled"] is True
try:
    request(f"/meters/{meter}/reading/request-now",{"expected_revision":config["revision"]},status=202)
except HTTPError as exc:
    # A regular grid tick may win the race with this explicit request. Only
    # accept that conflict if a real attempt is already running or finished.
    if exc.code!=409:
        raise
    state=request(f"/meters/{meter}/reading")
    if state["schedule"]["state"]!="running" and state["latest_attempt"] is None:
        raise
deadline=time.monotonic()+35
while time.monotonic()<deadline:
    state=request(f"/meters/{meter}/reading")
    if state["latest_attempt"] is not None:
        break
    time.sleep(.25)
else:
    raise AssertionError("No completed synthetic scheduled attempt")
attempt=state["latest_attempt"]
assert attempt["status"]=="rejected",attempt["status"]
assert attempt["has_diagnostic"],"No retained diagnostic"
assert state["last_accepted"] is None, "Unqualified model must never publish an accepted reading"
retained=request(f"/meters/{meter}/attempts/{attempt['observation_id']}/diagnostic/original")
assert hashlib.sha256(retained).digest()!=hashlib.sha256(capture).digest(), "No distinct exposure"
assert request("/home-assistant")["enabled"] is False
latest=request(f"/meters/{meter}/configuration")
request(f"/meters/{meter}/acquisition",{"expected_revision":latest["revision"],"enabled":False},
        method="PATCH")
print("Demo smoke: real source created, actual JPEG fetched, eight rollers calibrated, "
      "scheduled diagnostic rejected without publication, acquired distinct exposure, paused.")
