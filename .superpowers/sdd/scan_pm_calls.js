const fs = require("fs");
const path = require("path");
const pm = fs.readFileSync(path.join(process.env.TEMP, "ProductMain-CeFjDtdo.js"), "utf8");

// find import from demandInsightApi
const m = pm.match(/import\{([^}]+)\}from\"\.\/demandInsightApi-[^\"]+\"/);
console.log("import", m && m[0]);

// export map from demandInsightApi:
// C as x = rootKeyList
// w as A = rootKeyListByDy
// D as m = getKeyWordByRoot
// O as c = getDyKeyWordByRoot
// k as f = getGoodsInfoByRoot
// A as i = getDyGoodsInfoByDyRoot
// F as S = getRootTrendByRoots

const importClause = m ? m[1] : "";
console.log("clause", importClause);

// find usages of imported local names that map to root APIs
// Parse alias: "C as x" means local x
const aliases = {};
for (const part of importClause.split(",")) {
  const bits = part.trim().split(/\s+as\s+/);
  if (bits.length === 2) aliases[bits[1]] = bits[0];
  else if (bits.length === 1 && bits[0]) aliases[bits[0]] = bits[0];
}
console.log("aliases", aliases);

const exportMap = {
  x: "/demand/rootKeyList",
  A: "/demand/rootKeyListByDy",
  m: "/demand/getKeyWordByRoot",
  c: "/demand/getDyKeyWordByRoot",
  f: "/demand/getGoodsInfoByRoot",
  i: "/demand/getDyGoodsInfoByDyRoot",
  S: "/demand/getRootTrendByRoots",
  // also likely used nearby
  w: "/demand/getShopList",
  g: "/demand/getKeywordAnalysisTime",
};

for (const [local, remote] of Object.entries(aliases)) {
  const api = exportMap[remote] || exportMap[local] || `(export ${remote})`;
  console.log("\n#### local", local, "->", api, "count", pm.split(local + "(").length - 1);
  let i = 0;
  let c = 0;
  const needle = local + "(";
  while ((i = pm.indexOf(needle, i)) !== -1 && c < 5) {
    // skip too short identifiers false positives by checking word boundary
    const prev = pm[i - 1] || "";
    if (/[A-Za-z0-9_]/.test(prev)) {
      i += needle.length;
      continue;
    }
    console.log(pm.slice(Math.max(0, i - 220), i + 520));
    console.log("---");
    i += needle.length;
    c++;
  }
}

// also search for rootWordList payload construction
console.log("\n==== rootWordList payload contexts");
let i = 0;
let c = 0;
while ((i = pm.indexOf("rootWordList", i)) !== -1 && c < 8) {
  console.log(pm.slice(Math.max(0, i - 300), i + 500));
  console.log("---");
  i += 12;
  c++;
}

// tab names for 词根分析
console.log("\n==== lr= analysis tabs");
const lr = pm.indexOf("lr=");
console.log(pm.slice(lr, lr + 400));
