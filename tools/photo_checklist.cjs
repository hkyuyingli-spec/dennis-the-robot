const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const dataPath = path.join(root, "frontend", "src", "data", "herbal_kitchen.json");
const publicDir = path.join(root, "frontend", "public");
const data = JSON.parse(fs.readFileSync(dataPath, "utf8"));

function csvCell(value) {
  return `"${String(value ?? "").replace(/"/g, '""')}"`;
}

function writeCsv(fileName, headers, rows) {
  const contents = [headers, ...rows]
    .map((row) => row.map(csvCell).join(","))
    .join("\r\n");
  fs.writeFileSync(path.join(__dirname, fileName), `${contents}\r\n`, "utf8");
}

function hasImage(record) {
  if (!record.image) return false;
  const imagePath = path.join(publicDir, record.image.replace(/^\/+/, ""));
  return fs.existsSync(imagePath);
}

function ingredientDescription(dish) {
  const ingredients = (dish.ingredients || [])
    .slice(0, 4)
    .map((ingredient) => ingredient.text?.en || ingredient.text || "")
    .filter(Boolean);
  const name = dish.name?.en || dish.id;
  return ingredients.length
    ? `${name} with ${ingredients.join(", ")}`
    : name;
}

function herbDescription(herb) {
  const name = herb.names?.en || herb.id;
  const look = herb.look?.en;
  return look ? `${name}: ${look}` : name;
}

function prompt(description) {
  return `Top-down food photo, natural window light, simple ceramic dish, neutral background, no text, no people: ${description}`;
}

const missingDishes = data.dishes.filter((dish) => !hasImage(dish));
const missingHerbs = data.herbs.filter((herb) => !hasImage(herb));

writeCsv(
  "photo_checklist.csv",
  ["file", "dish", "type", "prompt"],
  missingDishes.map((dish) => [
    dish.image || "",
    dish.id,
    dish.type || "",
    prompt(dish.photoIdea || ingredientDescription(dish))
  ])
);

writeCsv(
  "herb_photo_checklist.csv",
  ["file", "herb", "type", "prompt"],
  missingHerbs.map((herb) => [
    herb.image || "",
    herb.id,
    "herb",
    prompt(herbDescription(herb))
  ])
);

console.log(`Wrote ${missingDishes.length} dish rows to tools/photo_checklist.csv`);
console.log(`Wrote ${missingHerbs.length} herb rows to tools/herb_photo_checklist.csv`);
