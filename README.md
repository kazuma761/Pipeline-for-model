# Pipeline-for-model

Tools around the odometer-reading service (`odo_service_fast`). Copy these into the project folder on the GPU server
(default `/home/ahana/Desktop/project/hero`).

| Folder | What it is |
|---|---|
| `odo_update_web/` | Web page over the existing `odo_detector_update.py` / `odo_update.py`: drop a Roboflow YOLO26 export, check it, train, read the report, approve, and the fast API is switched and restarted (rolled back if it does not come up). See its README. |
| `service_patches/patch_tenths_fallback.py` | Patch for `odo_service_fast/odo_reader.py`, applied after `patch_digits_v3.py` and `patch_tenths.py`. When the drum model finds no tenths box, the wheel right of the 5 km wheels is read as the tenths wheel. |

## Quick start

```bash
cd /home/ahana/Desktop/project/hero
cp -r <this repo>/odo_update_web .
bash odo_update_web/start_web.sh          # http://127.0.0.1:8770, forward port 8770 in VS Code

cp <this repo>/service_patches/patch_tenths_fallback.py .
python patch_tenths_fallback.py           # undo: python patch_tenths_fallback.py undo
cd odo_service_fast && bash stop_fast.sh && bash start_fast.sh
```

Weights, datasets and Roboflow exports are not in this repository.
