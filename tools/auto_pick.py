import json, shutil
from pathlib import Path
from PIL import Image, ImageDraw

root = Path.cwd()
data = json.loads((root / "frontend/src/data/herbal_kitchen.json").read_text(encoding="utf-8"))
review, raw = Path(r"C:\photos_review"), Path(r"C:\photos_raw")
raw.mkdir(exist_ok=True)
picked = []
for d in data["dishes"]:
    did = d["id"]
    if d.get("image") != "/images/%s.jpg" % did: continue
    if (root / "frontend/public/images" / (did + ".jpg")).exists(): continue
    folder = review / did
    if not folder.is_dir(): continue
    best, area = None, 0
    for f in folder.glob("*.jpg"):
        with Image.open(f) as im:
            a = im.size[0] * im.size[1]
        if a > area: best, area = f, a
    if best:
        shutil.copy(best, raw / (did + ".jpg"))
        picked.append((did, raw / (did + ".jpg")))
print("Picked", len(picked), "photos (largest of 3 each)")

W, H, cols, per = 300, 200, 4, 12
for p in range(0, len(picked), per):
    chunk = picked[p:p + per]
    rows = (len(chunk) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * W, rows * (H + 20)), "white")
    dr = ImageDraw.Draw(sheet)
    for i, (did, path) in enumerate(chunk):
        with Image.open(path) as im:
            im = im.convert("RGB"); im.thumbnail((W, H))
            x, y = (i % cols) * W, (i // cols) * (H + 20)
            sheet.paste(im, (x, y + 20))
            dr.text((x + 4, y + 4), did, fill="black")
    out = review / ("contact_sheet_%d.jpg" % (p // per + 1))
    sheet.save(out, quality=85)
    print("Wrote", out)
