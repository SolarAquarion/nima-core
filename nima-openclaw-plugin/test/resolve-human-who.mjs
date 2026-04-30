// Per-call canonical human-author resolution (`resolveHumanWho`).
//
// Locks:
//   * Gateway-supplied canonical name (ctx.userName / userDisplayName)
//     wins over any env-driven default.
//   * NIMA_USER_MAP looks up opaque ids (userId / senderId / from)
//     and returns the canonical name when mapped.
//   * Falls back to cfg.humanWho (env-default single-human path).
//   * Last resort is the existing inferSender heuristic ("user" et al).
//   * Bot identity (cfg.agentId / cfg.identityName) is NEVER used —
//     guarding the column-conflation bug we keep correcting.
//
// Run:
//   node --test nima-openclaw-plugin/test/resolve-human-who.mjs

import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const MODULE_PATH = resolve(__dirname, "..", "src", "message-utils.js");

const { resolveHumanWho } = await import(MODULE_PATH);

const _saved = {};
beforeEach(() => {
  _saved.NIMA_USER_MAP = process.env.NIMA_USER_MAP;
  delete process.env.NIMA_USER_MAP;
});
afterEach(() => {
  if (_saved.NIMA_USER_MAP === undefined) delete process.env.NIMA_USER_MAP;
  else process.env.NIMA_USER_MAP = _saved.NIMA_USER_MAP;
});

test("ctx.userName wins over everything else", () => {
  process.env.NIMA_USER_MAP = '{"42":"alpha"}';
  const cfg = { humanWho: "fallback-name" };
  const ctx = { userName: "explicit-name", userId: "42" };
  assert.equal(resolveHumanWho(ctx, cfg), "explicit-name");
});

test("ctx.userDisplayName wins when userName absent", () => {
  const ctx = { userDisplayName: "display-name" };
  assert.equal(resolveHumanWho(ctx, { humanWho: "ignored" }), "display-name");
});

test("blank ctx.userName falls through to map / cfg / inferSender", () => {
  const ctx = { userName: "   ", userId: "42" };
  process.env.NIMA_USER_MAP = '{"42":"mapped"}';
  assert.equal(resolveHumanWho(ctx, {}), "mapped");
});

test("NIMA_USER_MAP lookup against ctx.userId", () => {
  process.env.NIMA_USER_MAP = '{"abc":"alpha","42":"beta"}';
  assert.equal(resolveHumanWho({ userId: "abc" }, {}), "alpha");
  assert.equal(resolveHumanWho({ userId: "42" }, {}), "beta");
});

test("NIMA_USER_MAP supports numeric ids stringified", () => {
  process.env.NIMA_USER_MAP = '{"42":"alpha"}';
  // Numeric id from a gateway should still match the string key.
  assert.equal(resolveHumanWho({ userId: 42 }, {}), "alpha");
});

test("NIMA_USER_MAP falls back through senderId, then from", () => {
  process.env.NIMA_USER_MAP = '{"primary":"alpha"}';
  assert.equal(resolveHumanWho({ senderId: "primary" }, {}), "alpha");
  assert.equal(resolveHumanWho({ from: "primary" }, {}), "alpha");
});

test("unmapped opaque id falls through to cfg.humanWho", () => {
  process.env.NIMA_USER_MAP = '{"different-key":"alpha"}';
  const cfg = { humanWho: "fallback-name" };
  assert.equal(resolveHumanWho({ userId: "42" }, cfg), "fallback-name");
});

test("malformed NIMA_USER_MAP is ignored, not raised", () => {
  process.env.NIMA_USER_MAP = "not valid json";
  const cfg = { humanWho: "fallback-name" };
  assert.equal(resolveHumanWho({ userId: "42" }, cfg), "fallback-name");
});

test("malformed cfg.userMap string is ignored, not raised", () => {
  // sourcery: cfg.userMap goes through the same parsing path as the
  // env. Lock the symmetry — malformed cfg falls through cleanly,
  // same as malformed env.
  const cfg = { userMap: "still not valid", humanWho: "fallback-name" };
  assert.equal(resolveHumanWho({ userId: "42" }, cfg), "fallback-name");
});

test("non-object JSON values in NIMA_USER_MAP fall through", () => {
  // gemini/coderabbit/sourcery converged: JSON.parse can return
  // any JSON value — array, string, number, null. Only object-shaped
  // values have a meaningful key→name mapping; anything else is
  // operator misconfiguration and we degrade to the env fallback
  // rather than crashing on a missing .get / non-existent index.
  const cfg = { humanWho: "fallback-name" };
  for (const bad of ['[]', '["x","y"]', '"plain"', '42', 'null']) {
    process.env.NIMA_USER_MAP = bad;
    assert.equal(
      resolveHumanWho({ userId: "42" }, cfg),
      "fallback-name",
      `non-object JSON ${bad} should fall through to cfg.humanWho`,
    );
  }
});

test("cfg.userMap accepts an object directly (no JSON parse)", () => {
  // Operators can pass a parsed object via cfg.userMap and skip the
  // JSON round-trip. Locks the JS-native path so a future refactor
  // doesn't accidentally make string the only accepted shape.
  const cfg = { userMap: { "abc": "alpha" }, humanWho: "ignored" };
  assert.equal(resolveHumanWho({ userId: "abc" }, cfg), "alpha");
});

test("cfg.humanWho is the env-default fallback", () => {
  assert.equal(
    resolveHumanWho({}, { humanWho: "env-default" }),
    "env-default",
  );
});

test("blank cfg.humanWho falls through to inferSender", () => {
  // ctx.userName absent, no map, blank cfg → inferSender's "user" default.
  assert.equal(resolveHumanWho({}, { humanWho: "   " }), "user");
});

test("inferSender path: ctx.userName is empty but ctx.from exists", () => {
  // No map, no cfg, just ctx.from — current inferSender behavior preserved.
  assert.equal(resolveHumanWho({ from: "explicit-from" }, {}), "explicit-from");
});

test("bot identity NEVER leaks into the human's who", () => {
  // Even if cfg has agentId / identityName, they must not be returned
  // as the human's who.
  const cfg = {
    agentId: "the-bot",
    identityName: "the-bot-display",
    // humanWho deliberately unset — the resolver must NOT fall back
    // to bot fields, only to inferSender's generic default.
  };
  const result = resolveHumanWho({}, cfg);
  assert.notEqual(result, "the-bot");
  assert.notEqual(result, "the-bot-display");
});
