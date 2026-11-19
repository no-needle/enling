const fs = require("fs");
const path = require("path");
const tmp = process.env.TEMP;
const pm = fs.readFileSync(path.join(tmp, "ProductMain-CeFjDtdo.js"), "utf8");
const pd = fs.readFileSync(path.join(tmp, "ProductDevelopment-Bs5uZzF3.js"), "utf8");

function show(s, kw, n = 6, before = 250, after = 450) {
  console.log("\n====", kw);
  let i = 0;
  let c = 0;
  while ((i = s.indexOf(kw, i)) !== -1 && c < n) {
    console.log(s.slice(Math.max(0, i - before), i + after));
    console.log("---");
    i += kw.length;
    c++;
  }
}

for (const kw of [
  "词根需求归类",
  "词根分析",
  "按词根",
  "归类",
  "getKeyWordByRoot",
  "getGoodsInfoByRoot",
  "getRootTrendByRoots",
  "rootKeyList",
  "rootKeyListByDy",
  "getDyKeyWordByRoot",
  "getDyGoodsInfoByDyRoot",
  "radixWord",
  "radix-word",
  "keyWordVoList",
]) {
  if (pm.includes(kw) || pd.includes(kw)) {
    if (pm.includes(kw)) show(pm, kw, 4, 200, 500);
    if (pd.includes(kw) && kw !== "rootKeyList") show(pd, kw, 2, 120, 300);
  } else {
    console.log("MISS", kw);
  }
}

// ProductMain import aliases from demandInsightApi
const idx = pm.indexOf("demandInsightApi");
console.log("\n==== PM import area");
console.log(pm.slice(0, 1200));
