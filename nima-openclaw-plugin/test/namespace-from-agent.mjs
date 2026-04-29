// namespaceFromAgent — per-agent NIMA namespace derived from sessionKey.
//
// Locks the contract used by index.js memorize+retrieve call sites:
//   userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ...
//
// The OpenClaw gateway hosts the plugin in one process serving all
// sibling agents (main, korben, ruby, vito, diva, ...). Per-workspace
// `.env` files cannot scope `process.env` per agent, so we derive the
// agent identity from `ctx.sessionKey` instead — its grammar is
// `agent:<agentId>:<rest>` (see openclaw cron run logs).
//
// Run:
//   node --test nima-openclaw-plugin/test/namespace-from-agent.mjs

import { test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const MODULE_PATH = resolve(__dirname, "..", "src", "message-utils.js");

const { namespaceFromAgent } = await import(MODULE_PATH);

test("extracts agentId from cron sessionKey", () => {
  const ctx = { sessionKey: "agent:korben:cron:nightly:run:abc123" };
  assert.equal(namespaceFromAgent(ctx), "korben");
});

test("extracts agentId from telegram sessionKey", () => {
  const ctx = { sessionKey: "agent:ruby:telegram:direct:5556407150" };
  assert.equal(namespaceFromAgent(ctx), "ruby");
});

test("mapping rewrites agentId — main → lilu pattern", () => {
  const ctx = { sessionKey: "agent:main:telegram:direct:5556407150" };
  assert.equal(
    namespaceFromAgent(ctx, { main: "lilu" }),
    "lilu"
  );
});

test("mapping passes through unmapped agentIds unchanged", () => {
  const ctx = { sessionKey: "agent:vito:cron:audit:run:xyz" };
  assert.equal(
    namespaceFromAgent(ctx, { main: "lilu" }),
    "vito"
  );
});

test("mapping with explicit empty string maps to empty (caller's fallback wins)", () => {
  // Distinguishes "not in map" (pass through) from "mapped to empty"
  // (intentional erasure → caller falls back to cfg.userId chain).
  const ctx = { sessionKey: "agent:diva:cron:run" };
  assert.equal(
    namespaceFromAgent(ctx, { diva: "" }),
    ""
  );
});

test("returns null for non-agent sessionKey (cli, hub callbacks)", () => {
  assert.equal(namespaceFromAgent({ sessionKey: "cli:direct" }), null);
  assert.equal(namespaceFromAgent({ sessionKey: "hub:webhook:incoming" }), null);
  assert.equal(namespaceFromAgent({ sessionKey: "" }), null);
});

test("returns null for missing or malformed ctx", () => {
  assert.equal(namespaceFromAgent({}), null);
  assert.equal(namespaceFromAgent(null), null);
  assert.equal(namespaceFromAgent(undefined), null);
});

test("returns null when sessionKey starts with 'agent:' but has no second segment", () => {
  // Defensive: don't match `agent::rest` or `agent:` alone.
  assert.equal(namespaceFromAgent({ sessionKey: "agent::rest" }), null);
  assert.equal(namespaceFromAgent({ sessionKey: "agent:" }), null);
});

test("subagent sessionKeys still resolve to their parent agent's namespace", () => {
  // `agent:main:subagent:abc12345-...` → namespace 'main' (or mapped),
  // because subagent identity is `who`-axis, not namespace-axis.
  // subagentIdFrom handles the `who`; namespaceFromAgent stays at the
  // parent agent slot so subagent writes pool with their parent.
  const ctx = { sessionKey: "agent:main:subagent:abc12345-deadbeef" };
  assert.equal(namespaceFromAgent(ctx), "main");
  assert.equal(namespaceFromAgent(ctx, { main: "lilu" }), "lilu");
});
