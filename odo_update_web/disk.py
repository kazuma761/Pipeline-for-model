"""Disk card of the update page: free space, what odo_update/ holds, and what a training run is likely to take."""
import json
import os
import shutil
import threading
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter

GUESS = 4                           # before a run was measured: unpacked zip x 4 (raw copy, upright/augmented copies, weights)
router = APIRouter()
ctx, cache = {}, {}


def size(p):
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def folders():
    """What the updates have stored so far. Walking the folders is slow, so the answer is kept for a minute."""
    if time.time() - cache.get("t", 0) > 60:
        u = ctx["upd"]
        parts = {"Detector versions": u / "detector" / "versions", "Digit versions": u / "versions",
                 "Uploaded zips and logs": u / "web"}
        parts = {k: size(p) for k, p in parts.items()}
        backups = size(u / "backups") + size(u / "detector" / "backups")
        rest = size(u) - sum(parts.values()) - backups
        cache.update(t=time.time(), v={**parts, "Backups of replaced weights": backups, "Training data and other": rest})
    return cache["v"]


def measured():
    p = ctx["upd"] / "web" / "disk_peaks.json"
    return json.loads(p.read_text()) if p.exists() else {}


def waiting():
    """Runs that were checked and could be trained next, newest first."""
    out = []
    for d in sorted(ctx["jobs"].iterdir(), reverse=True)[:60]:
        j = ctx["get"](d.name) if (d / "job.json").exists() else None
        if j and j.get("status") == "checked" and not j.get("nothing_new_hint") and Path(j.get("zip") or "-").exists():
            out.append(j)
    return out[:3]


@router.get("/api/disk")
def disk():
    d, m, runs = shutil.disk_usage(ctx["upd"]), measured(), []
    for j in waiting():
        known = (m.get(j["kind"]) or {}).get("bytes")
        with zipfile.ZipFile(j["zip"]) as z:
            guess = GUESS * sum(i.file_size for i in z.infolist())
        need = known or guess
        runs.append({"id": j["id"], "name": j["name"], "kind": j["kind"], "need": need, "measured": bool(known), "fits": d.free > need * 1.2})
    return {"total": d.total, "used": d.total - d.free, "free": d.free, "low": d.free < 10e9, "folders": folders(), "runs": runs}


def sampler():
    job, start, low = None, 0, 0
    while True:
        time.sleep(3)
        try:
            jid = ctx["current"]["job"]
            j = ctx["get"](jid) if jid else None
            free = shutil.disk_usage(ctx["upd"]).free
            if not j or j.get("status") != "training":
                if job and start > low:             # finished: remember the most space it took
                    m = measured()
                    m[job["kind"]] = {"bytes": start - low, "job": job["id"]}
                    (ctx["upd"] / "web" / "disk_peaks.json").write_text(json.dumps(m, indent=1))
                    cache.clear()
                job = None
            elif not job or job["id"] != jid:
                job, start, low = j, free, free
            else:
                low = min(low, free)
        except Exception:           # a missed sample must never disturb the page or the run
            continue


def attach(app, current, get, upd, jobs):
    ctx.update(current=current, get=get, upd=upd, jobs=jobs)
    app.include_router(router)
    threading.Thread(target=sampler, daemon=True).start()
