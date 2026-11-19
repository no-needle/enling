const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/ProductDevelopment-Bs5uZzF3.js", "utf8");
for (const kw of ["词根", "radix", "Radix", "hasRadix", "root", "需求", "归类", "分析"]) {
  console.log("====", kw);
  let i = 0;
  let c = 0;
  while ((i = s.indexOf(kw, i)) !== -1 && c < 8) {
    console.log(s.slice(Math.max(0, i - 180), i + 220));
    console.log("---");
    i += kw.length;
    c++;
  }
}
console.log("IMPORTS");
const re = /\.\/[A-Za-z0-9._-]+\.js/g;
console.log([...new Set(s.match(re) || [])].join("\n"));
