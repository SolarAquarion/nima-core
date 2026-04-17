// Author-id ("who") wiring for multi-agent memory capture.
//
// Locks:
//   * subagentIdFrom(ctx) extracts a stable short id from either the
//     :subagent:<uuid> fragment in sessionKey or a workspace-<name> dir.
//   * toNimaMessages(messages, ctx, { agentId }) stamps opts.agentId
//     onto assistant messages as `who`. User messages keep their
//     inferred human sender (unchanged).
//   * Existing call shape `toNimaMessages(messages, ctx)` (no opts)
//     still works — assistants come back without `who`, preserving
//     pre-existing behavior for any caller that hasn't been updated.
//
// Run:
//   node --test nima-openclaw-plugin/test/author-who.mjs

import { test } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const MODULE_PATH = resolve(__dirname, "..", "src", "message-utils.js");

const { toNimaMessages, subagentIdFrom } = await import(MODULE_PATH);

test("subagentIdFrom extracts short id from :subagent: sessionKey", () => {
  const ctx = { sessionKey: "agent:main:subagent:abc12345-deadbeef-0001" };
  assert.equal(subagentIdFrom(ctx), "subagent-abc12345");
});

test("subagentIdFrom falls back to workspaceDir tail for team agents", () => {
  const ctx = { workspaceDir: "/tmp/.omc/workspace-luna-xyz" };
  assert.equal(subagentIdFrom(ctx), "subagent-workspace-luna-xyz");
});

test("subagentIdFrom returns null for non-subagent context", () => {
  assert.equal(subagentIdFrom({ sessionKey: "agent:main:cli:direct" }), null);
  assert.equal(subagentIdFrom({}), null);
  assert.equal(subagentIdFrom(null), null);
});

test("toNimaMessages with opts.agentId stamps assistant who", () => {
  const messages = [
    { role: "user", content: "hey" },
    { role: "assistant", content: "hello there" },
  ];
  const ctx = { userId: "lilu" };

  const out = toNimaMessages(messages, ctx, { agentId: "claude-code@lilu-mbp" });

  const byRole = Object.fromEntries(out.map((m) => [m.role, m]));
  assert.equal(byRole.user.who, "lilu", "user who must be the human");
  assert.equal(
    byRole.assistant.who,
    "claude-code@lilu-mbp",
    "assistant who must be the supplied agentId",
  );
});

test("toNimaMessages subagent case end-to-end", () => {
  const messages = [
    { role: "user", content: "delegate this" },
    { role: "assistant", content: "on it" },
  ];
  const ctx = {
    userId: "lilu",
    sessionKey: "agent:main:subagent:a1b2c3d4-ffff",
  };
  const agentId = subagentIdFrom(ctx);
  const out = toNimaMessages(messages, ctx, { agentId });

  const assistant = out.find((m) => m.role === "assistant");
  assert.equal(assistant.who, "subagent-a1b2c3d4");
});

test("toNimaMessages without opts keeps old behavior (no assistant who)", () => {
  // Regression guard: existing callers using the 2-arg signature
  // must continue to get assistant messages without `who` so we
  // do not accidentally attribute turns to an unset agent id.
  const messages = [
    { role: "user", content: "q" },
    { role: "assistant", content: "a" },
  ];
  const out = toNimaMessages(messages, { userId: "lilu" });

  const assistant = out.find((m) => m.role === "assistant");
  assert.ok(assistant, "assistant row must still be emitted");
  assert.equal(
    assistant.who,
    undefined,
    "no agentId supplied → assistant must not carry a `who`",
  );
});

test("toNimaMessages ignores empty/whitespace agentId", () => {
  const out1 = toNimaMessages(
    [{ role: "assistant", content: "hi" }],
    {},
    { agentId: "   " },
  );
  assert.equal(out1[0].who, undefined);

  const out2 = toNimaMessages(
    [{ role: "assistant", content: "hi" }],
    {},
    { agentId: "" },
  );
  assert.equal(out2[0].who, undefined);
});

test("toNimaMessages preserves explicit message.who over opts.agentId", () => {
  // If a message already carries a `who` (e.g. from an upstream
  // plugin), we must not overwrite it — authorship wins at the
  // message level.
  const messages = [
    { role: "assistant", content: "hi", who: "explicit-author" },
  ];
  const out = toNimaMessages(messages, {}, { agentId: "should-not-override" });
  assert.equal(out[0].who, "explicit-author");
});
