const fs = require("fs");
const https = require("https");
const files = [
  "ProductDevelopment-Bs5uZzF3.js",
  "shared-CoBrYAwH.js",
].map((f) => process.env.TEMP + "/" + f);
for (const f of files) {
  if (!fs.existsSync(f)) {
    console.log("missing", f);
    continue;
  }
  const s = fs.readFileSync(f, "utf8");
  for (const k of [
    "CategoryCascader",
    "getCategory",
    "cateTree",
    "categoryTree",
    "leafCategory",
    "/cate/",
    "安睡",
  ]) {
    const i = s.indexOf(k);
    console.log(f.split(/[/\\]/).pop(), k, i);
    if (i >= 0) console.log(s.slice(i - 60, i + 160));
  }
}
