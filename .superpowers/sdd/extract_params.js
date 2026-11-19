const fs = require("fs");
const temp = process.env.TEMP;

const pd = fs.readFileSync(`${temp}/ProductDevelopment-Bs5uZzF3.js`, "utf8");
const pm = fs.readFileSync(`${temp}/ProductMain-CeFjDtdo.js`, "utf8");
const api = fs.readFileSync(`${temp}/demandInsightApi-BUyWbsAr.js`, "utf8");

console.log("=== demandInsightApi export ===");
console.log(api.match(/export\{[^}]+\}/)[0]);

console.log("\n=== ProductDevelopment demand imports ===");
const pdImp = [...pd.matchAll(/import\{([^}]+)\}from"\.\/demandInsightApi[^"]+"/g)];
pdImp.forEach((m) => console.log(m[1]));

console.log("\n=== ProductMain demand imports ===");
const pmImp = [...pm.matchAll(/import\{([^}]+)\}from"\.\/demandInsightApi[^"]+"/g)];
pmImp.forEach((m) => console.log(m[1]));

console.log("\n=== ProductDevelopment we date helper ===");
// we is used as we[c](s) near at=
const at = pd.indexOf("at=function");
console.log(pd.slice(at, at + 900));

console.log("\n=== ProductDevelopment Nt payload builder ===");
const nt = pd.indexOf("Nt=");
console.log(pd.slice(nt, nt + 700));

console.log("\n=== ProductMain kr keyword params ===");
const kr = pm.indexOf("kr=function");
console.log(pm.slice(kr, kr + 1100));

console.log("\n=== ProductMain Kr goods params ===");
const Kr = pm.indexOf("Kr=function");
console.log(pm.slice(Kr, Kr + 1200));

// find date format maps et / tt near pickTime
for (const name of ["et={", "tt={", "et={", "const et", ",et=", "tt="]) {
  const i = pm.indexOf(name);
  if (i > 0) {
    console.log(`\n=== found ${name} @ ${i} ===`);
    console.log(pm.slice(i, i + 500));
  }
}

// search for datesType formatters
const fmtIdx = pm.search(/month:\s*function|month:\s*\(|YYYYMM/);
console.log("\n=== YYYYMM context ===");
let idx = 0;
let n = 0;
while ((idx = pm.indexOf("YYYYMM", idx)) !== -1 && n < 6) {
  console.log(pm.slice(idx - 80, idx + 120));
  console.log("---");
  idx += 6;
  n++;
}
