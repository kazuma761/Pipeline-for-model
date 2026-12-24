"""GPU card of the update page: memory used / free, who is using it, and whether a training run will fit.

Reads nvidia-smi only (no torch). While a training run is active its memory is sampled, so the next estimate for that
kind is the measured peak instead of the update scripts' 10 GB minimum.
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from fastapi import APIRouter

MIN_FREE = 9537                     # MiB: both update scripts refuse to train with less than 10 GB (10e9 bytes) free
SMI = os.environ.get("ODO_NVIDIA_SMI", "nvidia-smi")
router = APIRouter()
ctx = {}


def smi(query, fields):
    r = subprocess.run([SMI, f"--query-{query}={','.join(fields)}", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[0] if (r.stderr or r.stdout).strip() else "nvidia-smi failed")
    return [dict(zip(fields, [x.strip() for x in line.split(",")])) for line in r.stdout.splitlines() if line.strip()]


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None                 # nvidia-smi prints [N/A] for what a card does not report


def proc_info(pid):
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        user = Path(f"/proc/{pid}").owner()
    except (OSError, KeyError):
        cmd, user = "", ""
    try:
        group = os.getpgid(pid)
    except OSError:
        group = None
    return cmd, user, group


def family(pid):
    """The process and its parents: uvicorn workers do not carry the API's name, their parent does."""
    out = []
    while pid > 1 and len(out) < 6:
        cmd = proc_info(pid)[0]
        out.append(cmd)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


def label(pid, cmd, group):
    if any("odo_api_fast" in c for c in family(pid)):
        return "api", "Fast API (odo_service_fast)"
    p = ctx["current"]["proc"]
    if p and group == p.pid:
        return "training", "Training run started here"
    for key, name in (("odo_update.py", "Digits training (started outside this page)"),
                      ("odo_detector_update.py", "Detector training (started outside this page)"),
                      ("odo_api", "Odometer API (other copy)"), ("ipykernel", "Jupyter notebook")):
        if key in cmd:
            return "other", name
    return "other", Path(cmd.split()[0]).name if cmd else "unknown process"


def read():
    gpus = smi("gpu", ["index", "uuid", "name", "memory.total", "memory.used", "memory.free", "utilization.gpu", "temperature.gpu"])
    apps = smi("compute-apps", ["gpu_uuid", "pid", "process_name", "used_memory"])
    out = []
    for g in gpus:
        procs = []
        for a in apps:
            if a["gpu_uuid"] != g["uuid"] or not a["pid"].isdigit():
                continue
            pid = int(a["pid"])
            cmd, user, group = proc_info(pid)
            cmd = cmd or a["process_name"]
            kind, name = label(pid, cmd, group)
            procs.append({"pid": pid, "user": user, "mb": num(a["used_memory"]), "kind": kind, "name": name, "cmd": cmd[:300]})
        procs.sort(key=lambda p: -(p["mb"] or 0))
        out.append({"index": g["index"], "name": g["name"], "total": num(g["memory.total"]), "used": num(g["memory.used"]),
                    "free": num(g["memory.free"]), "util": num(g["utilization.gpu"]), "temp": num(g["temperature.gpu"]), "procs": procs})
    return out


def peaks():
    p = ctx["home"] / "gpu_peaks.json"
    return json.loads(p.read_text()) if p.exists() else {}


def estimate(gpu, kind):
    peak = (peaks().get(kind) or {}).get("mb")
    need = max(MIN_FREE, peak or 0)
    held = lambda k: sum(p["mb"] or 0 for p in gpu["procs"] if p["kind"] == k)
    api, run = held("api"), held("training")
    after = gpu["free"] + api + run
    fit = "now" if gpu["free"] >= need else "no" if after < need else "after_run" if run else "stop_api"
    return {"need": need, "measured": peak, "api": api, "free_after_stop": after, "fit": fit}


@router.get("/api/gpu")
def gpu():
    try:
        gpus = read()
    except FileNotFoundError:
        return {"error": "nvidia-smi was not found on this machine", "gpus": []}
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        return {"error": f"nvidia-smi: {e}", "gpus": []}
    ready = gpus and gpus[0]["free"] is not None
    return {"error": None, "gpus": gpus, "estimate": {k: estimate(gpus[0], k) for k in ("detector", "digits")} if ready else {}}


def sampler():
    while True:
        time.sleep(5)
        jid = ctx["current"]["job"]
        try:
            job = ctx["get"](jid) if jid else None
            if not job or job.get("status") != "training":
                continue
            mb = sum(p["mb"] or 0 for g in read() for p in g["procs"] if p["kind"] == "training")
            old = peaks()
            if mb > (old.get(job["kind"]) or {}).get("mb", 0) or (mb and old[job["kind"]].get("job") != jid):
                old[job["kind"]] = {"mb": mb, "job": jid}
                (ctx["home"] / "gpu_peaks.json").write_text(json.dumps(old, indent=1))
        except Exception:           # a missed sample must never disturb the page or the run
            continue


def attach(app, current, get, home):
    ctx.update(current=current, get=get, home=home)
    app.include_router(router)
    threading.Thread(target=sampler, daemon=True).start()
