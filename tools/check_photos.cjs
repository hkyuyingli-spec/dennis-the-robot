const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const dataPath = path.join(root, "frontend", "src", "data", "herbal_kitchen.json");
const publicDir = path.join(root, "frontend", "public");
const data = JSON.parse(fs.readFileSync(dataPath, "utf8"));
const includeHerbs = process.argv.includes("--herbs");

function missingRecords(records) {
  return records.filter((record) => {
    if (!record.image) return true;
    return !fs.existsSync(path.join(publicDir, record.image.replace(/^\/+/, "")));
  });
}

const missingDishes = missingRecords(data.dishes);
const missingHerbs = includeHerbs ? missingRecords(data.herbs) : [];

if (missingDishes.length || missingHerbs.length) {
  for (const [label, records] of [
    ["dish", missingDishes],
    ["herb", missingHerbs]
  ]) {
    for (const record of records) {
      console.error(`Missing ${label} image: ${record.id} -> ${record.image || "(no image path)"}`);
    }
  }
  process.exitCode = 1;
} else if (includeHerbs) {
  console.log(`All ${data.dishes.length} dishes and ${data.herbs.length} herbs have photos`);
} else {
  console.log(`All ${data.dishes.length} dishes have photos`);
}
