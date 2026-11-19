const { execSync } = require("child_process");
const fs = require("fs");
const [base, head, out] = process.argv.slice(2);
const opts = { cwd: "d:/spider/p1", encoding: "utf8" };
const log = execSync(`git log --oneline ${base}..${head}`, opts);
const stat = execSync(`git diff --stat ${base} ${head}`, opts);
const diff = execSync(`git diff -U10 ${base} ${head}`, opts);
const text = `# Review Package
BASE: ${base}
HEAD: ${head}

## Commits
${log}
## Diff Stat
${stat}
## Full Diff
\`\`\`diff
${diff}
\`\`\`
`;
fs.writeFileSync(out, text);
console.log("wrote", out, "bytes", Buffer.byteLength(text));
