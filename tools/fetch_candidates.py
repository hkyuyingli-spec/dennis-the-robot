import os, sys, json, csv, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path

key = os.environ.get("PIXABAY_API_KEY")
if not key:
    sys.exit("PIXABAY_API_KEY is missing in this window. Open a NEW PowerShell window and retry.")

args = sys.argv[1:]
only = None
limit = None
if "--only" in args:
    only = set(args[args.index("--only") + 1].split(","))
if "--limit" in args:
    limit = int(args[args.index("--limit") + 1])
if only is None and limit is None:
    sys.exit("Use --only id1,id2 or --limit N")

root = Path.cwd()
data = json.loads((root / "frontend/src/data/herbal_kitchen.json").read_text(encoding="utf-8"))
out_root = Path(r"C:\photos_review")
out_root.mkdir(parents=True, exist_ok=True)
fallback = {"drink": "herbal tea", "soup": "chinese soup", "rice": "rice porridge",
            "dessert": "asian dessert", "main": "steamed dish", "side": "vegetable stir fry"}

def search(q):
    params = urllib.parse.urlencode({"key": key, "q": q, "image_type": "photo",
        "orientation": "horizontal", "per_page": 3, "safesearch": "true"})
    req = urllib.request.Request("https://pixabay.com/api/?" + params, headers={"User-Agent": "herbal-kitchen"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("hits", [])
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            sys.exit("Stopped: HTTP %d from Pixabay (key problem or rate limit)." % e.code)
        raise

credits = out_root / "credits.csv"
new_file = not credits.exists()
done = 0
with credits.open("a", newline="", encoding="utf-8") as cf:
    w = csv.writer(cf)
    if new_file:
        w.writerow(["id", "user", "page_url", "image_url"])
    for d in data["dishes"]:
        did = d["id"]
        if only and did not in only:
            continue
        if (root / "frontend/public/images" / (did + ".jpg")).exists():
            continue
        if limit is not None and done >= limit:
            break
        hits = search(d["name"]["en"])
        time.sleep(1)
        if not hits:
            hits = search(fallback.get(d.get("type"), "food"))
            time.sleep(1)
        done += 1
        if not hits:
            print(did, ": NO RESULTS")
            continue
        folder = out_root / did
        folder.mkdir(exist_ok=True)
        for i, h in enumerate(hits[:3], 1):
            req = urllib.request.Request(h["largeImageURL"], headers={"User-Agent": "herbal-kitchen"})
            with urllib.request.urlopen(req, timeout=60) as r:
                (folder / (str(i) + ".jpg")).write_bytes(r.read())
            w.writerow([did, h.get("user", ""), h.get("pageURL", ""), h["largeImageURL"]])
            time.sleep(1)
        print(did, ":", len(hits[:3]), "images")
print("Done. Review C:\\photos_review")
