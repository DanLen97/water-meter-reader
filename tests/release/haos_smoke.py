"""Synthetic staged HA app image smoke. No host ports, registry push or real HA.

Uses the staged local-app build exactly as Supervisor would, with a disposable
internal Docker network and private volume. Only resources this run successfully
created are removed. A real HA Supervisor installation is a separate check.
"""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.stage_haos_app import stage
from tools.version import current_version

HTTP_FIXTURE=r'''
import base64,io,json,sys,urllib.request,urllib.error
from PIL import Image,ImageDraw
mode=sys.argv[1]
base="http://172.30.32.3:8080"
prefix="/api/hassio_ingress/synthetic-ci-token"
headers={"Host":"ha.test:8443","X-Hass-Source":"core.ingress","X-Forwarded-Host":"ha.test:8443",
         "X-Forwarded-Proto":"https","X-Forwarded-Prefix":prefix,"X-Ingress-Path":prefix,
         "Origin":"https://ha.test:8443","X-WMR-Intent":"same-origin","Sec-Fetch-Site":"same-origin",
         "Content-Type":"application/json"}
def request(path,*,data=None,changes=None):
    h={**headers,**(changes or {})}
    payload=json.dumps(data).encode() if data is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(base+path,data=payload,headers=h),timeout=15) as result:
            return result.status,result.read(),result.headers
    except urllib.error.HTTPError as error:
        return error.code,error.read(),error.headers

def as_json(path,*,data=None,status=200):
    code,body,h=request(path,data=data)
    assert code==status,(path,code,body[:200])
    assert h.get("Cache-Control")=="no-store" and h.get("Access-Control-Allow-Origin") is None
    return json.loads(body)

if mode=="direct":
    assert request("/",changes={"X-Forwarded-For":"172.30.32.2"})[0]==403
    assert request("/healthz",changes={"X-Forwarded-For":"172.30.32.2"})[0]==403
    assert request("/api/v1/meters",changes={"X-Forwarded-For":"172.30.32.2"})[0]==403
    assert request("/api/v1/meters",data={"name":"spoof","baseline_m3":"0"},
                   changes={"X-Forwarded-For":"172.30.32.2"})[0]==403
    print("Non-Supervisor peer denied even with forged ingress metadata")
    sys.exit(0)

assert mode in ("create","restart")
for path in ("/","/app.js","/styles.css","/calibration-geometry.mjs",
             "/recognition-diagnostic.mjs","/reading-history.mjs","/attempt-evidence.mjs","/reading-chart.mjs","/ui-icons.mjs","/healthz"):
    code,body,h=request(path)
    assert code==200,(path,code)
    assert "frame-ancestors 'self'" in h["Content-Security-Policy"]
assert as_json("/api/v1/recognition-engine")=={
    "phase":{"available":False,"model_id":None,"diagnostic_only":True},
    "stock":{"available":True,"diagnostic_only":True}}
assert as_json("/api/v1/home-assistant")["enabled"] is False
if mode=="restart":
    meter=next(m for m in as_json("/api/v1/meters")["meters"] if m["name"]=="Synthetic HA CI meter")
    config=as_json("/api/v1/meters/"+meter["id"]+"/configuration")
    assert config["calibration_status"]=="confirmed" and config["reference"] is not None
    assert as_json("/api/v1/meters/"+meter["id"]+"/reading")["last_accepted"] is None
    print("Confirmed synthetic configuration persisted after restart")
    sys.exit(0)

assert request("/api/v1/meters",data={"name":"bad","baseline_m3":"0"},changes={"Origin":"https://evil.test"})[0]==403
assert request("/api/v1/meters",data={"name":"bad","baseline_m3":"0"},changes={"X-WMR-Intent":"wrong"})[0]==403
assert request("/api/v1/meters",changes={"X-Forwarded-Prefix":"/api/hassio_ingress/abc/../x"})[0]==400
image=Image.new("RGB",(200,120),"white")
ImageDraw.Draw(image).line([(27,35),(44,35),(33,60)],fill="black",width=5)
out=io.BytesIO();image.save(out,"JPEG",quality=95)
config=as_json("/api/v1/meters/setup",status=201,data={
    "name":"Synthetic HA CI meter","source_id":None,"source_revision":None,
    "reference_jpeg_base64":base64.b64encode(out.getvalue()).decode(),
    "orientation":{"quarter_turns":0,"fine_millidegrees":0},
    "digits":[{"id":"digit-one","rect":{"x":100000,"y":200000,"width":160000,"height":400000},"exponent":0}],
    "dials":[],"operation":{"interval_seconds":300,"frames_per_attempt":3,"retry_count":0,
    "max_rate_m3_per_hour":"1","baseline_m3":"0","ha_included":False},
    "confirm_calibration":True,"confirm_baseline":True})
result=as_json("/api/v1/meters/"+config["id"]+"/configuration/test-recognition",data={
    "expected_revision":config["revision"],"reference_digest":config["reference"]["digest"],"engine":"phase"})
assert result["diagnostic_only"] is True and result["model_id"] is None
assert result["regions"][0]["reason"]=="phase_engine_unavailable"
assert result["regions"][0]["candidate"] is None and result["regions"][0]["raw_candidate"] is None
print("Synthetic Supervisor ingress and no-model diagnostic verified")
'''

PROCESS_FIXTURE=r'''
from pathlib import Path
import os,stat
assert not os.path.exists("/opt/wmr-model-package"),"Unexpected model mount"
assert os.stat("/data").st_uid==10001 and stat.S_IMODE(os.stat("/data").st_mode)==0o700
assert os.stat("/data/reader.sqlite3").st_uid==10001 and stat.S_IMODE(os.stat("/data/reader.sqlite3").st_mode)==0o600
matches=[]
for path in Path("/proc").glob("[0-9]*/cmdline"):
    try:
        if b"\x00-m\x00uvicorn\x00reader.app:app\x00" not in path.read_bytes():continue
        status=dict(line.split(":",1) for line in (path.parent/"status").read_text().splitlines() if ":" in line)
    except (OSError,ValueError):continue
    matches.append(status)
assert len(matches)==1,"Expected a single application process"
process=matches[0]
assert process["Uid"].split()==["10001"]*4 and process["Gid"].split()==["10001"]*4
assert int(process["CapEff"].strip(),16)==0 and process["NoNewPrivs"].strip()=="1"
print("Reader process is non-root, zero effective capabilities and no privilege gain")
'''


def docker(*args,code=None,capture=False,check=True,timeout=120):
    result=subprocess.run(["docker",*args],input=code,text=True,
                          stdout=subprocess.PIPE if capture else None,
                          check=check,timeout=timeout)
    return result.stdout.strip() if capture else result.returncode


def wait_healthy(container):
    deadline=time.monotonic()+90
    while time.monotonic()<deadline:
        state=json.loads(docker("inspect","--format","{{json .State}}",container,capture=True))
        if not state["Running"]:raise RuntimeError("Staged HA app stopped")
        if state.get("Health",{}).get("Status")=="healthy":return
        time.sleep(1)
    raise TimeoutError("Staged HA app did not become healthy")


def main():
    unique="wmr-haos-ci-"+uuid.uuid4().hex[:12]
    image=unique+":local";network=unique+"-net";volume=unique+"-data";container=unique+"-app"
    built=net_created=vol_created=started=False
    try:
        with tempfile.TemporaryDirectory(prefix="wmr-haos-stage-") as temp:
            destination=stage(Path(temp)/"water_meter_reader")
            docker("build","--build-arg","BUILD_ARCH=amd64","--build-arg",f"BUILD_VERSION={current_version(ROOT)}",
                   "-t",image,str(destination),timeout=900)
            built=True
        docker("network","create","--internal","--subnet","172.30.32.0/29","--gateway","172.30.32.1",network)
        net_created=True
        docker("volume","create",volume);vol_created=True
        docker("run","-d","--name",container,"--init","--network",network,"--ip","172.30.32.3",
               "--read-only","--cap-drop","ALL","--cap-add","CHOWN","--cap-add","SETUID",
               "--cap-add","SETGID","--cap-add","DAC_OVERRIDE","--cap-add","FOWNER",
               "--security-opt","no-new-privileges:true","--memory","512m","--pids-limit","128",
               "--mount",f"source={volume},target=/data",image)
        started=True
        wait_healthy(container)
        info=json.loads(docker("inspect",container,capture=True))[0]
        labels=info["Config"]["Labels"]
        assert labels["org.opencontainers.image.version"]==labels["io.hass.version"]==current_version(ROOT)
        health=info["Config"]["Healthcheck"]
        assert health["Interval"]==10_000_000_000 and health["Timeout"]==8_000_000_000
        assert health["StartPeriod"]==90_000_000_000 and health["Retries"]==3
        assert "timeout=5" in health["Test"][-1]
        assert info["HostConfig"]["ReadonlyRootfs"] and not info["HostConfig"]["Privileged"]
        assert not any(info["NetworkSettings"]["Ports"].values()),"Unexpected published host port"
        assert json.loads(docker("network","inspect",network,capture=True))[0]["Internal"]
        docker("exec",container,"python","-c",PROCESS_FIXTURE)
        for mode,peer in (("create","172.30.32.2"),("direct","172.30.32.4"),("restart","172.30.32.2")):
            if mode=="restart":
                docker("restart",container)
                wait_healthy(container)
            docker("run","--rm","-i","--network",network,"--ip",peer,"--read-only","--cap-drop","ALL",
                   "--security-opt","no-new-privileges:true","--entrypoint","python",image,"-",mode,
                   code=HTTP_FIXTURE)
        print("Staged HA app synthetic image smoke passed (no real HA Supervisor tested)")
    except Exception:
        if started:docker("logs",container,check=False)
        raise
    finally:
        if started:docker("rm","-f",container,check=False)
        if vol_created:docker("volume","rm",volume,check=False)
        if net_created:docker("network","rm",network,check=False)
        if built:docker("image","rm",image,check=False)


if __name__=="__main__":
    main()
