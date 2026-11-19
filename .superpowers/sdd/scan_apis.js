const fs = require("fs");
const path = require("path");
const tmp = process.env.TEMP;
const read = (n) => fs.readFileSync(path.join(tmp, n), "utf8");

const d = read("demandInsightApi-BUyWbsAr.js");
console.log("==== demandInsightApi ====");
console.log(d);

console.log("\n==== sycm ====");
console.log(read("sycm-DHBVWMgQ.js"));

const pm = read("ProductMain-CeFjDtdo.js");
console.log("\n==== ProductMain size", pm.length);
for (const kw of [
  "词根",
  "归类",
  "分析",
  "radix",
  "rootkey",
  "rootKey",
  "keyWord",
  "/demand",
  "/product",
  "/radix",
  "Y(",
  "Q(",
  "Z(",
  "X(",
]) {
  const c = pm.split(kw).length - 1;
  if (c) console.log("PM", kw, c);
}

// extract API-looking strings
const urls = [...pm.matchAll(/`(\/[a-zA-Z0-9_./-]+)`/g)].map((m) => m[1]);
const urls2 = [...pm.matchAll(/"(\/[a-zA-Z0-9_./-]+)"/g)].map((m) => m[1]);
console.log("\nPM paths", [...new Set([...urls, ...urls2])].filter((u) => u.length > 3).slice(0, 80));

const pd = read("ProductDevelopment-Bs5uZzF3.js");
const pdUrls = [...pd.matchAll(/[`"](\/[a-zA-Z0-9_./-]+)[`"]/g)].map((m) => m[1]);
console.log("\nPD paths", [...new Set(pdUrls)].filter((u) => /auth|demand|product|radix|root|key|cate|shop|gpt|ai/i.test(u)));

// find Ce,ve binding near imports in PD
const idx = pd.indexOf("demandInsightApi");
console.log("\nPD around demandInsightApi import");
console.log(pd.slice(Math.max(0, idx - 200), idx + 300));
