const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/shared-CoBrYAwH.js", "utf8");

// Find how Wg codes are used
const wgi = s.indexOf("Wg.includes") >= 0 ? s.indexOf("Wg.includes") : s.indexOf("Wg.includes");
console.log("Wg.includes", s.indexOf("Wg."));
let idx = 0;
let n = 0;
while ((idx = s.indexOf("Wg", idx)) !== -1 && n < 15) {
  const snippet = s.slice(idx, idx + 80);
  if (/Wg[=.[(]/.test(snippet) || snippet.startsWith("Wg)")) {
    console.log("@", idx, snippet);
  }
  idx += 2;
  n++;
}

// search Wg usage more carefully
idx = 0;
n = 0;
while ((idx = s.indexOf("Wg", idx)) !== -1 && n < 40) {
  const ctx = s.slice(Math.max(0, idx - 30), idx + 60);
  if (ctx.includes("includes") || ctx.includes("indexOf") || ctx.includes("Set") || ctx.includes("has(")) {
    console.log("use", idx, ctx);
  }
  idx += 2;
  n++;
}

console.log("\n=== intercept response handling near 244000 ===");
console.log(s.slice(244500, 246200));

console.log("\n=== verify field ===");
idx = s.indexOf(".verify");
console.log(s.slice(idx - 120, idx + 200));

console.log("\n=== code lists names ===");
for (const name of ["zg=", "Bg=", "Vg=", "Hg=", "Ug=", "Wg="]) {
  const i = s.indexOf(name);
  console.log(name, i, s.slice(i, i + 180));
}
