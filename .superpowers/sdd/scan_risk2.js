const fs = require("fs");
const https = require("https");
const s = fs.readFileSync(process.env.TEMP + "/shared-CoBrYAwH.js", "utf8");

console.log("=== after case 4030 ===");
const i = s.indexOf("case 4030:");
console.log(s.slice(i, i + 400));

console.log("\n=== mutationAction / access-code ===");
for (const p of ["mutationAction", "access-code", "accessCode", "forceNetwork"]) {
  const j = s.indexOf(p);
  console.log(p, j, j >= 0 ? s.slice(j - 40, j + 120) : "");
}

// download entry index js names mentioning login
https
  .get("https://waai.ecbis.cn/?debug=off", (res) => {
    let d = "";
    res.on("data", (c) => (d += c));
    res.on("end", () => {
      const scripts = [...d.matchAll(/\/static\/js\/[^"']+\.js/g)].map((m) => m[0]);
      console.log("\nscripts sample", scripts.slice(0, 15));
      const loginish = scripts.filter((u) => /login|auth|user|guard/i.test(u));
      console.log("loginish", loginish);
    });
  })
  .on("error", (e) => console.error(e));
