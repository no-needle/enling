#!/usr/bin/env node
"use strict";

const readline = require("node:readline");
const { AntiContentGenerator, getServerTime } = require("./anti-content");

function parseArgs(argv) {
  const args = { serverTime: undefined, json: false, batch: false };
  for (let i = 0; i < argv.length; i += 1) {
    const value = argv[i];
    if (value === "--json") args.json = true;
    else if (value === "--batch") args.batch = true;
    else if (value === "--server-time") {
      args.serverTime = Number(argv[++i]);
    } else if (value.startsWith("--server-time=")) {
      args.serverTime = Number(value.slice("--server-time=".length));
    } else if (/^\d+$/.test(value)) {
      args.serverTime = Number(value);
    }
  }
  return args;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const generator = new AntiContentGenerator();

  if (args.batch) {
    const rl = readline.createInterface({
      input: process.stdin,
      crlfDelay: Infinity,
    });
    for await (const line of rl) {
      if (!line.trim()) continue;
      try {
        const request = JSON.parse(line);
        const serverTime =
          request.server_time !== undefined && request.server_time !== null
            ? Number(request.server_time)
            : await getServerTime();
        const antiContent = generator.generate(serverTime);
        process.stdout.write(
          `${JSON.stringify({ ok: true, server_time: serverTime, anti_content: antiContent })}\n`,
        );
      } catch (error) {
        process.stdout.write(
          `${JSON.stringify({ ok: false, error: String((error && error.message) || error) })}\n`,
        );
      }
    }
    generator.close();
    return;
  }

  const serverTime =
    args.serverTime !== undefined ? args.serverTime : await getServerTime();
  const antiContent = generator.generate(serverTime);

  if (args.json) {
    process.stdout.write(
      `${JSON.stringify({ server_time: serverTime, anti_content: antiContent })}\n`,
    );
  } else {
    process.stdout.write(`${antiContent}\n`);
  }
  generator.close();
}

main().catch((error) => {
  process.stderr.write(`${(error && error.stack) || error}\n`);
  process.exitCode = 1;
});
