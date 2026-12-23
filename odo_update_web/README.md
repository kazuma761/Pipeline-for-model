# odo_update_web

A web page over your two update scripts. It does no training itself; it runs
`odo_detector_update.py` / `odo_update.py` and shows their `report.json`.

## Install (once)

```bash
cd /home/ahana/Desktop/project/hero
unzip odo_update_web.zip            # -> hero/odo_update_web/
miniconda3/envs/internal/bin/python -m pip install python-multipart   # only if start_web.sh asks for it
bash odo_update_web/start_web.sh    # -> http://127.0.0.1:8770 on the server
```

From the laptop: VS Code → Ports → Forward a Port → 8770, then open http://localhost:8770.
Stop it with `bash odo_update_web/stop_web.sh`. It keeps running after you close VS Code.

## What each button runs

| On the page | Command |
|---|---|
| Drop zip → **Check export** | `<script> <zip> --dry-run` (detector or digits script chosen from the class names in `data.yaml`) |
| **Train** | `<script> <zip> [--stop-api] [--epochs N]` |
| **Approve & switch** | `promote <ver>` / `promote digits <ver>`, then `stop_fast.sh` + `start_fast.sh`, then waits for `/health` → `"ready": true` |
| (API not ready after the switch) | `rollback` / `rollback digits`, then restart again: the run shows "switch failed, rolled back" |
| **Undo last switch** | `rollback [digits]` + restart |
| **Restart API** | `stop_fast.sh` + `start_fast.sh` |
| **Cancel** (training) | Ctrl+C to the script; restarts the API if it is left stopped |

- One thing runs at a time; later actions wait in a queue.
- Nothing goes live without you clicking Approve.
- A version can't be approved if the live weights changed after it was trained
  (another switch or an undo): it shows "outdated", so train again.
- Uploaded zips are deleted once training finishes or you discard the run (kept after a failure or cancel, for "Train again"). Zips given as a server path are never deleted.
- Run folders and logs: `odo_update/web/jobs/`. Page log: `odo_update_web/web.log`.

## Settings (environment variables, all optional)

`ODO_PROJECT` (default `/home/ahana/Desktop/project/hero`), `ODO_PYTHON` (internal env python),
`ODO_HEALTH` (`http://127.0.0.1:8766/health`), port = first argument of `start_web.sh` (8770).
