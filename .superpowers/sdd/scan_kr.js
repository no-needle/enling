const fs = require("fs");
const path = require("path");
const pm = fs.readFileSync(path.join(process.env.TEMP, "ProductMain-CeFjDtdo.js"), "utf8");

// full kr function around rootWordList + $e/Ye
const i = pm.indexOf("let re=$e");
console.log(pm.slice(i - 900, i + 900));
console.log("\n\n==== Kr goods section");
const j = pm.indexOf("let o=Xe");
console.log(pm.slice(j - 700, j + 1400));
