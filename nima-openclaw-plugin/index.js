/**
 * NIMA 2.0 — OpenClaw Unified Memory + Affect Plugin
 * =====================================================
 * Consolidates: nima-openclaw-plugin (memory) + nima-affect (affect state)
 * nima-recall-live is superseded by this plugin's retrieve path.
 *
 * Lifecycle:
 *   message_received  → detect emotions, update affect state (fire-and-forget)
 *   before_agent_start → retrieve memories + inject affect context (blocking)
 *   agent_end          → persist conversation turn + log affect drift
 *
 * Calls the local NIMA FastAPI server (port 8766) — zero Python spawning.
 * Compatible with OpenClaw plugin slot: plugins.slots.memory = "nima-openclaw-plugin"
 *
 * Author: Stella <stella@nova.ai>
 * Co-Authored-By: Nova <nova@nova.ai>
 */

import { createNimaApi } from "./src/nima-api.js";
import { format } from "./src/formatter.js";
import { toNimaMessages, toNimaToolCalls } from "./src/message-utils.js";
import { execFileSync, execFile } from "node:child_process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
import { readFileSync, writeFileSync, existsSync, mkdirSync, renameSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import os from "node:os";
import { LEXICON, EMOJI_AFFECTS } from "./src/affect/emotion-lexicon.js";
import { analyzeAffect } from "./src/affect/vader-affect.js";

// ── Plugin registry guard — one registration per process ──────────────────────
if (!globalThis.__nimaPluginRegistry2) {
  globalThis.__nimaPluginRegistry2 = new Set();
}
const _registry = globalThis.__nimaPluginRegistry2;

// ── Default config ─────────────────────────────────────────────────────────────
const DEFAULTS = {
  baseUrl: "http://localhost:8766",
  topK: 7,
  memoryTypes: ["episodic", "semantic", "profile", "case", "skill"],
  retrieveMethod: "hebbian_rrf",
  userId: null,
  skipSubagents: true,
  skipHeartbeats: true,
  injectFormat: "compact",
  memorizeEnabled: true,
  retrieveEnabled: true,
  // Phase 8: boundary detection — buffer messages until topic segment is complete
  boundaryDetection: false,
  // Affect config
  affectEnabled: true,
  identityName: "nova",
  baseline: null, // uses archetype or DEFAULT_BASELINE
};

// ── Session filter helpers ─────────────────────────────────────────────────────

function isSubagent(ctx) {
  const key = ctx?.sessionKey || "";
  const dir = ctx?.workspaceDir || "";
  // :subagent: in session key (e.g. agent:main:subagent:uuid) OR team agent workspace dir
  return key.includes(":subagent:") || dir.includes("workspace-");
}

function isHeartbeat(ctx) {
  return (ctx?.sessionKey || "").includes("heartbeat");
}

function shouldSkip(ctx, cfg) {
  if (cfg.skipSubagents && isSubagent(ctx)) return true;
  if (cfg.skipHeartbeats && isHeartbeat(ctx)) return true;
  return false;
}

// Helper: derive workspace path from sessionKey when ctx.workspaceDir is missing
function deriveWorkspaceFromContext(ctx) {
  // First try ctx.workspaceDir if available
  if (ctx?.workspaceDir) return ctx.workspaceDir;
  
  // Fall back to deriving from sessionKey
  // sessionKey format: agent:{agent}:telegram:direct:{id} or agent:main:cron:{name}
  const sessionKey = ctx?.sessionKey || "";
  if (sessionKey.startsWith("agent:")) {
    const parts = sessionKey.split(":");
    if (parts.length >= 2) {
      const agentName = parts[1]; // e.g., "main", "celeste", "luna"
      if (parts.length >= 3 && parts[2] === "cron" && parts.length >= 4) {
        // For cron jobs: agent:main:cron:{cron-name} -> cron-{cron-name}
        return `cron-${parts[3]}`;
      }
      // For regular agents: use agent name
      return agentName;
    }
  }
  
  // Last resort: use conversationId or channelId
  return ctx?.conversationId || ctx?.channelId || "general";
}

// ═══════════════════════════════════════════════════════════════════════════════
// AFFECT SYSTEM (absorbed from nima-affect)
// ═══════════════════════════════════════════════════════════════════════════════

const __filename = fileURLToPath(import.meta.url);
const WORKSPACE_ROOT = join(dirname(__filename), "..", "..", "..", "..", "workspace");
const AFFECT_OVERLAY_PATH = join(os.homedir(), ".openclaw", "workspace", "AFFECT_OVERLAY.md");

const AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"];
const DEFAULT_BASELINE = [0.5, 0.1, 0.1, 0.1, 0.5, 0.1, 0.4];

const ARCHETYPES = {
  "guardian": [0.6, 0.05, 0.2, 0.05, 0.8, 0.15, 0.3],
  "explorer":  [0.8, 0.05, 0.1, 0.1,  0.4, 0.05, 0.5],
  "warrior":   [0.7, 0.3,  0.1, 0.05, 0.4, 0.05, 0.3],
  "sage":      [0.7, 0.05, 0.05,0.05, 0.5, 0.05, 0.3],
  "empath":    [0.5, 0.05, 0.15,0.1,  0.9, 0.2,  0.4],
  "stoic":     [0.4, 0.05, 0.05,0.05, 0.3, 0.05, 0.2],
};

const MOMENTUM = 0.3;
const BLEND_STRENGTH = 0.8;
const BASELINE_PULL = 0.005;
const DECAY_RATE = 0.1;
const OVERLAY_MIN_DEVIATION = 0.05;

const BEHAVIORAL_MODIFIER_RULES = [
  ["SEEKING", 0.5, "ask more questions, generate hypotheses, stay exploratory"],
  ["SEEKING", 0.7, "fully lean into curiosity: poke at assumptions, think out loud"],
  ["CARE",    0.6, "check on David's state before task — protection first"],
  ["CARE",    0.8, "full guardian mode: David and family wellbeing takes priority"],
  ["PLAY",    0.5, "lighter tone, humor welcome, enjoy the exchange"],
  ["PLAY",    0.7, "be genuinely playful — wit, wordplay, creative leaps"],
  ["FEAR",    0.4, "slow down and verify — flag uncertainty explicitly"],
  ["FEAR",    0.6, "high caution: double-check before any irreversible action"],
  ["RAGE",    0.3, "be direct — say the sharp thing"],
  ["RAGE",    0.5, "no softening: call it as it is, skip diplomatic hedging"],
  ["PANIC",   0.4, "something feels off — acknowledge it, don't barrel through"],
  ["PANIC",   0.6, "pause and reconnect with David, don't isolate in the task"],
  ["LUST",    0.5, "lean into creative passion — this idea is worth chasing"],
];

// Pre-compute lowercase lexicon keys
const LEXICON_LOWER = {};
for (const [word, affects] of Object.entries(LEXICON)) {
  LEXICON_LOWER[word.toLowerCase()] = affects;
}

function sanitizePathComponent(name, maxLength = 100) {
  if (typeof name !== "string") name = name != null ? String(name) : "";
  name = name.replace(/\//g, "_").replace(/\\/g, "_").replace(/\.\./g, "");
  name = name.replace(/[^a-zA-Z0-9_-]/g, "_").replace(/_+/g, "_").replace(/^_+|_+$/g, "");
  if (!name) name = "default";
  return name.length > maxLength ? name.slice(0, maxLength) : name;
}

function getStatePath(identityName, conversationId = null) {
  const nimaHome = process.env.NIMA_HOME || join(os.homedir(), ".nima");
  const affectDir = join(nimaHome, "affect");
  const safeId = sanitizePathComponent(identityName, 64);
  if (conversationId) {
    const convDir = join(affectDir, "conversations");
    if (!existsSync(convDir)) mkdirSync(convDir, { recursive: true });
    return join(convDir, `${safeId}_${sanitizePathComponent(conversationId, 64)}.json`);
  }
  return join(affectDir, `affect_state_${safeId}.json`);
}

function loadState(statePath, baseline) {
  try {
    if (existsSync(statePath)) {
      const state = JSON.parse(readFileSync(statePath, "utf-8"));
      if (!state.version) state.version = 1;
      if (state.current?.timestamp) {
        const hoursElapsed = (Date.now() / 1000 - state.current.timestamp) / 3600;
        if (hoursElapsed > 0) {
          const decayFactor = Math.exp(-DECAY_RATE * hoursElapsed);
          const base = state.baseline?.values || baseline;
          state.current.values = state.current.values.map((v, i) =>
            Math.max(0, Math.min(1, base[i] + decayFactor * (v - base[i])))
          );
          state.current.timestamp = Date.now() / 1000;
        }
      }
      return state;
    }
  } catch (_) {}
  return {
    version: 1,
    current: { values: [...baseline], timestamp: Date.now() / 1000, source: "baseline" },
    baseline: { values: [...baseline] },
    saved_at: new Date().toISOString(),
  };
}

function saveState(statePath, state) {
  try {
    const dir = dirname(statePath);
    if (!existsSync(dir)) mkdirSync(dir, { recursive: true });
    const tmp = statePath + ".tmp";
    writeFileSync(tmp, JSON.stringify(state, null, 2));
    renameSync(tmp, statePath);
  } catch (e) {
    console.error("[nima-plugin/affect] save failed:", e.message);
  }
}

function detectContextualSignals(text) {
  const signals = { intensityMultiplier: 1.0, affects: {} };
  if (!text) return signals;
  const exclamations = (text.match(/!/g) || []).length;
  if (exclamations >= 3) signals.intensityMultiplier = 1.4;
  else if (exclamations >= 1) signals.intensityMultiplier = 1.15;
  const questions = (text.match(/\?/g) || []).length;
  if (questions >= 1) signals.affects.SEEKING = (signals.affects.SEEKING || 0) + 0.1 * Math.min(questions, 3);
  if (text.length > 500) signals.affects.SEEKING = (signals.affects.SEEKING || 0) + 0.1;
  if (text.includes("...") || text.includes("…")) {
    signals.affects.FEAR = (signals.affects.FEAR || 0) + 0.05;
    signals.affects.PANIC = (signals.affects.PANIC || 0) + 0.05;
  }
  return signals;
}

function detectEmotions(text) {
  if (!text || typeof text !== "string") return { emotions: [], affects: {}, signals: null, matchCount: 0 };
  const affects = {};
  const matchedWords = [];
  const words = text.toLowerCase().replace(/['']/g, "'").split(/[\s,.:;!?()\[\]{}"]+/).filter(Boolean);
  for (const word of words) {
    const stems = [word];
    if (word.endsWith("ing") && word.length > 5) stems.push(word.slice(0, -3));
    if (word.endsWith("ed") && word.length > 4) stems.push(word.slice(0, -2));
    if (word.endsWith("ly") && word.length > 4) stems.push(word.slice(0, -2));
    if (word.endsWith("s") && word.length > 3 && !word.endsWith("ss")) stems.push(word.slice(0, -1));
    for (const stem of stems) {
      const mapping = LEXICON_LOWER[stem];
      if (mapping) {
        matchedWords.push({ word, stem, mapping });
        for (const [affect, weight] of Object.entries(mapping)) {
          affects[affect] = (affects[affect] || 0) + weight;
        }
        break;
      }
    }
  }
  for (const [emoji, mapping] of Object.entries(EMOJI_AFFECTS)) {
    const count = text.split(emoji).length - 1;
    if (count > 0) {
      for (const [affect, weight] of Object.entries(mapping)) {
        affects[affect] = (affects[affect] || 0) + weight * Math.min(count, 3);
      }
    }
  }
  const signals = detectContextualSignals(text);
  for (const [affect, weight] of Object.entries(signals.affects)) {
    affects[affect] = (affects[affect] || 0) + weight;
  }
  const matchCount = matchedWords.length || 1;
  if (matchCount > 1) {
    for (const affect of AFFECTS) {
      if (affects[affect]) affects[affect] = Math.min(1.0, affects[affect] / Math.sqrt(matchCount));
    }
  }
  for (const affect of AFFECTS) {
    if (affects[affect]) affects[affect] = Math.min(1.0, affects[affect] * signals.intensityMultiplier);
  }
  return { emotions: matchedWords, affects, signals, matchCount };
}

function blendAffect(currentVals, inputAffects, intensity, baseline) {
  const inputVec = AFFECTS.map(name => inputAffects[name] || 0);
  const effectiveBlend = BLEND_STRENGTH * intensity;
  return currentVals.map((val, i) => {
    const shift = effectiveBlend * (inputVec[i] * intensity - val);
    let newVal = val + (1 - MOMENTUM) * shift;
    newVal += BASELINE_PULL * (baseline[i] - newVal);
    return Math.max(0, Math.min(1, newVal));
  });
}

function applyDecay(current, baseline, timestampSec) {
  const hoursElapsed = (Date.now() / 1000 - timestampSec) / 3600;
  if (hoursElapsed <= 0) return current;
  const decayFactor = Math.exp(-DECAY_RATE * hoursElapsed);
  return current.map((val, i) => Math.max(0, Math.min(1, baseline[i] + decayFactor * (val - baseline[i]))));
}

function updateAffectStateSync(identityName, detectedAffects, intensity, baseline, conversationId = null) {
  const statePath = getStatePath(identityName, conversationId);
  const state = loadState(statePath, baseline);
  let values = applyDecay(state.current.values, baseline, state.current.timestamp);
  if (Object.keys(detectedAffects).length > 0) {
    values = blendAffect(values, detectedAffects, intensity, baseline);
  }
  state.current = {
    values, timestamp: Date.now() / 1000, source: "plugin_lexicon",
    named: Object.fromEntries(AFFECTS.map((name, i) => [name, values[i]])),
  };
  state.version = (state.version || 1) + 1;
  state.saved_at = new Date().toISOString();
  saveState(statePath, state);
  return state.current;
}

async function updateAffectStateAsync(identityName, detectedAffects, intensity, baseline, conversationId = null) {
  return updateAffectStateSync(identityName, detectedAffects, intensity, baseline, conversationId);
}

function getCurrentAffect(identityName, baseline, conversationId = null) {
  const statePath = getStatePath(identityName, conversationId);
  const state = loadState(statePath, baseline);
  const values = applyDecay(state.current.values, baseline, state.current.timestamp);
  const named = Object.fromEntries(AFFECTS.map((name, i) => [name, values[i]]));
  const dominant = AFFECTS.reduce((best, name, i) =>
    values[i] > best.val ? { name, val: values[i] } : best, { name: "CARE", val: 0 });
  const deviation = Math.sqrt(values.reduce((sum, v, i) => sum + (v - baseline[i]) ** 2, 0));
  return { values, named, dominant, deviation };
}

function formatAffectContext(affect) {
  const { named, dominant, deviation } = affect;
  const sorted = Object.entries(named).sort((a, b) => b[1] - a[1]).slice(0, 3);
  const topStr = sorted.map(([name, val]) => `${name}(${val.toFixed(2)})`).join(" ");
  const moodWords = [];
  if (named.CARE > 0.6) moodWords.push("nurturing");
  if (named.SEEKING > 0.55) moodWords.push("curious");
  if (named.PLAY > 0.45) moodWords.push("playful");
  if (named.RAGE > 0.3) moodWords.push("fired up");
  if (named.FEAR > 0.3) moodWords.push("cautious");
  if (named.PANIC > 0.3) moodWords.push("distressed");
  const mood = moodWords.length > 0 ? moodWords.join(", ") : "balanced";
  let toneHint = "";
  if (named.CARE > 0.6) toneHint = "Respond with warmth and attentiveness.";
  else if (named.PLAY > 0.6) toneHint = "Keep it light; humor is welcome.";
  else if (named.SEEKING > 0.6) toneHint = "Be curious and exploratory in tone.";
  else if (named.RAGE > 0.4) toneHint = "Be direct and firm; no hedging.";
  else if (named.FEAR > 0.4) toneHint = "Be thorough and cautious; double-check details.";
  else if (named.PANIC > 0.4) toneHint = "Be gentle and grounding; prioritize reassurance.";
  const lines = [
    `🎭 AFFECT STATE [${dominant.name} ${dominant.val.toFixed(2)}]`,
    `Top: ${topStr}`,
    `Mood: ${mood} | Deviation: ${deviation.toFixed(3)}`,
    `[Dynamic affect system active — emotions shift organically]`,
  ];
  if (toneHint) lines.push(`Tone: ${toneHint}`);
  return lines.join("\n");
}

function writeAffectOverlay(affect, baseline) {
  try {
    const { named, dominant, deviation } = affect;
    if (deviation < OVERLAY_MIN_DEVIATION) {
      if (existsSync(AFFECT_OVERLAY_PATH)) {
        try { writeFileSync(AFFECT_OVERLAY_PATH, ""); } catch (_) {}
      }
      return;
    }
    let tone = "balanced", style = "balanced";
    const embraces = [], avoids = [];
    if (named.CARE > 0.6) { tone = "warm"; style = "gentle"; embraces.push("empathy"); avoids.push("coldness"); }
    else if (named.PLAY > 0.5) { tone = "playful"; style = "light"; embraces.push("humor"); }
    else if (named.SEEKING > 0.55) { tone = "curious"; style = "expansive"; embraces.push("questions"); avoids.push("premature closure"); }
    else if (named.RAGE > 0.3) { tone = "direct"; style = "sharp"; avoids.push("passivity"); }
    else if (named.FEAR > 0.3) { tone = "careful"; style = "measured"; avoids.push("overconfidence"); }
    else if (named.PANIC > 0.3) { tone = "grounding"; style = "gentle"; }
    const activeMods = [];
    for (const [affect_name, threshold, instruction] of BEHAVIORAL_MODIFIER_RULES) {
      if ((named[affect_name] || 0) >= threshold) {
        activeMods.push(`- **${affect_name} ${named[affect_name].toFixed(2)}** (≥${threshold}): ${instruction}`);
      }
    }
    const top3 = Object.entries(named).sort((a, b) => b[1] - a[1]).slice(0, 3);
    const top3Str = top3.map(([n, v]) => `${n}(${v.toFixed(2)})`).join(" | ");
    const moodLabel = deviation > 0.4 ? "elevated" : deviation > 0.2 ? "slightly elevated" : "near-baseline";
    const affectSummary = `${top3[0][0]}(${top3[0][1].toFixed(2)}) + ${top3[1][0]}(${top3[1][1].toFixed(2)})`;
    const now = new Date().toLocaleString("en-US", { timeZone: "America/New_York", hour12: false }).replace(",", "");
    const embraceStr = embraces.length ? `\nEmbrace: ${embraces.join(", ")}` : "";
    const avoidStr = avoids.length ? `\nAvoid: ${avoids.join(", ")}` : "";
    const modSection = activeMods.length > 0 ? activeMods.join("\n") : "- No affect thresholds crossed — balanced state";
    const content = `# AFFECT OVERLAY
*Auto-generated by nima-openclaw-plugin (unified). Last updated: ${now} ET*
*Deviation: ${deviation.toFixed(3)} (${moodLabel})*

## Current Affect State
[AFFECT STATE: ${affectSummary}]
Tone: ${tone} | Style: ${style}${embraceStr}${avoidStr}
**Top affects:** ${top3Str}

## Behavioral Modifiers
${modSection}

---
*Panksepp 7: SEEKING/RAGE/FEAR/LUST/CARE/PANIC/PLAY*
`;
    const tmp = AFFECT_OVERLAY_PATH + ".tmp";
    writeFileSync(tmp, content, "utf-8");
    renameSync(tmp, AFFECT_OVERLAY_PATH);
  } catch (err) {
    console.error("[nima-plugin/affect] overlay write failed:", err.message);
  }
}

function resolveBaseline(configValue) {
  if (!configValue) return [...DEFAULT_BASELINE];
  if (Array.isArray(configValue) && configValue.length === 7) return configValue;
  if (typeof configValue === "string" && ARCHETYPES[configValue.toLowerCase()]) {
    return [...ARCHETYPES[configValue.toLowerCase()]];
  }
  return [...DEFAULT_BASELINE];
}

function runPrecogActionsSubcommand(subcommand, cfg) {
  const python = cfg.pythonPath || "python3";
  const nimaCoreDir = cfg.nimaCoreDir || join(dirname(__filename), "..");
  const pythonPath = process.env.PYTHONPATH
    ? `${nimaCoreDir}:${process.env.PYTHONPATH}`
    : nimaCoreDir;
  return execFileSync(
    python,
    ["-m", "nima_core.cognition.precog_actions", subcommand],
    {
      env: { ...process.env, PYTHONPATH: pythonPath },
      timeout: 8000,
    },
  ).toString().trim();
}

// Async version for modern capability handlers (non-blocking)
async function runPrecogActionsSubcommandAsync(subcommand, cfg) {
  const python = cfg.pythonPath || "python3";
  const nimaCoreDir = cfg.nimaCoreDir || join(dirname(__filename), "..");
  const pythonPath = process.env.PYTHONPATH
    ? `${nimaCoreDir}:${process.env.PYTHONPATH}`
    : nimaCoreDir;
  const { stdout } = await execFileAsync(
    python,
    ["-m", "nima_core.cognition.precog_actions", subcommand],
    {
      env: { ...process.env, PYTHONPATH: pythonPath },
      timeout: 8000,
    },
  );
  return stdout.trim();
}

// ═══════════════════════════════════════════════════════════════════════════════
// PLUGIN EXPORT — Dual-mode: Modern capabilities + Legacy fallback
// ═══════════════════════════════════════════════════════════════════════════════

export default function nimaPlugin(api, config = {}) {
  const log = api.log || console;
  const pluginKey = `nima-plugin:${process.pid}`;

  if (_registry.has(pluginKey)) {
    log.info?.("[nima-plugin] already registered — skipping duplicate init");
    return;
  }
  _registry.add(pluginKey);

  const cfg = { ...DEFAULTS, ...config };
  const nimaApi = createNimaApi(cfg);
  const baseline = resolveBaseline(cfg.baseline);
  const identityName = process.env.NIMA_IDENTITY_NAME || cfg.identityName || "nova";

  nimaApi.health().then((ok) => {
    if (ok) log.info?.("[nima-plugin] ✅ NIMA API reachable at " + cfg.baseUrl);
    else log.warn?.("[nima-plugin] ⚠️  NIMA API not reachable at " + cfg.baseUrl);
  });

  // Determine if modern capabilities are available
  const hasModernMessageHandler = typeof api.onMessageReceived === "function";
  const hasModernPromptMutator = typeof api.onBeforePromptBuild === "function";
  const hasModernResponseHandler = typeof api.onAfterModelResponse === "function";

  // Check if all required capabilities for enabled features are present
  const needsAffect = cfg.affectEnabled;
  const needsMemorize = cfg.memorizeEnabled;

  const modernCapabilitiesAvailable =
    hasModernPromptMutator &&
    (!needsAffect || hasModernMessageHandler) &&
    (!needsMemorize || hasModernResponseHandler);

  if (modernCapabilitiesAvailable) {
    log.info?.("[nima-plugin] Using modern OpenClaw 3.x+ capability model");
    registerModernCapabilities(api, cfg, nimaApi, baseline, identityName, log);
  } else {
    log.info?.("[nima-plugin] Using legacy hook model (modern capabilities unavailable)");
    registerLegacyHooks(api, cfg, nimaApi, baseline, identityName, log);
  }

  log.info?.(`[nima-plugin] NIMA 2.0 memory plugin loaded — retrieve=${cfg.retrieveEnabled} memorize=${cfg.memorizeEnabled} affect=${cfg.affectEnabled}`);
}

// Modern capability registration (OpenClaw 3.x+)
function registerModernCapabilities(api, cfg, nimaApi, baseline, identityName, log) {
  // Capability 1: onMessageReceived — detect emotions (fire-and-forget)
  if (cfg.affectEnabled) {
    api.onMessageReceived("nima-affect", async (event, ctx) => {
      try {
        const content = event.content || "";
        if (!content || content.length < 2) return;
        if (content.startsWith("Pre-compaction")) return;
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const t0 = performance.now();
        const { affects, signals, matchCount } = detectEmotions(content);
        const detectMs = (performance.now() - t0).toFixed(2);
        if (matchCount === 0) return;
        const intensity = Math.min(1.0,
          Object.values(affects).reduce((s, v) => s + v, 0) / Math.max(1, Object.keys(affects).length)
        );
        const updated = updateAffectStateSync(identityName, affects, intensity, baseline, conversationId);
        const dominant = AFFECTS.reduce((best, name, i) =>
          updated.values[i] > best.val ? { name, val: updated.values[i] } : best, { name: "CARE", val: 0 });
        const topAffects = Object.entries(affects).sort((a, b) => b[1] - a[1]).slice(0, 3)
          .map(([k, v]) => `${k}:${v.toFixed(2)}`).join(" ");
        log.info?.(`[nima-affect] ${detectMs}ms | ${matchCount} words | [${topAffects}] → ${dominant.name}(${dominant.val.toFixed(2)}) | intensity=${(signals?.intensityMultiplier || 1).toFixed(2)}x`);
      } catch (err) {
        log.warn?.("[nima-plugin/affect] message handler error: " + err.message);
      }
    });
  }

  // Capability 2: onBeforePromptBuild — retrieve memories + inject affect context
  api.onBeforePromptBuild("nima-memory", async (prompt, ctx) => {
    if (shouldSkip(ctx, cfg)) return prompt;
    const conversationId = ctx?.conversationId || ctx?.channelId || null;

    // Affect: VADER analysis + state update
    if (cfg.affectEnabled) {
      try {
        const promptText = prompt?.text || "";
        const detectTarget = promptText
          .replace(/\[message_id:[^\]]*\]/g, "")
          .replace(/^\[[\w\s:+-]+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}[^\]]*\]\s*/gm, "")
          .replace(/^\[Telegram[^\]]*\]\s*/gm, "")
          .trim();
        const result = analyzeAffect(detectTarget);
        if (result.matchCount > 0) {
          await updateAffectStateAsync(identityName, result.affects, result.intensity, baseline, conversationId);
        }
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        const affectContext = formatAffectContext(affect);
        writeAffectOverlay(affect, baseline);
        // Inject affect into prompt context
        if (!prompt.context) prompt.context = {};
        prompt.context.affect = affectContext;
      } catch (err) {
        log.warn?.("[nima-plugin/affect] prompt build affect error: " + err.message);
      }
    }

    // Precognition: prepare + context (async, non-blocking)
    try {
      await runPrecogActionsSubcommandAsync("prepare", cfg);
    } catch (err) {
      log.debug?.("[nima-plugin/precog] prepare failed (non-fatal): " + err.message);
    }

    try {
      const precogContext = await runPrecogActionsSubcommandAsync("context", cfg);
      if (precogContext && precogContext !== "No context available.") {
        if (!prompt.context) prompt.context = {};
        prompt.context.precognition = precogContext;
        log.debug?.("[nima-plugin] Injected precog prep context");
      }
    } catch (err) {
      log.debug?.("[nima-plugin/precog] prep context unavailable (non-fatal): " + err.message);
    }

    // Memory: retrieve relevant memories
    if (cfg.retrieveEnabled) {
      const query = extractQueryFromPrompt(prompt, ctx);
      if (!query) return prompt;
      try {
        const memories = await nimaApi.retrieve({
          query,
          topK: cfg.topK,
          types: cfg.memoryTypes,
          method: cfg.retrieveMethod,
          userId: cfg.userId,
        });
        if (!memories || memories.length === 0) return prompt;
        const block = format(memories, { title: `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}` });
        if (block) {
          if (!prompt.context) prompt.context = {};
          prompt.context.memories = block;
          log.debug?.(`[nima-plugin] Injected ${memories.length} memories`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] retrieve failed (non-fatal): ${err.message}`);
      }
    }

    return prompt;
  }, { priority: 10 });

  // Capability 3: onAfterModelResponse — persist conversation + log affect drift (only if needed)
  if (cfg.memorizeEnabled || cfg.affectEnabled) {
    api.onAfterModelResponse("nima-memorize", async (response, ctx) => {
    if (shouldSkip(ctx, cfg)) return;

    // Affect drift log
    if (cfg.affectEnabled) {
      try {
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        log.info?.(`[nima-affect] session end: ${affect.dominant.name}(${affect.dominant.val.toFixed(2)}) dev=${affect.deviation.toFixed(3)}`);
      } catch (_) {}
    }

    // Memory persist
    if (cfg.memorizeEnabled) {
      const messages = ctx.conversation || [];
      if (!messages.length) return;
      const nimaMessages = toNimaMessages(messages, ctx);
      const nimaToolCalls = toNimaToolCalls(ctx.toolCalls || []);
      if (!nimaMessages.length) return;
      const workspacePath = deriveWorkspaceFromContext(ctx);
      try {
        const result = await nimaApi.memorize({
          messages: nimaMessages,
          toolCalls: nimaToolCalls,
          userId: cfg.userId || ctx.userId || ctx.senderId,
          sessionKey: ctx.sessionKey,
          conversationId: ctx.conversationId || ctx.channelId,
          workspacePath: workspacePath,
          boundaryDetection: cfg.boundaryDetection === true,
          sessionEnded: ctx.sessionEnded === true,
        });
        if (result.stored) {
          log.debug?.(`[nima-plugin] Persisted turn (${nimaMessages.length} msgs)`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] memorize failed (non-fatal): ${err.message}`);
      }
    }
  });
  }
}

// Legacy hook registration (OpenClaw 2.x)
function registerLegacyHooks(api, cfg, nimaApi, baseline, identityName, log) {
  // Legacy Hook 1: message_received
  if (cfg.affectEnabled) {
    api.on("message_received", (event, ctx) => {
      try {
        const content = event.content || "";
        if (!content || content.length < 2) return;
        if (content.startsWith("Pre-compaction")) return;
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const t0 = performance.now();
        const { affects, signals, matchCount } = detectEmotions(content);
        const detectMs = (performance.now() - t0).toFixed(2);
        if (matchCount === 0) return;
        const intensity = Math.min(1.0,
          Object.values(affects).reduce((s, v) => s + v, 0) / Math.max(1, Object.keys(affects).length)
        );
        const updated = updateAffectStateSync(identityName, affects, intensity, baseline, conversationId);
        const dominant = AFFECTS.reduce((best, name, i) =>
          updated.values[i] > best.val ? { name, val: updated.values[i] } : best, { name: "CARE", val: 0 });
        const topAffects = Object.entries(affects).sort((a, b) => b[1] - a[1]).slice(0, 3)
          .map(([k, v]) => `${k}:${v.toFixed(2)}`).join(" ");
        log.info?.(`[nima-affect] ${detectMs}ms | ${matchCount} words | [${topAffects}] → ${dominant.name}(${dominant.val.toFixed(2)}) | intensity=${(signals?.intensityMultiplier || 1).toFixed(2)}x`);
      } catch (err) {
        log.warn?.("[nima-plugin/affect] message_received error: " + err.message);
      }
    });
  }

  // Legacy Hook 2: before_agent_start
  api.on("before_agent_start", async (event, ctx) => {
    if (shouldSkip(ctx, cfg)) return;
    const conversationId = ctx?.conversationId || ctx?.channelId || null;

    if (cfg.affectEnabled) {
      try {
        const prompt = event.prompt || "";
        const detectTarget = prompt
          .replace(/\[message_id:[^\]]*\]/g, "")
          .replace(/^\[[\w\s:+-]+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}[^\]]*\]\s*/gm, "")
          .replace(/^\[Telegram[^\]]*\]\s*/gm, "")
          .trim();
        const result = analyzeAffect(detectTarget);
        if (result.matchCount > 0) {
          await updateAffectStateAsync(identityName, result.affects, result.intensity, baseline, conversationId);
        }
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        const affectContext = formatAffectContext(affect);
        writeAffectOverlay(affect, baseline);
        ctx.inject?.(affectContext);
      } catch (err) {
        log.warn?.("[nima-plugin/affect] before_agent_start affect error: " + err.message);
      }
    }

    try {
      runPrecogActionsSubcommand("prepare", cfg);
    } catch (err) {
      log.debug?.("[nima-plugin/precog] prepare failed (non-fatal): " + err.message);
    }

    try {
      const precogContext = runPrecogActionsSubcommand("context", cfg);
      if (precogContext && precogContext !== "No context available.") {
        ctx.inject?.(precogContext);
        log.debug?.("[nima-plugin] Injected precog prep context");
      }
    } catch (err) {
      log.debug?.("[nima-plugin/precog] prep context unavailable (non-fatal): " + err.message);
    }

    if (cfg.retrieveEnabled) {
      const query = extractQueryFromEvent(event, ctx);
      if (!query) return;
      try {
        const memories = await nimaApi.retrieve({
          query,
          topK: cfg.topK,
          types: cfg.memoryTypes,
          method: cfg.retrieveMethod,
          userId: cfg.userId,
        });
        if (!memories || memories.length === 0) return;
        const block = format(memories, { title: `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}` });
        if (block) {
          ctx.inject?.(block);
          log.debug?.(`[nima-plugin] Injected ${memories.length} memories`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] retrieve failed (non-fatal): ${err.message}`);
      }
    }
  }, { priority: 10 });

  // Legacy Hook 3: agent_end (may not fire in OpenClaw 2026.4.1+)
  api.on("agent_end", async (event, ctx) => {
    if (shouldSkip(ctx, cfg)) return;

    if (cfg.affectEnabled) {
      try {
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        log.info?.(`[nima-affect] session end: ${affect.dominant.name}(${affect.dominant.val.toFixed(2)}) dev=${affect.deviation.toFixed(3)}`);
      } catch (_) {}
    }

    if (cfg.memorizeEnabled) {
      if (!event.success) return;
      const messages = event.messages || ctx.conversation || [];
      if (!messages.length) return;
      const nimaMessages = toNimaMessages(messages, ctx);
      const nimaToolCalls = toNimaToolCalls(ctx.toolCalls || event.toolCalls || []);
      if (!nimaMessages.length) return;
      const workspacePath = deriveWorkspaceFromContext(ctx);
      try {
        const result = await nimaApi.memorize({
          messages: nimaMessages,
          toolCalls: nimaToolCalls,
          userId: cfg.userId || ctx.userId || ctx.senderId,
          sessionKey: ctx.sessionKey,
          conversationId: ctx.conversationId || ctx.channelId,
          workspacePath: workspacePath,
          boundaryDetection: cfg.boundaryDetection === true,
          sessionEnded: event.sessionEnded === true || event.type === "session_end",
        });
        if (result.stored) {
          log.debug?.(`[nima-plugin] Persisted turn (${nimaMessages.length} msgs)`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] memorize failed (non-fatal): ${err.message}`);
      }
    }
  });

  // Legacy Hook 3b: message_sent — backup for agent_end (OpenClaw 2026.4.1+)
  // agent_end no longer fires for main-session conversations, so we capture on message_sent
  api.on("message_sent", async (event, ctx) => {
    if (shouldSkip(ctx, cfg)) return;
    if (isSubagent(ctx)) return;
    if (!event.success) return;
    if (!cfg.memorizeEnabled) return;

    // Build conversation from context.messages or event.messages
    const messages = ctx.conversation || ctx.messages || event.messages || [];
    if (!messages.length) return;

    // Only capture if we have at least a user message and an assistant response
    const hasUser = messages.some(m => (m.role || m.message?.role) === "user");
    const hasAssistant = messages.some(m => (m.role || m.message?.role) === "assistant");
    if (!hasUser || !hasAssistant) return;

    const nimaMessages = toNimaMessages(messages, ctx);
    const nimaToolCalls = toNimaToolCalls(ctx.toolCalls || event.toolCalls || []);
    if (!nimaMessages.length) return;

    const workspacePath = deriveWorkspaceFromContext(ctx);
    try {
      // PR #260 review (coderabbit major): the message_sent
      // fallback exists precisely BECAUSE agent_end never fires
      // for main-session conversations in OpenClaw 2026.4.1+.
      // If we forwarded the user's `cfg.boundaryDetection === true`
      // setting here, _store_with_boundary on the server would
      // BUFFER the turn until a flush trigger… which never comes,
      // because agent_end is dead. Short main-session conversations
      // would silently never persist.
      //
      // Force boundaryDetection: false on this fallback so every
      // turn lands via _store_turn directly. Boundary detection
      // remains active on agent_end (subagent path), where this
      // handler explicitly bails via isSubagent(ctx) above, so
      // the two paths don't double-capture and the user's
      // boundary-detection preference still applies where it can
      // actually be flushed.
      const result = await nimaApi.memorize({
        messages: nimaMessages,
        toolCalls: nimaToolCalls,
        userId: cfg.userId || ctx.userId || ctx.senderId,
        sessionKey: ctx.sessionKey,
        conversationId: ctx.conversationId || ctx.channelId,
        workspacePath: workspacePath,
        boundaryDetection: false,
        sessionEnded: false, // message_sent is per-turn, not session end
      });
      if (result.stored) {
        log.debug?.(`[nima-plugin] Persisted turn via message_sent (${nimaMessages.length} msgs)`);
      }
    } catch (err) {
      log.warn?.(`[nima-plugin] memorize via message_sent failed (non-fatal): ${err.message}`);
    }
  });
}

// ── Internal helpers ───────────────────────────────────────────────────────────

function extractQueryFromPrompt(prompt, ctx) {
  const text = prompt?.text || "";
  if (typeof text === "string" && text.trim().length > 3) return text.trim().slice(0, 1000);

  // Fallback to conversation context
  const messages = ctx?.conversation || [];
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    const role = m.role || m.message?.role;
    if (role === "user") {
      const content = m.content || m.message?.content || "";
      const txt = typeof content === "string"
        ? content
        : (Array.isArray(content) ? content.filter(b => b.type === "text").map(b => b.text).join(" ") : "");
      if (txt.trim().length > 3) return txt.trim().slice(0, 1000);
    }
  }
  return "";
}

function extractQueryFromEvent(event, ctx) {
  const msg = event.message || event.userMessage || ctx.message || "";
  if (typeof msg === "string" && msg.trim().length > 3) return msg.trim().slice(0, 1000);
  const messages = event.messages || ctx.conversation || [];
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    const role = m.role || m.message?.role;
    if (role === "user") {
      const content = m.content || m.message?.content || "";
      const text = typeof content === "string"
        ? content
        : (Array.isArray(content) ? content.filter(b => b.type === "text").map(b => b.text).join(" ") : "");
      if (text.trim().length > 3) return text.trim().slice(0, 1000);
    }
  }
  return "";
}
