"""Synthetic-only deployment preflight. Run with a local Linux Docker engine.

No existing compose project, environment file, live camera, MQTT broker,
private capture, or image from disk can be selected. JSON output contains only
aggregate diagnostics and resource counters, never image bytes/credentials.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import ipaddress
import json
import math
import os
from pathlib import Path, PurePosixPath
import socket
import statistics
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[2]
SECRET_CANARY = "synthetic-password-not-a-real-secret"


def run(args, *, cwd=None, env=None, timeout=120):
    return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def committed_context(target: Path) -> str:
    """Export only exact public Docker inputs from the selected commit."""
    def git(*args):
        return run(["git", "-C", str(ROOT), *args])
    revision = git("rev-parse", "HEAD").decode().strip()
    ignore = git("show", f"{revision}:.dockerignore")
    rules = [line.strip() for line in ignore.decode().splitlines()
             if line.strip() and not line.startswith("#")]
    if not rules or rules[0] != "**":
        raise RuntimeError("Docker context must be default-deny")
    for rule in rules[1:]:
        if not rule.startswith("!"):
            raise RuntimeError("Unexpected Docker context rule")
        name = rule[1:]
        path = PurePosixPath(name)
        if (path.is_absolute() or ".." in path.parts or not path.parts
                or any(c in name for c in "*?[]\\")):
            raise RuntimeError("Docker context may include only explicit paths")
        file = target.joinpath(*path.parts)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(git("show", f"{revision}:{name}"))
    (target / ".dockerignore").write_bytes(ignore)
    (target / "compose.yaml").write_bytes(git("show", f"{revision}:compose.yaml"))
    (target / "empty.env").write_text("")
    return revision


def docker_env(port: int) -> dict[str, str]:
    # Ignore all inherited compose/reader/remote-engine selectors and proxy
    # variables. This program is not a deployment to an existing machine.
    env = {k:v for k,v in os.environ.items()
           if not k.startswith(("COMPOSE_", "WMR_", "DOCKER_"))
           and k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}}
    env.update(WMR_BIND_ADDRESS="127.0.0.1", WMR_PORT=str(port), WMR_ALLOWED_HOSTS="")
    return env


def ephemeral_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def synthetic_panel(blank: bool = False) -> tuple[bytes, list[dict]]:
    # Deliberately generated, not captured, 1600x1200 (2MP-class). Exact
    # 120x180 crops and physical neighboring context; no hidden input labels.
    width, height = 1600, 1200
    image = Image.new("RGB", (width,height), "#d8d8d8")
    draw = ImageDraw.Draw(image)
    draw.rectangle((110,470,1490,730), fill="#f2f2f2", outline="#333333", width=5)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 122)
    regions = []
    for i, character in enumerate("70124896"):
        left, top, w, h = 160+160*i, 510, 120, 180
        draw.rectangle((left,top,left+w-1,top+h-1), fill="white")
        if not blank:
            draw.text((left+w//2,top+h//2), character, font=font, anchor="mm", fill="black")
        regions.append({"id":f"wheel-{i}","exponent":4-i,
                        "rect":{"x":left*1_000_000//width,"y":top*1_000_000//height,
                                "width":w*1_000_000//width,"height":h*1_000_000//height}})
    output = io.BytesIO()
    image.save(output,"JPEG",quality=95)
    return output.getvalue(), regions


def setup_body(jpeg: bytes, regions: list[dict], source: dict|None = None) -> dict:
    return {"name":"Synthetic qualification", "source_id":None if source is None else source["id"],
            "source_revision":None if source is None else source["revision"],
            "reference_jpeg_base64":base64.b64encode(jpeg).decode("ascii"),
            "orientation":{"quarter_turns":0,"fine_millidegrees":0},"digits":regions,"dials":[],
            "operation":{"interval_seconds":300,"frames_per_attempt":3,"retry_count":2,
                         "max_rate_m3_per_hour":"1","baseline_m3":"0","ha_included":False},
            "confirm_calibration":True,"confirm_baseline":True}


class LocalHttp:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path, body=None, *, status=200, headers=None, raw=False):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Only local API paths allowed")
        values = {"Content-Type":"application/json"} if body is not None else {}
        values.update(headers or {})
        request = urllib.request.Request(self.base+path,
            data=None if body is None else json.dumps(body).encode(),headers=values,
            method="GET" if body is None else "POST")
        try:
            response = self.opener.open(request,timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status != status:
                raise RuntimeError(f"Unexpected HTTP status {response.status}, expected {status}")
            result = response.read(8*1024*1024+1)
            if len(result)>8*1024*1024:
                raise RuntimeError("Response exceeded qualification cap")
            if raw:
                return result, dict(response.headers)
            return json.loads(result)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Deployment:
    def __init__(self, directory: Path, port: int, memory_mib: int|None):
        self.root, self.port, self.env = directory,port,docker_env(port)
        self.project = "wmrq"+uuid.uuid4().hex[:16]
        self.docker = ["docker","--context","default"]
        self.compose = self.docker+["compose","--project-directory",str(directory),"--env-file",
                                   str(directory/"empty.env"),"-f",str(directory/"compose.yaml"),
                                   "-p",self.project]
        if memory_mib is not None:
            override = directory/"qualify.yaml"
            override.write_text(f"services:\n  reader:\n    mem_limit: {memory_mib}m\n")
            self.compose.extend(["-f",str(override)])
        self.local_verified=False
        self.reader_id=None
        self.camera_id=None
        self.start_identity=None

    def command(self,args,*,timeout=120):
        return run(args,cwd=self.root,env=self.env,timeout=timeout)

    def start(self):
        # Reject remote Docker contexts before we do anything. The default
        # endpoint on a local Linux daemon is a Unix socket.
        address=self.command(self.docker+["context","inspect","default","--format",
                                         "{{.Endpoints.docker.Host}}"]).decode().strip()
        if not address.startswith("unix:///"):
            raise RuntimeError("Qualification requires a local Unix-socket Docker context")
        self.local_verified=True
        self.command(self.compose+["up","--build","--wait","--wait-timeout","120"],timeout=600)
        self.reader_id=self.command(self.compose+["ps","-q","reader"]).decode().strip()
        info=json.loads(self.command(self.docker+["inspect",self.reader_id]))[0]
        if info["Config"]["Labels"].get("com.docker.compose.project")!=self.project:
            raise RuntimeError("Reader is not part of this synthetic project")
        bindings=info["HostConfig"]["PortBindings"]["8080/tcp"]
        if bindings!=[{"HostIp":"127.0.0.1","HostPort":str(self.port)}]:
            raise RuntimeError("Reader is not exclusively loopback-published")
        if (not info["HostConfig"]["ReadonlyRootfs"] or "ALL" not in info["HostConfig"]["CapDrop"]
                or info["Config"]["User"] in {"","0","root"}):
            raise RuntimeError("Reader did not preserve non-root read-only deployment settings")
        if not info["State"]["Running"] or info["State"]["OOMKilled"]:
            raise RuntimeError("Reader did not start in a healthy process state")
        self.start_identity=(info["State"]["StartedAt"],info["RestartCount"])
        return info["Image"]

    def start_camera(self, image_id: str, jpeg: bytes) -> str:
        # Same already-built image, only a tiny HTTP file server, no published
        # port, read-only mount of generated fixture in this temporary tree.
        fixtures=self.root/"synthetic-camera"
        fixtures.mkdir();(fixtures/"snapshot.jpg").write_bytes(jpeg)
        self.camera_id=self.command(self.docker+["run","-d","--name",self.project+"-camera",
          "--network",self.project+"_default","--read-only","--cap-drop","ALL",
          "--security-opt","no-new-privileges:true","--mount",f"type=bind,src={fixtures},dst=/fixtures,readonly",
          "--entrypoint","python",image_id,"-m","http.server","8090","--directory","/fixtures"]).decode().strip()
        info=json.loads(self.command(self.docker+["inspect",self.camera_id]))[0]
        if info["HostConfig"]["PortBindings"]:
            raise RuntimeError("Synthetic camera has unexpected published port")
        address=info["NetworkSettings"]["Networks"][self.project+"_default"]["IPAddress"]
        ip=ipaddress.ip_address(address)
        if not any(ip in ipaddress.ip_network(block) for block in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
            raise RuntimeError("Synthetic camera must be on the new private Docker network")
        return f"http://{address}:8090/snapshot.jpg"

    def verify_steady(self):
        info=json.loads(self.command(self.docker+["inspect",self.reader_id]))[0]
        if (info["Config"]["Labels"].get("com.docker.compose.project")!=self.project
                or not info["State"]["Running"] or info["State"]["OOMKilled"]
                or self.start_identity!=(info["State"]["StartedAt"],info["RestartCount"])):
            raise RuntimeError("Reader restarted or stopped during resource measurement")

    def restart(self):
        self.command(self.compose+["restart","reader"])
        self.command(self.compose+["up","--wait","--wait-timeout","120","--no-build"],timeout=150)

    def resources(self):
        return parse_counters(self.command(self.docker+["exec",self.reader_id,"/bin/sh","-c",COUNTER_COMMAND]).decode())

    def runtime_versions(self):
        # Aggregate non-identifying runtime details; no container environment,
        # credential files, image bytes, hostnames or model names.
        command = ("import importlib.metadata as m,json,os,platform,subprocess;"
                   "print(json.dumps({'python':platform.python_version(),"
                   "'architecture':platform.machine(),'logical_cpus':os.cpu_count(),"
                   "'packages':{n:m.version(n) for n in ('fastapi','uvicorn','pillow','httpx','paho-mqtt')},"
                   "'stock_ocr':subprocess.check_output(['tesseract','--version'],text=True).splitlines()[0]}))")
        return json.loads(self.command(self.docker+["exec",self.reader_id,"python","-c",command]))

    def close(self):
        if not self.local_verified:return
        try:
            if self.camera_id:
                self.command(self.docker+["rm","-f",self.camera_id])
        finally:
            self.command(self.compose+["down","--volumes","--remove-orphans"],timeout=150)


COUNTER_COMMAND = r"""
for name in memory.current memory.peak memory.max cpu.stat memory.events; do
  [ ! -r /sys/fs/cgroup/$name ] || { printf '%s\n' "[$name]"; cat /sys/fs/cgroup/$name; }
done
printf '%s\n' '[proc]'; grep '^VmRSS:' /proc/1/status
"""


def parse_counters(value: str) -> dict:
    result={}; section=None
    for line in value.splitlines():
        if line.startswith("[") and line.endswith("]"):
            section=line[1:-1];continue
        parts=line.split()
        if section in {"memory.current","memory.peak","memory.max"} and len(parts)==1:
            result[section]=None if parts[0]=="max" else int(parts[0])
        elif section=="cpu.stat" and len(parts)==2 and parts[0]=="usage_usec":
            result["cpu.usage_usec"]=int(parts[1])
        elif section=="memory.events" and len(parts)==2 and parts[0] in {"oom","oom_kill"}:
            result["memory."+parts[0]]=int(parts[1])
        elif section=="proc" and len(parts)==3 and parts[0]=="VmRSS:":
            result["pid1.rss_bytes"]=int(parts[1])*1024
    if not {"memory.current","memory.peak","cpu.usage_usec","memory.oom_kill","pid1.rss_bytes"}<=result.keys():
        raise RuntimeError("Missing cgroup v2 resource counters; qualification unavailable")
    return result


def summarize_samples(samples: list[dict], elapsed: float, latencies: list[float]) -> dict:
    if len(samples)<2 or elapsed<=0 or not latencies:
        raise ValueError("Need measured samples, duration and requests")
    mib=1024**2
    return {"sample_count":len(samples),"elapsed_seconds":round(elapsed,3),
            "cgroup_peak_mib":round(max(s["memory.peak"] for s in samples)/mib,2),
            "cgroup_sample_median_mib":round(statistics.median(s["memory.current"] for s in samples)/mib,2),
            "pid1_rss_sample_max_mib":round(max(s["pid1.rss_bytes"] for s in samples)/mib,2),
            "memory_limit_mib":None if samples[-1].get("memory.max") is None else round(samples[-1]["memory.max"]/mib,2),
            "oom_kill_delta":samples[-1]["memory.oom_kill"]-samples[0]["memory.oom_kill"],
            "cpu_mean_one_core_pct":round((samples[-1]["cpu.usage_usec"]-samples[0]["cpu.usage_usec"])/1e6/elapsed*100,2),
            "request_count":len(latencies),"requests_per_wall_second":round(len(latencies)/elapsed,3),
            "latency_ms_median":round(statistics.median(latencies)*1000,2),
            "latency_ms_max":round(max(latencies)*1000,2)}


def verify_memory_limit(counters: dict, requested_mib: int | None):
    """The reported cgroup limit must match the requested isolation cap."""
    if requested_mib is not None and counters.get("memory.max") != requested_mib*1024**2:
        raise RuntimeError("Reader memory limit does not match the requested qualification cap")

def diagnostics(http, config, engine, *, expect_no_model=False):
    path=f"/api/v1/meters/{config['id']}/configuration"
    body={"expected_revision":config["revision"],"reference_digest":config["reference"]["digest"]}
    # Missing selector exercises the actual shipped default. Classical OCR
    # must be requested explicitly, not used as an automatic fallback.
    if expect_no_model:
        if engine!="phase":raise ValueError("No-model check requires default phase contract")
    elif engine=="stock":body["engine"]="stock"
    else:raise ValueError("Qualification does not run an AI recognition model")
    raw,headers=http.request(path+"/test-recognition",body,raw=True)
    if not any(k.lower()=="cache-control" and "no-store" in v for k,v in headers.items()):
        raise RuntimeError("Diagnostic response is not no-store")
    result=json.loads(raw)
    if result["engine"]!=engine or result["revision"]!=config["revision"] or len(result["regions"])!=8:
        raise RuntimeError("Unexpected diagnostic result")
    counts={"candidate":0,"uncertain":0,"unreadable":0,"raw_stock":0,"engine_unavailable":0}
    for row in result["regions"]:
        counts[row["status"]]+=1
        if row.get("raw_candidate") is not None: counts["raw_stock"]+=1
        if row["reason"] in {"phase_engine_unavailable","engine_unavailable"}: counts["engine_unavailable"]+=1
        if expect_no_model:
            phase=row.get("phase")
            if (row["status"]!="unreadable" or row["reason"]!="phase_engine_unavailable"
                    or row["candidate"] is not None or row["confidence"] is not None
                    or row.get("raw_candidate") is not None or not isinstance(phase,dict)
                    or any(phase[key] is not None for key in ("candidate","raw_phase_tenth","phase_tenth",
                        "adjacent","group_mass","missing_mass","masses","experimental_candidate",
                        "experimental_adjacent","experimental_phase_tenth"))):
                raise RuntimeError("Default diagnostic did not fail closed with no selected model")
        elif row.get("phase") is not None:
            raise RuntimeError("Explicit classical OCR returned unexpected phase evidence")
    if not expect_no_model and counts["engine_unavailable"]:
        raise RuntimeError("Bundled classical OCR unavailable")
    if http.request(path)!=config:
        raise RuntimeError("Diagnostic modified saved configuration")
    return counts

def qualify(args):
    jpeg,regions=synthetic_panel();blank,_=synthetic_panel(blank=True)
    with tempfile.TemporaryDirectory(prefix="wmr-qualification-") as temporary:
        root=Path(temporary);revision=committed_context(root)
        deployment=Deployment(root,ephemeral_port(),args.memory_mib)
        report={"schema":1,"revision":revision,"scope":"synthetic-only deployment preflight",
                "real_meter_qualified":False,"automatic_publication_qualified":False,
                "ai_model_selected":False,"dimensions":[1600,1200],"wheel_count":8,
                "cadence_seconds":args.interval,"notes":["Cgroup peak includes all reader processes, cache and measurement overhead.",
                "Repeated diagnostic requests are not automatic acquisition or acceptance.",
                "Synthetic panel is not representative labeled target-meter evidence."]}
        try:
            image_id=deployment.start();http=LocalHttp(deployment.port)
            report["container_image_id"]=image_id
            report["runtime_versions"]=deployment.runtime_versions()
            camera=deployment.start_camera(image_id,jpeg)
            time.sleep(.5)
            source=http.request("/api/v1/sources",{"name":"Synthetic camera","url":camera},status=201)
            captured,headers=http.request(f"/api/v1/sources/{source['id']}/capture",{},raw=True)
            if hashlib.sha256(captured).digest()!=hashlib.sha256(jpeg).digest():
                raise RuntimeError("Synthetic snapshot differs from the generated fixture")
            if not any(k.lower()=="cache-control" and "no-store" in v for k,v in headers.items()):
                raise RuntimeError("Snapshot response is not no-store")
            # Untrusted Host/Origin rejected before any actual camera action.
            http.request("/healthz",status=400,headers={"Host":"external.invalid"})
            http.request("/api/v1/sources",{"name":"Blocked","url":camera},status=403,
                         headers={"Origin":"http://other.invalid"})
            http.request("/api/v1/sources",{"name":"Blocked","url":"http://198.51.100.1/snapshot.jpg"},status=422)
            # Synthetic credential canary only; no credential used or fetched.
            secret_source=http.request("/api/v1/sources",{"name":"Canary source","url":camera,
                        "username":"synthetic-user","password":SECRET_CANARY},status=201)
            if SECRET_CANARY in json.dumps(http.request("/api/v1/sources")) or SECRET_CANARY in json.dumps(secret_source):
                raise RuntimeError("Synthetic credential exposed by source API")
            config=http.request("/api/v1/meters/setup",setup_body(captured,regions,source),status=201)
            blank_config=http.request("/api/v1/meters/setup",setup_body(blank,regions),status=201)
            path=f"/api/v1/meters/{config['id']}/configuration"
            http.request(path+"/test-recognition",{"expected_revision":config["revision"]+1,"reference_digest":config["reference"]["digest"]},status=409)
            report["security_smoke"]="passed (synthetic Host, Origin, public camera address, credential redaction, no-store)"
            initial=deployment.resources();verify_memory_limit(initial,args.memory_mib)
            report["idle_before_vision"]=initial
            report["default_no_model_counts"]=diagnostics(http,config,"phase",expect_no_model=True)
            cold=time.monotonic();report["stock_cold_counts"]=diagnostics(http,config,"stock")
            report["stock_cold_ms"]=round((time.monotonic()-cold)*1000,2)
            report["blank_counts"]=diagnostics(http,blank_config,"stock")
            if report["blank_counts"]["candidate"] or report["blank_counts"]["raw_stock"]:
                raise RuntimeError("Blank synthetic input produced optical evidence")
            if report["stock_cold_counts"]["candidate"]==0:
                raise RuntimeError("No actual classical OCR candidate on synthetic known panel")
            samples=[deployment.resources()];latencies=[];start=time.monotonic();stop=threading.Event();errors=[]
            def poll():
                while not stop.wait(.5):
                    try:samples.append(deployment.resources())
                    except Exception:errors.append("resource sample failed");return
            thread=threading.Thread(target=poll,daemon=True);thread.start()
            try:
                for n in range(args.requests):
                    now=time.monotonic();diagnostics(http,config,"stock");latencies.append(time.monotonic()-now)
                    if n+1<args.requests:time.sleep(max(0,args.interval-(time.monotonic()-now)))
            finally:
                stop.set();thread.join()
            samples.append(deployment.resources());elapsed=time.monotonic()-start
            if errors:raise RuntimeError(errors[0])
            deployment.verify_steady()
            for sample in [initial,*samples]:
                verify_memory_limit(sample,args.memory_mib)
                if sample["memory.oom_kill"]:raise RuntimeError("Reader OOM during qualification")
            report["resources"]=summarize_samples(samples,elapsed,latencies)
            if report["resources"]["oom_kill_delta"]:raise RuntimeError("Reader OOM during measurement")
            report["over_250_mib_cgroup_peak"]=report["resources"]["cgroup_peak_mib"]>250
            deployment.restart()
            if http.request(path)!=config:raise RuntimeError("Saved calibration lost after restart")
            report["restart_persistence"]="passed (synthetic calibration only)"
            report["preflight"]="passed"
            return report
        finally:
            deployment.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests",type=int,default=12)
    parser.add_argument("--interval",type=float,default=2.0,help="seconds between diagnostic requests; smoke default")
    parser.add_argument("--memory-mib",type=int,default=None,help="optional synthetic reader cgroup limit")
    args=parser.parse_args()
    if not 2<=args.requests<=250 or not math.isfinite(args.interval) or not .1<=args.interval<=86400:
        parser.error("request count 2..250 and interval 0.1..86400 seconds required")
    if args.memory_mib is not None and not 64<=args.memory_mib<=4096:parser.error("memory limit 64..4096 MiB")
    print(json.dumps(qualify(args),indent=2,sort_keys=True))


if __name__=="__main__":
    main()
