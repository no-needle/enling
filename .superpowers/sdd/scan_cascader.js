const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/CategoryCascader-CQjHMbAc.js", "utf8");
const urls = [...s.matchAll(/`(\/[^`]+)`/g)].map((m) => m[1]);
console.log("urls:");
[...new Set(urls)].forEach((u) => console.log(u));
console.log("\nimports:");
for (const m of s.matchAll(/import\{([^}]+)\}from"([^"]+)"/g)) {
  console.log(m[2], "=>", m[1].slice(0, 120));
}
// search http helpers
for (const k of ["Jn", "$n", "getCategory", "category", "platform", "DY", "TX"]) {
  let i = 0;
  let n = 0;
  while ((i = s.indexOf(k, i)) !== -1 && n < 2) {
    console.log("\n", k, "@", i, s.slice(Math.max(0, i - 40), i + 120));
    i += k.length;
    n++;
  }
}
