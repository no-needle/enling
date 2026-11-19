const fs = require("fs");
const planPath = process.argv[2];
const n = process.argv[3];
const outPath = process.argv[4];
const plan = fs.readFileSync(planPath, "utf8");
const lines = plan.split(/\r?\n/);
const out = [];
let inTask = false;
let fence = false;
const startRe = new RegExp("^#+[ \\t]+Task[ \\t]+" + n + "([^0-9]|$)");
const anyTaskRe = /^#+[ \t]+Task[ \t]+[0-9]+/;
for (const line of lines) {
  if (line.startsWith("```")) fence = !fence;
  if (!fence && startRe.test(line)) {
    inTask = true;
  } else if (!fence && inTask && anyTaskRe.test(line)) {
    break;
  }
  if (inTask) out.push(line);
}
fs.writeFileSync(outPath, out.join("\n"));
console.log("wrote", outPath, out.length, "lines");
