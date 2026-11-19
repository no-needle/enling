const fs = require("fs");
const temp = process.env.TEMP;
const pd = fs.readFileSync(`${temp}/ProductDevelopment-Bs5uZzF3.js`, "utf8");
const pm = fs.readFileSync(`${temp}/ProductMain-CeFjDtdo.js`, "utf8");

// ProductDevelopment: find where we is defined/imported
const weImp = [...pd.matchAll(/import\{([^}]*\bwe\b[^}]*)\}from"([^"]+)"/g)];
console.log("PD we imports:", weImp.map((m) => ({ from: m[2], names: m[1] })));

const etImp = [...pm.matchAll(/import\{([^}]*\bet\b[^}]*)\}from"([^"]+)"/g)];
console.log("PM et imports:", etImp.map((m) => ({ from: m[2], names: m[1] })));

const ttImp = [...pm.matchAll(/import\{([^}]*\btt\b[^}]*)\}from"([^"]+)"/g)];
console.log("PM tt imports:", ttImp.map((m) => ({ from: m[2], names: m[1] })));

// search for useDateFormat style maps in shared chunks referenced
const pdWeAssign = pd.match(/,we=([^=,]{1,40})/);
console.log("PD we assign nearby:", pd.indexOf(",we="), pd.indexOf("we="));

// look for destructuring of date helpers
for (const name of ["we,", "et,", "tt,", "{we", "{et", "{tt"]) {
  let idx = 0;
  let n = 0;
  while ((idx = pd.indexOf(name, idx)) !== -1 && n < 3) {
    console.log(`PD ${name} @ ${idx}:`, pd.slice(idx - 40, idx + 80));
    idx += name.length;
    n++;
  }
}
for (const name of [",et=", " et=", "{et:", "et={", "tt={", ",tt=", " tt="]) {
  let idx = 0;
  let n = 0;
  while ((idx = pm.indexOf(name, idx)) !== -1 && n < 3) {
    console.log(`PM ${name} @ ${idx}:`, pm.slice(idx - 60, idx + 120));
    idx += name.length;
    n++;
  }
}

// Zr.value
let idx = 0;
n = 0;
while ((idx = pm.indexOf("Zr.value", idx)) !== -1 && n < 5) {
  console.log("Zr.value @", idx, pm.slice(idx - 100, idx + 80));
  idx += 8;
  n++;
}

// Zr=
idx = pm.search(/\bZr=/);
console.log("\nZr= @", idx, pm.slice(idx, idx + 300));

// platform mapper t( in ProductDevelopment - likely local function
idx = pd.search(/function t\(|t=e=>|t=function|,t=\(/);
console.log("\nPD t mapper candidates");
const tMatches = [...pd.matchAll(/\bt=(\([^)]*\)=>[^,]{0,80}|function\([^)]*\)\{[^}]{0,120})/g)].slice(0, 5);
tMatches.forEach((m) => console.log(m[0]));

// search platform TX/TM mapping
idx = 0;
n = 0;
while ((idx = pd.indexOf("TX", idx)) !== -1 && n < 8) {
  console.log("TX@", idx, pd.slice(idx - 50, idx + 60));
  idx += 2;
  n++;
}
