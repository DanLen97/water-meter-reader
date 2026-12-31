"""Whole Reader cgroup resource preflight at real scheduler cadence, no model.

Build from exact committed inputs. No operator data, credentials, existing
container, MQTT broker, or arbitrary model path can be supplied.
"""
from argparse import ArgumentParser
from collections import Counter
import hashlib
import ipaddress
import json
from pathlib import Path
import tempfile
import threading
import time
from urllib.request import Request

import qualify as q


class ScheduledHttp(q.LocalHttp):
    def patch(self, path, body):
        # Same local-only HTTP constraints as the existing preflight.
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Only local API paths allowed")
        req = Request(self.base+path, data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"}, method="PATCH")
        with self.opener.open(req, timeout=20) as response:
            if response.status != 200:
                raise RuntimeError("Unexpected acquisition response")
            payload = response.read(8*1024*1024+1)
            if len(payload) > 8*1024*1024:
                raise RuntimeError("Oversized acquisition response")
            return json.loads(payload)


class DemoDeployment(q.Deployment):
    def start_demo(self, image_id, revision):
        # Export one exact public source file, never the existing checkout
        # directory, and mount only that synthetic file in a new container.
        fixtures = self.root/"synthetic-camera"
        fixtures.mkdir()
        (fixtures/"server.py").write_bytes(q.run(
            ["git", "-C", str(q.ROOT), "show", f"{revision}:demo_camera/server.py"]))
        self.camera_id = self.command(self.docker+[
            "run", "-d", "--name", self.project+"-camera",
            "--network", self.project+"_default", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--memory", "128m", "--cpus", ".5", "--pids-limit", "16",
            "--mount", f"type=bind,src={fixtures},dst=/fixtures,readonly",
            "--entrypoint", "python", image_id, "/fixtures/server.py",
            "--bind", "0.0.0.0", "--port", "8090", "--start-m3", "123.456",
            "--rate-m3-per-hour", "0"]).decode().strip()
        info = json.loads(self.command(self.docker+["inspect", self.camera_id]))[0]
        if info["HostConfig"]["PortBindings"]:
            raise RuntimeError("Synthetic camera unexpectedly publishes a host port")
        networks = info["NetworkSettings"]["Networks"]
        if set(networks) != {self.project+"_default"}:
            raise RuntimeError("Synthetic camera is outside its disposable private network")
        ip = ipaddress.ip_address(networks[self.project+"_default"]["IPAddress"])
        if not any(ip in ipaddress.ip_network(block) for block in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise RuntimeError("Synthetic camera is not on private IPv4")
        return f"http://{ip}:8090/snapshot.jpg"


def setup_reader(http, camera, interval, frames):
    if (http.request("/api/v1/home-assistant")["enabled"] or
            http.request("/api/v1/recognition-engine")["phase"]["available"]):
        raise RuntimeError("No-model/HA-off isolation required")
    source = http.request("/api/v1/sources", {"name": "Synthetic cadence camera", "url": camera}, status=201)
    captured, _ = http.request(f"/api/v1/sources/{source['id']}/capture", {}, raw=True)
    regions = [{"id": f"roller-{i}", "exponent": 4-i,
                "rect": {"x": round((206+69*i)*1_000_000/960), "y": 362500,
                         "width": 66666, "height": 150000}} for i in range(8)]
    body = q.setup_body(captured, regions, source)
    body["operation"].update(interval_seconds=interval, frames_per_attempt=frames,
                             retry_count=0, baseline_m3="123.456", enabled=False)
    config = http.request("/api/v1/meters/setup", body, status=201)
    return config, hashlib.sha256(captured).hexdigest()


def verified_attempt(state, previous, count):
    if state["last_accepted"] is not None:
        raise RuntimeError("Unqualified Reader must not accept a reading")
    event = state["latest_attempt"]
    if event is None or event["observation_id"] == previous:
        return None
    if (event["status"] != "rejected" or not event["has_diagnostic"] or
            type(event["duration_ms"]) is not int or event["duration_ms"] <= 0):
        raise RuntimeError("Expected complete rejected scheduled diagnostic with duration")
    if event["consecutive_failures"] != count:
        raise RuntimeError("Scheduled attempts were missed or unexpectedly repeated")
    return event


def scheduled_workload(deployment, http, config, reference_digest, count, interval, memory_mib):
    path = f"/api/v1/meters/{config['id']}"
    samples = [deployment.resources()]
    q.verify_memory_limit(samples[0], memory_mib)
    events = []
    digests = {reference_digest}
    errors = []
    stop = threading.Event()

    def poll():
        while not stop.wait(1):
            try:
                samples.append(deployment.resources())
            except Exception:
                errors.append("resource sample failed")
                return

    sampler = threading.Thread(target=poll, daemon=True)
    start = time.monotonic()
    sampler.start()
    try:
        config = http.patch(path+"/acquisition", {"expected_revision": config["revision"], "enabled": True})
        if config["operation"]["enabled"] is not True:
            raise RuntimeError("Acquisition was not enabled")
        # No request-now acceleration: wait for the real aligned scheduler.
        deadline = start + (count+1)*interval + 30
        previous = None
        while len(events) < count and time.monotonic() < deadline:
            if errors:
                raise RuntimeError(errors[0])
            event = verified_attempt(http.request(path+"/reading"), previous, len(events)+1)
            if event is not None:
                previous = event["observation_id"]
                raw, _ = http.request(path+f"/attempts/{previous}/diagnostic/original", raw=True)
                digest = hashlib.sha256(raw).hexdigest()
                if digest in digests:
                    raise RuntimeError("Scheduled diagnostic lacks independent JPEG exposure")
                digests.add(digest)
                events.append(event)
            if len(events) < count:
                time.sleep(.5)
        if len(events) != count:
            raise RuntimeError("Timed out waiting for real scheduled attempts")
        config = http.patch(path+"/acquisition", {"expected_revision": config["revision"], "enabled": False})
    finally:
        stop.set()
        sampler.join()
    samples.append(deployment.resources())
    elapsed = time.monotonic()-start
    if errors:
        raise RuntimeError(errors[0])
    deployment.verify_steady()
    for sample in samples:
        q.verify_memory_limit(sample, memory_mib)
        if sample["memory.oom_kill"]:
            raise RuntimeError("Reader OOM during scheduled measurement")
    resources = q.summarize_samples(samples, elapsed, [event["duration_ms"]/1000 for event in events])
    resources["attempt_count"] = resources.pop("request_count")
    resources["attempts_per_wall_second"] = resources.pop("requests_per_wall_second")
    resources["attempt_latency_ms_median"] = resources.pop("latency_ms_median")
    resources["attempt_latency_ms_max"] = resources.pop("latency_ms_max")
    state = http.request(path+"/reading")
    if (state["schedule"]["state"] != "paused" or state["last_accepted"] is not None or
            state["latest_attempt"]["observation_id"] != previous):
        raise RuntimeError("Paused state or final attempt differs unexpectedly")
    return config, events, resources


def qualify(args):
    with tempfile.TemporaryDirectory(prefix="wmr-scheduled-qualification-") as directory:
        root = Path(directory)
        revision = q.committed_context(root)
        deployment = DemoDeployment(root, q.ephemeral_port(), args.memory_mib)
        try:
            image = deployment.start()
            http = ScheduledHttp(deployment.port)
            runtime = deployment.runtime_versions()
            camera = deployment.start_demo(image, revision)
            time.sleep(.5)
            config, digest = setup_reader(http, camera, args.interval, args.frames)
            config, events, resources = scheduled_workload(deployment, http, config, digest,
                                                            args.attempts, args.interval, args.memory_mib)
            path = f"/api/v1/meters/{config['id']}"
            deployment.restart()
            state = http.request(path+"/reading")
            if (http.request(path+"/configuration") != config or state["last_accepted"] is not None or
                    state["latest_attempt"]["observation_id"] != events[-1]["observation_id"] or
                    state["schedule"]["state"] != "paused" or
                    http.request("/api/v1/home-assistant")["enabled"]):
                raise RuntimeError("Paused synthetic scheduled state did not survive restart")
            return {"schema": 1, "revision": revision, "container_image_id": image, "runtime_versions": runtime,
                    "scope": "synthetic-only, actual scheduler and HTTP demo, no-model diagnostic workload",
                    "real_meter_qualified": False, "automatic_publication_qualified": False,
                    "ai_model_selected": False, "cadence_seconds": args.interval,
                    "frames_per_attempt": args.frames, "reason_counts": dict(Counter(e["reason"] for e in events)),
                    "rejected": len(events), "accepted": 0, "ha_enabled": False,
                    "resources": resources, "over_250_mib_cgroup_peak": resources["cgroup_peak_mib"] > 250,
                    "restart_persistence": "passed", "preflight": "passed"}
        finally:
            deployment.close()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--frames", type=int, default=2)
    parser.add_argument("--memory-mib", type=int, default=512)
    args = parser.parse_args()
    if not (2 <= args.attempts <= 12 and 30 <= args.interval <= 3600 and
            2 <= args.frames <= 10 and 64 <= args.memory_mib <= 4096):
        parser.error("attempts 2..12, interval 30..3600, frames 2..10, memory 64..4096 MiB required")
    print(json.dumps(qualify(args), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
