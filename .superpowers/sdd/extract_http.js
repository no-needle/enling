const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/shared-CoBrYAwH.js", "utf8");

// export map: find Jn and $n and D
const exp = s.match(/export\{[^}]+\}/);
console.log("export len", exp[0].length);
// find Y as Jn and Z as $n from earlier find_http
const aliases = ["Y as Jn", "Z as $n", "D as ", "as D,", "Jn,", "$n,"];
for (const a of aliases) {
  const i = exp[0].indexOf(a);
  console.log(a, i >= 0 ? "found in export" : "not in export snippet");
}

// Locate function Y and Z definitions - search for axios patterns
for (const pat of [
  "method:`get`",
  'method:"get"',
  "method:`post`",
  "paramsSerializer",
  "application/json",
  "Content-Type",
  "qs.stringify",
  "URLSearchParams",
]) {
  let idx = 0;
  let n = 0;
  while ((idx = s.indexOf(pat, idx)) !== -1 && n < 3) {
    console.log("\n===", pat, "@", idx);
    console.log(s.slice(idx - 100, idx + 200));
    idx += pat.length;
    n++;
  }
}

// Find export name binding for D - from ProductDevelopment: D as t
// Search how D is defined - likely platform helper near biplugs
const dExport = exp[0].match(/[^,{]+ as D[,}]/);
console.log("\nD export alias:", dExport);

// Find all 'as D' 
const asD = [...exp[0].matchAll(/([A-Za-z_$][\w$]*) as D/g)];
console.log("as D:", asD.map((m) => m[1]));

// If D is a short function, search platform related
const platIdx = s.indexOf("platform");
console.log("first platform @", platIdx, s.slice(platIdx, platIdx + 100));

// Search TX/TM mapping function
let idx = 0;
let n = 0;
while ((idx = s.indexOf("`TX`", idx)) !== -1 && n < 10) {
  console.log("TX@", idx, s.slice(idx - 80, idx + 100));
  idx += 4;
  n++;
}
