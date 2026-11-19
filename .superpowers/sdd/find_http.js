const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/shared-CoBrYAwH.js", "utf8");
const exportIdx = s.lastIndexOf("export{");
const exp = s.slice(exportIdx, exportIdx + 2500);
console.log(exp);
// find Jn and $n definitions roughly
for (const name of ["Jn", "$n", "Qn"]) {
  const re = new RegExp(name + "=|function " + name.replace("$", "\\$") + "|var " + name.replace("$", "\\$"));
  console.log(name, "match", s.search(re));
}
// Y X Z Q from earlier knowledge - search near demandInsight imports usage pattern
const idx = s.indexOf("`/demand/rootKeyList`");
console.log("rootKeyList in shared?", idx);
