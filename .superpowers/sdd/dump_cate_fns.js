const fs = require("fs");
const s = fs.readFileSync(process.env.TEMP + "/common-eIaEPiHT.js", "utf8");
// print region with all category helpers
const start = s.indexOf("getChannelListByPlugin");
console.log(s.slice(start - 20, start + 900));
console.log("\n--- export map ---");
console.log(s.match(/export\{[^}]+\}/)[0]);
