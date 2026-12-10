// File sizes on the Data status storage card: binary units, as Windows Explorer shows them.
import { test } from "node:test";
import assert from "node:assert/strict";

const fmt = await import(globalThis.__pasLoad("lib/format"));

test("fmtBytes uses binary units with sensible precision", () => {
  assert.equal(fmt.fmtBytes(0), "0 B");
  assert.equal(fmt.fmtBytes(1023), "1023 B");
  assert.equal(fmt.fmtBytes(1024), "1.00 KB");
  assert.equal(fmt.fmtBytes(450401), "440 KB");
  assert.equal(fmt.fmtBytes(1787492), "1.70 MB");
  assert.equal(fmt.fmtBytes(34029360), "32.5 MB");
  assert.equal(fmt.fmtBytes(465 * 1024 * 1024), "465 MB");
  assert.equal(fmt.fmtBytes(3 * 1024 ** 4), "3.00 TB");
  assert.equal(fmt.fmtBytes(null), "-");
  assert.equal(fmt.fmtBytes(Number.NaN), "-");
});
