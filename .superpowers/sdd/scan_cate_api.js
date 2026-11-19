const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/demandInsightApi-BUyWbsAr.js", "utf8");
const re = /\/demand\/[^`]+/g;
let m;
const set = new Set();
while ((m = re.exec(s))) set.add(m[0]);
[...set].forEach((x) => {
  if (/cate|Cate|shop|Shop|class|Class|tree|Tree/i.test(x)) console.log(x);
});
console.log("---all demand---");
[...set].sort().forEach((x) => console.log(x));
