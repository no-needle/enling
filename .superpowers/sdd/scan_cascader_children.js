const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/CategoryCascader-CQjHMbAc.js", "utf8");
for (const k of [
  "getCategoryById",
  "categoryFirstList",
  "ByPid",
  "pid",
  "lazy",
  "loadData",
  "J(",
  "W(",
  "q(",
  "G(",
  "K(",
  "H(",
  "U(",
]) {
  let i = 0;
  let n = 0;
  while ((i = s.indexOf(k, i)) !== -1 && n < 2) {
    console.log("\n===", k, "@", i, "===");
    console.log(s.slice(Math.max(0, i - 60), i + 220));
    i += k.length;
    n++;
  }
}
