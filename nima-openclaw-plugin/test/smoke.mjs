// Behavior-lock smoke harness for the OpenClaw NIMA plugin.
//
// Locks the contract Pass 1 / Pass 2 / Pass 3 will mutate:
//
//   * The three modern hooks listed in openclaw.plugin.json
//     (onMessageReceived, onBeforePromptBuild, onAfterModelResponse)
//     are registered when the modern api shape is provided AND
//     all three feature flags (affect/retrieve/memorize) are on.
//   * The registered onBeforePromptBuild handler is callable —
//     i.e. invoking it on a synthetic prompt+ctx pair does not
//     throw, even with retrieveEnabled=false (no live API needed).
//
// Note: the plugin keeps a process-wide ``_registry`` Set keyed
// on ``process.pid`` (index.js:454-460) so a second call to
// ``nimaPlugin()`` in the same Node process is a silent no-op.
// We register exactly once at module top level and observe.
//
// Run:
//   node --test nima-openclaw-plugin/test/smoke.mjs

import { test, before } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);
const PLUGIN_INDEX = resolve(__dirname, "..", "index.js");

const registry = {
  onMessageReceived: [],
  onBeforePromptBuild: [],
  onAfterModelResponse: [],
  on: [],
};

const fakeApi = {
  log: { info: () => {}, warn: () => {}, debug: () => {}, error: () => {} },
  onMessageReceived: (name, handler) =>
    registry.onMessageReceived.push({ name, handler }),
  onBeforePromptBuild: (name, handler) =>
    registry.onBeforePromptBuild.push({ name, handler }),
  onAfterModelResponse: (name, handler) =>
    registry.onAfterModelResponse.push({ name, handler }),
  on: (event, handler) => registry.on.push({ event, handler }),
};

let nimaPlugin;

before(async () => {
  const mod = await import(PLUGIN_INDEX);
  // Plain-module plugin shape: default export is an object with
  // {id, name, register, activate}, matching the working
  // skill-router plugin on the same gateway. The gateway calls
  // `register(api)` and passes config via `api.pluginConfig`.
  nimaPlugin = mod.default;
  fakeApi.pluginConfig = {
    enabled: true,
    retrieveEnabled: false,   // no live API
    memorizeEnabled: true,    // exercise hook 3
    affectEnabled: true,      // exercise hook 1
    skipSubagents: true,
    skipHeartbeats: true,
  };
  nimaPlugin.register(fakeApi);
});

test("plugin module loads and exports a plain-module plugin object", () => {
  assert.equal(typeof nimaPlugin, "object", "default export must be an object");
  assert.equal(typeof nimaPlugin.register, "function",
    "default export must have a register(api) function");
  assert.equal(typeof nimaPlugin.activate, "function",
    "default export must have an activate(api) alias");
  assert.equal(nimaPlugin.id, "nima-openclaw-plugin",
    "default export must carry the manifest id");
});

test("modern api: onMessageReceived is registered", () => {
  assert.ok(
    registry.onMessageReceived.length >= 1,
    "onMessageReceived must be registered when affectEnabled=true",
  );
  assert.equal(
    typeof registry.onMessageReceived[0].handler,
    "function",
    "handler must be a function",
  );
});

test("modern api: onBeforePromptBuild is registered", () => {
  assert.ok(
    registry.onBeforePromptBuild.length >= 1,
    "onBeforePromptBuild must always be registered on the modern path",
  );
  assert.equal(
    typeof registry.onBeforePromptBuild[0].handler,
    "function",
    "handler must be a function",
  );
});

test("modern api: onAfterModelResponse is registered", () => {
  assert.ok(
    registry.onAfterModelResponse.length >= 1,
    "onAfterModelResponse must be registered when memorize/affect is on",
  );
  assert.equal(
    typeof registry.onAfterModelResponse[0].handler,
    "function",
    "handler must be a function",
  );
});

test("modern api: onBeforePromptBuild does not throw on a synthetic prompt", async () => {
  const handler = registry.onBeforePromptBuild[0].handler;

  // Mirror what OpenClaw passes in production. retrieveEnabled is
  // off so the hook does not try to reach a live API; we are
  // locking shape, not network behavior.
  const prompt = { text: "hello world", messages: [{ role: "user", content: "hello world" }] };
  const ctx = {
    conversationId: "smoke-conv-1",
    userId: "smoke-user",
    isSubagent: false,
    isHeartbeat: false,
  };

  const result = await handler(prompt, ctx);
  // Hook returns the (possibly mutated) prompt object.
  assert.ok(result, "onBeforePromptBuild must return a truthy value");
});

test("modern api: shouldSkip path returns prompt unchanged for subagent ctx", async () => {
  const handler = registry.onBeforePromptBuild[0].handler;

  const prompt = { text: "anything", messages: [{ role: "user", content: "anything" }] };
  const ctx = {
    conversationId: "smoke-conv-skip",
    userId: "smoke-user",
    isSubagent: true,   // skipSubagents=true config → must short-circuit
  };

  const result = await handler(prompt, ctx);
  assert.equal(result, prompt, "subagent ctx must return the original prompt object");
});
