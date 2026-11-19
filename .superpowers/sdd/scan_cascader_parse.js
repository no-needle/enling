const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/CategoryCascader-CQjHMbAc.js", "utf8");
// DY search helper around searchDyRank
const i = s.indexOf("platform:n");
console.log("first platform:n @", i);
console.log(s.slice(i - 200, i + 500));
const j = s.indexOf("fullPath");
console.log("\nfullPath @", j);
console.log(s.slice(j - 100, j + 400));
const k = s.indexOf("firstCate");
console.log("\nfirstCate @", k);
console.log(s.slice(Math.max(0, k - 80), k + 200));
