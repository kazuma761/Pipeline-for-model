# Tenths fallback for the fast API (needs patch_digits_v3.py and patch_tenths.py applied first).
# When the drum model finds no tenths box, the wheel right of the 5 km wheels is taken as the tenths wheel
# (it often sits lower than the row because it is half-rolled), and the old model reads its value exactly as
# patch_tenths.py does. Nothing changes when a tenths box is found, or for lcd/tft.
# Run:  python patch_tenths_fallback.py          Undo: python patch_tenths_fallback.py undo
import py_compile, shutil, sys
from pathlib import Path

READER = Path("/home/ahana/Desktop/project/hero/odo_service_fast/odo_reader.py")
BACKUP = READER.with_name("odo_reader.py.bak_before_tenths_fallback")

if len(sys.argv) > 1 and sys.argv[1] == "undo":
    shutil.copy2(BACKUP, READER)
    print(f"restored {READER} from {BACKUP.name}. Restart the API: bash stop_fast.sh && bash start_fast.sh")
    sys.exit()

GUESS_FN = '''def tenths_wheel_guess(cls, xyxy, conf):
    """Drum where no tenths box was found: the digit box on the wheel right of the 5 km wheels
    (Hero drums: 5 km wheels + tenths). It may sit up to ~1 digit-height off the row (half-rolled). None if unsure."""
    d = np.where((cls >= 1) & (cls <= 10) & (conf >= 0.35))[0]
    if len(d) < 6:
        return None
    h, yc = xyxy[d, 3] - xyxy[d, 1], (xyxy[d, 1] + xyxy[d, 3]) / 2
    hm, ym = np.median(h), np.median(yc)
    size_ok = (h > 0.75 * hm) & (h < 1.6 * hm)
    row = []
    for k in sorted(d[size_ok & (np.abs(yc - ym) < 0.5 * hm) & (conf[d] >= 0.5)], key=lambda k: xyxy[k, 0]):
        if row and xyxy[k, 0] < xyxy[row[-1], 2] - 0.5 * min(xyxy[k, 2] - xyxy[k, 0], xyxy[row[-1], 2] - xyxy[row[-1], 0]):
            if conf[k] > conf[row[-1]]:           # two boxes on one wheel: keep the surer one
                row[-1] = k
            continue
        row.append(k)
    if len(row) == 6:
        km, cand = row[:5], [row[5]]
    elif len(row) == 5:
        last = row[-1]
        km = row
        cand = [k for k, s, y in zip(d, size_ok, yc) if s and k not in row and abs(y - ym) < 1.2 * hm
                and xyxy[k, 0] > xyxy[last, 2] - 0.3 * (xyxy[last, 2] - xyxy[last, 0]) and xyxy[k, 0] - xyxy[last, 2] < 0.8 * hm]
    else:
        return None
    gaps = xyxy[km[1:], 0] - xyxy[km[:-1], 2]
    if not cand or gaps.max() > 1.0 * hm or xyxy[cand[0], 0] - xyxy[km[-1], 2] > 0.8 * hm:
        return None
    return int(max(cand, key=lambda k: conf[k]))

'''

EDITS = [
    ("\ndef clean_ocr_text", "\n" + GUESS_FN + "def clean_ocr_text"),
    ("            tenths = self._tenths_value(img, xyxy[t[conf[t].argmax()]])\n        return reading, tenths\n",
     "            tenths = self._tenths_value(img, xyxy[t[conf[t].argmax()]])\n"
     "        elif meter == \"drum\" and self.dig_old is not None:      # no tenths box: wheel right of the 5 km wheels\n"
     "            k = tenths_wheel_guess(cls, xyxy, conf)\n"
     "            if k is not None:\n"
     "                tenths = self._tenths_value(img, xyxy[k])\n"
     "        return reading, tenths\n"),
]

src = READER.read_text()
assert "_tenths_value" in src, "run patch_tenths.py first"
assert "tenths_wheel_guess" not in src, "already patched (run with 'undo' first to redo)"
new = src
for old, rep in EDITS:
    n = new.count(old)
    assert n == 1, f"expected 1 match, found {n}:\n{old}"
    new = new.replace(old, rep)

shutil.copy2(READER, BACKUP)
READER.write_text(new)
try:
    py_compile.compile(str(READER), doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(BACKUP, READER)
    raise SystemExit(f"patched file does not compile, original restored:\n{e}")
print(f"patched {READER} (backup: {BACKUP.name})")
print("Restart the API: bash stop_fast.sh && bash start_fast.sh")
