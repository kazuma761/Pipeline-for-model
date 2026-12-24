"""Web front end for odo_detector_update.py and odo_update.py.

It does no training itself: it runs your two update scripts, shows their reports, and on Approve runs
`promote`, restarts the fast API (stop_fast.sh / start_fast.sh) and checks /health. If the API does not
come back ready, it runs `rollback` and restarts again.

    bash start_web.sh      ->  http://127.0.0.1:8770  (open it through VS Code port forwarding or an SSH tunnel)
"""
import datetime
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse

import gpu

PROJECT = Path(os.environ.get("ODO_PROJECT", "/home/ahana/Desktop/project/hero"))
PY = os.environ.get("ODO_PYTHON", str(PROJECT / "miniconda3/envs/internal/bin/python"))
SVC = PROJECT / "odo_service_fast"
UPD = PROJECT / "odo_update"
JOBS = UPD / "web" / "jobs"
HEALTH = os.environ.get("ODO_HEALTH", "http://127.0.0.1:8766/health")
HERE = Path(__file__).resolve().parent

SCRIPT = {"detector": "odo_detector_update.py", "digits": "odo_update.py"}
STATE = {"detector": UPD / "detector" / "state.json", "digits": UPD / "state.json"}
TITLE = {"detector": "Detector + orientation", "digits": "Digit readers (drum + screen)"}
LIVE = {"detector": [PROJECT / "odo" / "odo_v13_best.pt", PROJECT / "odo" / "odo_orient_v13.pt"],
        "digits": [PROJECT / "odo" / "odo_digits_drum.pt", PROJECT / "odo" / "odo_digits_screen.pt"]}


_hashes = {}


def fhash(p):
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns)
    if key not in _hashes:
        h = hashlib.md5()
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        _hashes[key] = h.hexdigest()[:12]
    return _hashes[key]


def live_sig(kind):
    """What the live weight files are now (content hash), to spot a switch or rollback made since."""
    return [f"{p.name}:{fhash(p)}" if p.exists() else f"{p.name}:missing" for p in LIVE[kind]]


def view_status(j, sigs):
    """review -> outdated if the live weights changed since training; live -> replaced if they changed since the switch."""
    s, sig = j.get("status"), sigs.get(j.get("kind"))
    if s == "review" and j.get("live_at_start") and sig and j["live_at_start"] != sig:
        return "outdated"
    if s == "live" and j.get("type") == "update" and j.get("live_sig") and sig and j["live_sig"] != sig:
        return "replaced"
    return s
FINAL = {"live", "kept_current", "nothing_new", "rejected", "cancelled", "switch_failed"}
RUNNING = {"checking", "queued", "training", "switching"}

JOBS.mkdir(parents=True, exist_ok=True)
app = FastAPI(title="Odometer model updates")
work = queue.Queue()
lock = threading.RLock()
current = {"proc": None, "job": None}
gpu.attach(app, current, lambda jid: get(jid), JOBS.parent)


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def jdir(jid):
    return JOBS / jid


def get(jid):
    p = jdir(jid) / "job.json"
    return json.loads(p.read_text()) if p.exists() else None


def put(jid, **kw):
    with lock:
        j = get(jid) or {}
        j.update(kw, updated=now())
        tmp = jdir(jid) / "job.json.tmp"
        tmp.write_text(json.dumps(j, indent=1))
        tmp.replace(jdir(jid) / "job.json")
        return j


def log(jid, text):
    with open(jdir(jid) / "log.txt", "a", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")


def drop_zip(jid):
    j = get(jid)
    if j and j.get("zip") and j.get("zip_uploaded") and Path(j["zip"]).exists():
        Path(j["zip"]).unlink()
        log(jid, f"[web] removed the uploaded zip ({Path(j['zip']).name})")


# ---------------------------------------------------------------- running things
def run(jid, args, cwd, timeout=None, tag=""):
    """Run a command, append its output to the job log, return (exit code, output)."""
    log(jid, f"\n[web {now()}] $ {' '.join(map(str, args))}")
    out_path = jdir(jid) / "cmd_out.txt"
    with open(out_path, "w", encoding="utf-8") as out:
        p = subprocess.Popen([str(a) for a in args], cwd=str(cwd), stdout=out, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True,
                             env={**os.environ, "PYTHONUNBUFFERED": "1"})
        current.update(proc=p, job=jid)
        t0 = time.time()
        while p.poll() is None:
            time.sleep(1)
            if timeout and time.time() - t0 > timeout:
                log(jid, f"[web] gave up after {timeout}s")
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.wait(30)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
                break
        current.update(proc=None, job=None)
    text = "\n".join(screen_lines(read_raw(out_path)))
    log(jid, text)
    return p.returncode, text


def api_ready():
    try:
        with urllib.request.urlopen(HEALTH, timeout=3) as r:
            return bool(json.loads(r.read().decode() or "{}").get("ready"))
    except Exception:
        return False


def restart_api(jid):
    run(jid, ["bash", SVC / "stop_fast.sh"], SVC, timeout=120)
    rc, _ = run(jid, ["bash", SVC / "start_fast.sh"], SVC, timeout=480)
    ok = rc == 0 and api_ready()
    log(jid, f"[web] fast API {'ready' if ok else 'NOT ready'} ({HEALTH})")
    return ok


def zip_kind(path):
    with zipfile.ZipFile(path) as z:
        ys = [n for n in z.namelist() if n.endswith("data.yaml") and "__MACOSX" not in n]
        if not ys:
            raise ValueError("no data.yaml in this zip: export it from Roboflow in YOLO26 format")
        text = z.read(sorted(ys, key=len)[0]).decode("utf-8", "replace")
    m = re.search(r"names:\s*(\[.*?\])", text, re.S)
    names = json.loads(m.group(1).replace("'", '"')) if m else re.findall(r"^\s+\d+:\s*(.+?)\s*$", text.split("names:")[1], re.M)
    if "tenths" in names or set("0123456789") <= set(names):
        return "digits", names
    if {"odo_drum", "odo_lcd", "odo_tft"} & set(names):
        return "detector", names
    raise ValueError(f"can't tell which project this export is from, class names: {names}")


# ---------------------------------------------------------------- reports
def load_report(text, kind):
    m = re.findall(r"report:\s*(\S+report\.json)", text)
    if m and Path(m[-1]).exists():
        return json.loads(Path(m[-1]).read_text()), m[-1]
    return None, None


def summarize(kind, rep):
    s = {"kind": kind, "version": rep["version"], "choice": rep["choice"],
         "better": any(v != "current" for v in rep["choice"].values())}
    if kind == "detector":
        s["export"] = rep.get("export", {})
        s["detector"] = rep["detector"]
        s["orientation"] = rep.get("orientation") or {}
        return s
    s["export"] = {k: rep.get(k) for k in ("images", "new", "relabelled", "removed", "split_counts", "first_run")}
    groups = {}
    for g, res in rep["results"].items():
        pick = rep["choice"][g]
        best = pick if pick != "current" else max((n for n in res if n != "current"), key=lambda n: res[n]["correct"], default="current")
        wrong = lambda n: {w.split()[0]: w for w in res[n]["wrong"]}
        cur, new = wrong("current"), wrong(best)
        groups[g] = {"pick": pick, "compared": best,
                     "rows": [{"name": n, **{k: v for k, v in r.items() if k != "wrong"}} for n, r in res.items()],
                     "fixed": [cur[k] for k in cur if k not in new],
                     "broken": [new[k] for k in new if k not in cur],
                     "still_wrong": [new[k] for k in new if k in cur]}
    s["groups"] = groups
    return s


def history(kind):
    p = STATE[kind]
    if not p.exists():
        return []
    h = json.loads(p.read_text()).get("history", [])
    if kind == "digits":
        h = [x for x in h if x.get("kind") == "digits"]
    return list(reversed(h))[:15]


# ---------------------------------------------------------------- the worker (one thing at a time)
def do_check(jid):
    j = get(jid)
    put(jid, status="checking")
    rc, text = run(jid, [PY, PROJECT / SCRIPT[j["kind"]], j["zip"], "--dry-run"], PROJECT, timeout=1800)
    if rc != 0:
        return put(jid, status="failed", error=last_line(text) or f"dry run exited with {rc}")
    nothing = re.search(r"new 0 \| relabelled 0", text) is not None
    put(jid, status="checked", check=clean(text), nothing_new_hint=nothing)


def do_train(jid):
    j = get(jid)
    put(jid, status="training", started=now(), live_at_start=live_sig(j["kind"]), cancel=False)
    args = [PY, PROJECT / SCRIPT[j["kind"]], j["zip"]]
    if j.get("stop_api"):
        args.append("--stop-api")
    if j["kind"] == "digits" and j.get("epochs"):
        args += ["--epochs", str(j["epochs"])]
    rc, text = run(jid, args, PROJECT)
    if get(jid).get("cancel"):
        if not api_ready():
            log(jid, "[web] the API is not running after the cancel: starting it")
            restart_api(jid)
        return put(jid, status="cancelled")
    if rc != 0:
        msg = last_line(text)
        if "nothing new or relabelled" in text or "nothing to train" in text:
            drop_zip(jid)
            return put(jid, status="nothing_new", error=msg)
        return put(jid, status="failed", error=msg or f"exited with {rc}")
    rep, path = load_report(text, j["kind"])
    if not rep:
        return put(jid, status="failed", error="training finished but no report.json was found in the output")
    s = summarize(j["kind"], rep)
    put(jid, status="review" if s["better"] else "kept_current", report_path=path, summary=s, finished=now())
    drop_zip(jid)
    if not api_ready():
        log(jid, "[web] the API is not answering after training")


def do_switch(jid):
    j = get(jid)
    kind, ver = j["kind"], j["summary"]["version"]
    put(jid, status="switching")
    args = [PY, PROJECT / SCRIPT[kind], "promote"] + ([] if kind == "detector" else ["digits"]) + [ver]
    rc, text = run(jid, args, PROJECT, timeout=600)
    if rc != 0 or "nothing to switch" in text:
        return put(jid, status="review", error=last_line(text) or "promote failed")
    if restart_api(jid):
        return put(jid, status="live", live_at=now(), live_sig=live_sig(kind))
    log(jid, "[web] API did not come back with the new weights: rolling back")
    rb = [PY, PROJECT / SCRIPT[kind], "rollback"] + ([] if kind == "detector" else ["digits"])
    run(jid, rb, PROJECT, timeout=600)
    ok = restart_api(jid)
    put(jid, status="switch_failed",
        error="the API did not start with the new weights; rolled back to the previous ones" + ("" if ok else " (and the API is still not ready: check api_fast.log)"))


def do_rollback(jid):
    j = get(jid)
    kind = j["kind"]
    put(jid, status="switching")
    rb = [PY, PROJECT / SCRIPT[kind], "rollback"] + ([] if kind == "detector" else ["digits"])
    rc, text = run(jid, rb, PROJECT, timeout=600)
    if rc != 0:
        return put(jid, status="failed", error=last_line(text))
    ok = restart_api(jid)
    put(jid, status="live" if ok else "failed", error=None if ok else "rolled back, but the API is not ready: check api_fast.log")


def do_restart(jid):
    put(jid, status="switching")
    ok = restart_api(jid)
    put(jid, status="live" if ok else "failed", error=None if ok else "the API did not become ready: check api_fast.log")


ACTIONS = {"check": do_check, "train": do_train, "switch": do_switch, "rollback": do_rollback, "restart": do_restart}


def worker():
    while True:
        action, jid = work.get()
        j = get(jid)
        if not j or j.get("status") == "cancelled":
            continue
        try:
            ACTIONS[action](jid)
        except Exception as e:
            log(jid, f"[web] error: {e!r}")
            put(jid, status="failed", error=str(e))


ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def screen_lines(text):
    """What a terminal would show: no colour codes, and a progress bar redrawn with \r is one line, not hundreds."""
    out = []
    for line in ANSI.sub("", text).split("\n"):
        parts = [p.rstrip() for p in line.split("\r") if p.strip()]
        if parts:
            out.append(parts[-1])
    return out


def read_raw(p):
    with open(p, encoding="utf-8", errors="replace", newline="") as f:      # keep \r: read_text() turns it into a newline
        return f.read()


def last_line(text):
    lines = [l.strip() for l in text.replace("\r", "\n").splitlines() if l.strip()]
    return lines[-1][:400] if lines else ""


def clean(text):
    keep = []
    for l in text.replace("\r", "\n").splitlines():
        l = l.rstrip()
        if l and "━" not in l and "it/s" not in l and not l.startswith("Ultralytics"):
            keep.append(l)
    return "\n".join(keep[-60:])


def new_job(kind, typ, **kw):
    jid = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    jdir(jid).mkdir(parents=True)
    put(jid, id=jid, created=now(), kind=kind, type=typ, status="queued", **kw)
    return jid


for d in JOBS.iterdir():
    j = get(d.name) if (d / "job.json").exists() else None
    if j and j.get("status") in RUNNING:
        put(j["id"], status="failed", error="interrupted: the web page was restarted while this was running. "
                                            "Check `python odo_update.py status` / `odo_detector_update.py status`.")
threading.Thread(target=worker, daemon=True).start()


# ---------------------------------------------------------------- web api
@app.get("/", response_class=HTMLResponse)
def index():
    return (HERE / "index.html").read_text(encoding="utf-8")


@app.get("/api/state")
def state():
    jobs, sigs = [], {k: live_sig(k) for k in SCRIPT}
    for d in sorted(JOBS.iterdir(), reverse=True)[:60]:
        j = get(d.name) if (d / "job.json").exists() else None
        if j:
            jobs.append({k: j.get(k) for k in ("id", "created", "kind", "type", "name", "error")}
                        | {"status": view_status(j, sigs), "version": (j.get("summary") or {}).get("version")})
    busy = current["job"]
    return {"api_ready": api_ready(), "health": HEALTH, "busy": busy, "queue": work.qsize(), "jobs": jobs,
            "history": {k: history(k) for k in SCRIPT}, "titles": TITLE}


@app.post("/api/upload")
async def upload(file: Optional[UploadFile] = File(None), path: str = Form(""), stop_api: bool = Form(True),
                 epochs: int = Form(0)):
    tmp = None
    if file is not None and file.filename:
        if not file.filename.lower().endswith(".zip"):
            raise HTTPException(400, "please upload the .zip exported from Roboflow")
        tmp = JOBS / f"_upload_{uuid.uuid4().hex}.zip"
        with open(tmp, "wb") as f:
            shutil.copyfileobj(file.file, f, 1 << 20)
        src, name = tmp, file.filename
    elif path.strip():
        src = Path(path.strip()).expanduser()
        if not src.is_file() or src.suffix.lower() != ".zip":
            raise HTTPException(400, f"no zip file at {src}")
        name = src.name
    else:
        raise HTTPException(400, "drop a zip or give the path of one on the server")
    try:
        kind, names = zip_kind(src)
    except (ValueError, zipfile.BadZipFile) as e:
        if tmp:
            tmp.unlink(missing_ok=True)
        raise HTTPException(400, str(e))
    jid = new_job(kind, "update", name=name, stop_api=stop_api, epochs=epochs or None, classes=names)
    if tmp:
        dst = jdir(jid) / name
        shutil.move(str(tmp), dst)
        put(jid, zip=str(dst), zip_uploaded=True)
    else:
        put(jid, zip=str(src), zip_uploaded=False)
    log(jid, f"[web] {name}: {kind} export, classes {names}")
    work.put(("check", jid))
    return {"job": jid, "kind": kind}


@app.get("/api/jobs/{jid}")
def job(jid: str, lines: int = 1500):
    j = get(jid)
    if not j:
        raise HTTPException(404)
    text = ""
    if current["job"] == jid and (jdir(jid) / "cmd_out.txt").exists():
        text = read_raw(jdir(jid) / "cmd_out.txt")
    elif (jdir(jid) / "log.txt").exists():
        text = read_raw(jdir(jid) / "log.txt")
    rows = screen_lines(text)
    epochs = re.findall(r"^\s*(\d+)/(\d+)\s+\S+G?\s", "\n".join(rows), re.M)
    if j.get("kind") in SCRIPT:
        j["status"] = view_status(j, {j["kind"]: live_sig(j["kind"])})
    return {"job": j, "log": "\n".join(rows[-lines:]), "epoch": epochs[-1] if epochs else None,
            "zip_ok": bool(j.get("zip") and Path(j["zip"]).exists())}


@app.get("/api/jobs/{jid}/log", response_class=PlainTextResponse)
def full_log(jid: str):
    if not get(jid):
        raise HTTPException(404)
    files = [jdir(jid) / "log.txt"] + ([jdir(jid) / "cmd_out.txt"] if current["job"] == jid else [])
    return "\n".join("\n".join(screen_lines(read_raw(p))) for p in files if p.exists())


def act(jid, action, allowed):
    j = get(jid)
    if not j:
        raise HTTPException(404)
    if j["status"] not in allowed:
        raise HTTPException(400, f"this job is '{j['status']}'")
    put(jid, status="queued", error=None)
    work.put((action, jid))
    return {"ok": True}


@app.post("/api/jobs/{jid}/train")
def train(jid: str):
    j = get(jid)
    if j and not (j.get("zip") and Path(j["zip"]).exists()):
        raise HTTPException(400, "the zip of this run is gone: upload it again")
    return act(jid, "train", {"checked", "failed", "cancelled"})


@app.post("/api/jobs/{jid}/approve")
def approve(jid: str):
    j = get(jid)
    if j and view_status(j, {j["kind"]: live_sig(j["kind"])}) == "outdated":
        raise HTTPException(400, "the live weights changed after this version was trained (another switch or rollback); "
                                 "train again from the current weights")
    return act(jid, "switch", {"review"})


@app.post("/api/jobs/{jid}/reject")
def reject(jid: str):
    j = get(jid)
    if not j or j["status"] not in ("review", "checked"):
        raise HTTPException(400, "nothing to reject")
    drop_zip(jid)
    put(jid, status="rejected")
    return {"ok": True}


@app.post("/api/jobs/{jid}/cancel")
def cancel(jid: str):
    j = get(jid)
    if not j:
        raise HTTPException(404)
    if j["status"] == "queued":
        put(jid, status="cancelled", cancel=True)
        return {"ok": True}
    if j["status"] != "training" or current["job"] != jid or not current["proc"]:
        raise HTTPException(400, "only a training run can be cancelled")
    put(jid, cancel=True)
    os.killpg(current["proc"].pid, signal.SIGINT)
    log(jid, "[web] cancel requested (Ctrl+C sent; the script restarts the API if it had stopped it)")
    return {"ok": True}


@app.post("/api/rollback/{kind}")
def rollback(kind: str):
    if kind not in SCRIPT:
        raise HTTPException(404)
    jid = new_job(kind, "rollback", name=f"Roll back {TITLE[kind].lower()}")
    work.put(("rollback", jid))
    return {"job": jid}


@app.post("/api/restart")
def restart():
    jid = new_job("api", "restart", name="Restart the fast API")
    work.put(("restart", jid))
    return {"job": jid}


@app.get("/api/apilog")
def apilog(lines: int = 80):
    p = SVC / "api_fast.log"
    return {"log": "\n".join(p.read_text(errors="replace").splitlines()[-lines:]) if p.exists() else "(no api_fast.log)"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.environ.get("ODO_WEB_HOST", "127.0.0.1"), port=int(os.environ.get("ODO_WEB_PORT", "8770")))
