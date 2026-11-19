const fs = require("fs");
const path = require("path");
const temp = process.env.TEMP;
const commonUrl = "https://waai.ecbis.cn/static/js/common-eIaEPiHT.js";
const out = path.join(temp, "common-eIaEPiHT.js");

async function main() {
  if (!fs.existsSync(out) || fs.statSync(out).size < 1000) {
    const res = await fetch(commonUrl);
    const buf = Buffer.from(await res.arrayBuffer());
    fs.writeFileSync(out, buf);
    console.log("downloaded", buf.length);
  } else {
    console.log("reuse", fs.statSync(out).size);
  }
  const s = fs.readFileSync(out, "utf8");
  // export map for b and v (CategoryCascader: b as W, v as q)
  const exportMatch = s.match(/export\{([^}]+)\}/);
  if (exportMatch) {
    console.log("exports:", exportMatch[1].slice(0, 500));
  }
  // find function definitions near cateName / getCategory / category
  for (const k of [
    "cateName",
    "getCategory",
    "CategoryList",
    "categoryList",
    "searchCate",
    "cate/list",
    "getCate",
    "/cate",
    "platform",
  ]) {
    let i = 0;
    let n = 0;
    while ((i = s.indexOf(k, i)) !== -1 && n < 3) {
      console.log("\n---", k, "@", i, "---");
      console.log(s.slice(Math.max(0, i - 80), i + 160));
      i += k.length;
      n++;
    }
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
