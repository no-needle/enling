"use strict";

const assert = require("node:assert/strict");
const {
  AntiContentGenerator,
  getServerTime,
} = require("../generator/anti-content");

(async () => {
  const generator = new AntiContentGenerator();

  const fixedTime = 1797900336304;
  const a = generator.generate(fixedTime);
  const b = generator.generate(fixedTime);

  assert.equal(typeof a, "string");
  assert.ok(
    a.length >= 100 && a.length <= 2000,
    `unexpected length ${a.length}`,
  );
  assert.match(a, /^[A-Za-z0-9_-]+$/);
  assert.notEqual(
    a,
    b,
    "each generation should contain fresh random/state data",
  );

  const liveServerTime = await getServerTime({ fallback: false });
  assert.ok(Number.isFinite(liveServerTime) && liveServerTime > 0);
  const c = generator.generate(liveServerTime);
  assert.match(c, /^[A-Za-z0-9_-]+$/);

  console.log(
    JSON.stringify({
      ok: true,
      fixed_lengths: [a.length, b.length],
      prefix: a.slice(0, 24),
      live_server_time: liveServerTime,
      live_length: c.length,
    }),
  );

  generator.close();
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
