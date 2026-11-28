// node --test: the "new version available" check (Batch P2.5, owner decision Q11).
import { test } from "node:test";
import assert from "node:assert/strict";
import { currentBuild, isNewerBuild, versionUrl } from "../src/lib/version.js";

test("a different build id in version.json means a newer app is deployed", () => {
  assert.equal(isNewerBuild("abc1", { build: "abc2" }), true);
  assert.equal(isNewerBuild("abc1", { build: "abc1" }), false);
});

test("the bar never shows for the dev server, a missing or broken file", () => {
  assert.equal(isNewerBuild("dev", { build: "abc2" }), false);
  assert.equal(isNewerBuild("abc1", null), false);
  assert.equal(isNewerBuild("abc1", { build: "" }), false);
  assert.equal(isNewerBuild("abc1", "<html>"), false);
  assert.equal(currentBuild(), "dev");                   // no build id outside a Vite build
});

test("version.json is asked with a changing query, so no cache answers", () => {
  assert.equal(versionUrl(123), "/version.json?t=123");
  assert.notEqual(versionUrl(1), versionUrl(2));
});
