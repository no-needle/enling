const fs = require("fs");
const temp = process.env.TEMP;
const pd = fs.readFileSync(`${temp}/ProductDevelopment-Bs5uZzF3.js`, "utf8");

// find setup locals near platform:t(U.value)
const hit = pd.indexOf("platform:t(U.value)");
console.log("context around platform:t:", pd.slice(hit - 2000, hit + 100));

// search for Ge( or platform map
for (const pat of ["Ge=", "function t(", "t=e=>", "t=(e)", "TM", "DY", "platformMap"]) {
  let idx = 0;
  let n = 0;
  while ((idx = pd.indexOf(pat, idx)) !== -1 && n < 4) {
    if (pat === "TM" || pat === "DY") {
      console.log(pat, "@", idx, pd.slice(idx - 40, idx + 50));
    } else {
      console.log(pat, "@", idx, pd.slice(idx, idx + 200));
    }
    idx += pat.length;
    n++;
  }
}

// imports that might be platform helpers
const imps = [...pd.matchAll(/import\{([^}]+)\}from"\.\/([^"]+)"/g)];
imps.forEach((m) => {
  if (/,\s*t as | t as |\{t,|,t,/.test(m[1]) || m[1].includes(" as t")) {
    console.log("import t from", m[2], ":", m[1].slice(0, 200));
  }
});
