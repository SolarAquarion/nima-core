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
import { toNimaMessages, toNimaToolCalls, subagentIdFrom, namespaceFromAgent, agentSlotFrom, resolveHumanWho } from "./src/message-utils.js";
import { execFileSync, execFile } from "node:child_process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
import { readFileSync, writeFileSync, existsSync, mkdirSync, renameSync } from "node:fs";
import { join, dirname, delimiter as pathDelimiter } from "node:path";
import { fileURLToPath } from "node:url";
import os from "node:os";
import { analyzeAffect } from "./src/affect/vader-affect.js";
// DO NOT re-import from "openclaw/plugin-sdk". An earlier attempt
// imported `{ t as definePluginEntry }` from it — but the sdk only
// exports {buildMemorySystemPromptAddition, delegateCompactionToRuntime,
// emptyPluginConfigSchema, onDiagnosticEvent, registerContextEngine}.
// `t` does not exist → `definePluginEntry` resolves to undefined →
// `export default definePluginEntry({...})` crashes at module load,
// the gateway swallows the error, no hooks register, and no memories
// store. We use the same plain-module export pattern as the working
// `skill-router` plugin on this gateway (register function + default
// object with {id, name, register, activate}) at the bottom of the
// file.

// ── LLM Affect Classification (Ollama local, VADER fallback) ─────────────────
//
// URL is derived from NIMA_LLM_BASE_URL (preferred) or NIMA_OLLAMA_BASE_URL —
// no string fallback. Model comes from NIMA_AFFECT_MODEL — no string fallback.
// When either is unset, classifyAffectLLM() returns null and the caller falls
// back to VADER. Never bake in localhost or a model name here: bots run with
// Ollama on Tailscale / cloud endpoints, and the affect classifier MUST honor
// the same base URL the rest of NIMA uses.
const _LLM_CLASSIFY_BASE = process.env.NIMA_LLM_BASE_URL || process.env.NIMA_OLLAMA_BASE_URL || null;
const LLM_CLASSIFY_URL = _LLM_CLASSIFY_BASE ? _LLM_CLASSIFY_BASE.replace(/\/$/, "") + "/chat/completions" : null;
const LLM_CLASSIFY_MODEL = process.env.NIMA_AFFECT_MODEL || null;
const LLM_CLASSIFY_TIMEOUT = 5000;
const LLM_AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"];

const LLM_AFFECT_PROMPT = `Classify the emotional content of this message using Panksepp's 7 primary affect systems. Return ONLY a JSON object with float values 0.0-1.0.

The 7 affects:
- SEEKING: curiosity, exploration, anticipation, genuine interest
- RAGE: anger, frustration, boundary violation, irritation
- FEAR: threat detection, anxiety, worry, nervousness
- LUST: desire, attraction, passion, longing
- CARE: nurturing, love, protection, gratitude, warmth
- PANIC: separation distress, grief, loss, sadness, loneliness
- PLAY: joy, humor, social bonding, excitement, fun

Rules:
- Most messages have 1-2 dominant affects and low values elsewhere
- Neutral/factual messages should have all values below 0.15
- Routine questions are NOT SEEKING unless genuinely curious
- "help me" from a user means they need CARE, not that they are caring
- Sarcasm or frustration disguised as humor = RAGE not PLAY

Message: "{TEXT}"

Respond with ONLY valid JSON:`;

async function classifyAffectLLM(text) {
  if (!text || text.length < 10) return null;
  if (!LLM_CLASSIFY_URL || !LLM_CLASSIFY_MODEL) return null;  // unconfigured → VADER fallback
  const truncated = text.length > 800 ? text.substring(0, 800) + "..." : text;
  const prompt = LLM_AFFECT_PROMPT.replace("{TEXT}", truncated.replace(/"/g, '\\"'));
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LLM_CLASSIFY_TIMEOUT);
  try {
    const resp = await fetch(LLM_CLASSIFY_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: LLM_CLASSIFY_MODEL,
        messages: [{ role: "user", content: prompt }],
        temperature: 0.1,
        max_tokens: 150,
      }),
      signal: controller.signal,
    });
    clearTimeout(timer);
    if (!resp.ok) return null;
    const data = await resp.json();
    let content = data?.choices?.[0]?.message?.content?.trim();
    if (!content) return null;
    if (content.includes("```")) {
      content = content.split("```")[1];
      if (content.startsWith("json")) content = content.substring(4);
      content = content.trim();
    }
    const parsed = JSON.parse(content);
    const affects = {};
    let maxVal = 0;
    for (const name of LLM_AFFECTS) {
      const val = Math.max(0, Math.min(1, parseFloat(parsed[name]) || 0));
      affects[name] = val;
      if (val > maxVal) maxVal = val;
    }
    const intensity = maxVal > 0 ? Math.min(1, maxVal * 1.2) : 0;
    console.debug(`[nima-affect/llm] ${Object.entries(affects).filter(([,v]) => v > 0.1).map(([k,v]) => `${k}=${v.toFixed(2)}`).join(" ")}`);
    return { affects, intensity, matchCount: 1 };
  } catch (err) {
    clearTimeout(timer);
    console.warn(`[nima-affect/llm] classification failed: ${err.message}`);
    return null;
  }
}

// ── Default config ─────────────────────────────────────────────────────────────
// baseUrl/identityName have NO string fallback. baseUrl reads NIMA_API_URL;
// identityName resolves at register() time from NIMA_IDENTITY_NAME →
// NIMA_BOT_DISPLAY_NAME → cfg.identityName. Hardcoding either bakes one bot's
// identity into infra that runs on every bot's machine.
const DEFAULTS = {
  baseUrl: process.env.NIMA_API_URL || null,
  topK: 7,
  memoryTypes: ["episodic", "semantic", "profile", "case", "skill"],
  retrieveMethod: "hebbian_rrf",
  userId: null,
  // agentId: author id written as `who` on assistant messages. Null means
  // fall back to identityName resolved at register() time. Subagent turns
  // override both via subagentIdFrom(ctx).
  agentId: null,
  skipSubagents: true,
  skipHeartbeats: true,
  injectFormat: "compact",
  memorizeEnabled: true,
  retrieveEnabled: true,
  // Phase 8: boundary detection — buffer messages until topic segment is complete
  boundaryDetection: false,
  // Affect config
  affectEnabled: true,
  identityName: null,  // resolved from env at register(); see below
  baseline: null, // uses archetype or DEFAULT_BASELINE
  // Wire Issue 1: structured context format mode ("raw" | "structured" | "hybrid" | "compact")
  formatMode: "hybrid",
  // Canonical name stamped on user-role messages (memory_nodes.who).
  // Without this, `inferSender` returns whatever ctx.userName / userId /
  // senderId happens to be set to — leading to the same human appearing
  // as "User" / "user" / "David Dorta" / "5556407150" in the same DB.
  // Resolved at register() time from NIMA_HUMAN_WHO env var, falling back
  // to NIMA_CLAUDE_CODE_HUMAN_WHO for parity with the agent-CLI hooks.
  humanWho: null,
};


/**
 * Resolve the author-id stamped on assistant-role memory rows.
 *
 * The `who` column is the dominant retrieval-disambiguation key once the
 * namespace has been collapsed to a single owner (e.g. "lilu"). For per-bot
 * deployments with subagents, the right behaviour is:
 *
 *   agent:korben:subagent:abc12345  → "korben"
 *   agent:ruby:cron:nightly         → "ruby"
 *   agent:main:telegram:direct:...  → cfg.agentId (e.g. "lilu")
 *   agent:main:subagent:xyz         → cfg.agentId (e.g. "lilu") — generic main subagent
 *   (sessionKey without agent:... ) → cfg.agentId or identityName
 *
 * The previous resolver was `subagentIdFrom(ctx) || cfg.agentId || ...`
 * which produced ids like "subagent-57ec2e92" for subagent sessions —
 * unique per session but unreadable and unstable across runs. The slot
 * name (korben/ruby/etc.) is the right grain.
 *
 * @param {object} ctx
 * @param {object} cfg
 * @param {string|null} identityName
 * @returns {string|null}
 */
function resolveAuthorId(ctx, cfg, identityName) {
  const slot = agentSlotFrom(ctx);
  if (slot && slot !== "main") {
    // Sibling-agent slot (korben, ruby, diva, vito, ...). Use the slot
    // name verbatim so retrieval can disambiguate sub-personas.
    return slot;
  }
  // main slot OR no agent: prefix at all. Fall back to the bot's own name.
  return cfg.agentId
    || identityName
    || subagentIdFrom(ctx)  // legacy fallback for very old sessionKey shapes
    || null;
}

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
    console.log(`[nima-plugin/affect] 💾 SAVED to ${statePath}`);
  } catch (e) {
    console.error("[nima-plugin/affect] save failed:", e.message);
  }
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

/**
 * Resolve which python interpreter to spawn for precognition subcommands.
 *
 * Prior versions hardcoded `python3` as the fallback. The gateway service
 * runs under launchd with a stripped PATH that resolves bare `python3` to
 * the system Apple Command Line Tools build (currently 3.9), which has no
 * `sqlean` and therefore cannot import `nima_core.storage.unified_db`.
 * That made every `briefing`/`scan` call fail loudly while the actual
 * working interpreter sat in the project venv. The chain below tries
 * known-good locations in priority order so operators don't have to set
 * pythonPath by hand on every host:
 *
 *   1. cfg.pythonPath              — explicit plugin override
 *   2. process.env.NIMA_PYTHON     — env override (set in openclaw.json env)
 *   3. <nimaCoreDir>/venv/bin/python3   (or .venv/) — project venv next to the package
 *   4. $OPENCLAW_HOME/workspace/nima-core/venv/bin/python3 — canonical install
 *   5. "python3"                   — last-resort PATH lookup
 *
 * We probe candidates with existsSync so a missing venv silently falls
 * through; broken interpreters that exist but can't import the package
 * are caught by the existing try/catch around execFileSync.
 */
function resolvePythonInterpreter(cfg, nimaCoreDir) {
  if (cfg.pythonPath) return cfg.pythonPath;
  if (process.env.NIMA_PYTHON) return process.env.NIMA_PYTHON;
  // Layout differs between platforms: Unix venvs put the interpreter at
  // `<venv>/bin/python3`, Windows venvs at `<venv>\Scripts\python.exe`.
  // Probe both shapes so the same plugin works regardless of host.
  const venvBins = process.platform === "win32"
    ? [
        ["Scripts", "python.exe"],
        ["Scripts", "python3.exe"],
      ]
    : [
        ["bin", "python3"],
      ];
  const candidates = [];
  const probeDirs = [];
  if (nimaCoreDir) {
    probeDirs.push(join(nimaCoreDir, "venv"));
    probeDirs.push(join(nimaCoreDir, ".venv"));
  }
  const openclawHome = process.env.OPENCLAW_HOME
    || join(process.env.HOME || os.homedir(), ".openclaw");
  probeDirs.push(join(openclawHome, "workspace", "nima-core", "venv"));
  probeDirs.push(join(openclawHome, "workspace", "nima-core", ".venv"));
  for (const venv of probeDirs) {
    for (const bin of venvBins) {
      candidates.push(join(venv, ...bin));
    }
  }
  for (const p of candidates) {
    if (existsSync(p)) return p;
  }
  // Last-resort PATH lookup. Windows shells typically expose `python`
  // (without the digit suffix); Unix shells expose `python3`. Honor
  // whichever matches the host so the spawn doesn't fail with
  // ENOENT just because the operator hasn't aliased one to the other.
  return process.platform === "win32" ? "python" : "python3";
}

function runPrecognitionSubcommand(subcommand, cfg) {
  const nimaCoreDir = cfg.nimaCoreDir || join(dirname(__filename), "..");
  const python = resolvePythonInterpreter(cfg, nimaCoreDir);
  const pythonPath = process.env.PYTHONPATH
    ? `${nimaCoreDir}${pathDelimiter}${process.env.PYTHONPATH}`
    : nimaCoreDir;
  return execFileSync(
    python,
    ["-m", "nima_core.precognition", subcommand],
    {
      env: { ...process.env, PYTHONPATH: pythonPath },
      timeout: 8000,
    },
  ).toString().trim();
}

// Async version for modern capability handlers (non-blocking)
async function runPrecognitionSubcommandAsync(subcommand, cfg) {
  const nimaCoreDir = cfg.nimaCoreDir || join(dirname(__filename), "..");
  const python = resolvePythonInterpreter(cfg, nimaCoreDir);
  const pythonPath = process.env.PYTHONPATH
    ? `${nimaCoreDir}${pathDelimiter}${process.env.PYTHONPATH}`
    : nimaCoreDir;
  const { stdout } = await execFileAsync(
    python,
    ["-m", "nima_core.precognition", subcommand],
    {
      env: { ...process.env, PYTHONPATH: pythonPath },
      timeout: 8000,
    },
  );
  return stdout.trim();
}

// ═══════════════════════════════════════════════════════════════════════════════
// PLUGIN EXPORT — Plain-module export pattern (CommonJS-compatible ES module)
// ═══════════════════════════════════════════════════════════════════════════════

// Plain-module export pattern — matches working skill-router plugin.
// `register(api)` is called by the gateway at load time. `activate`
// is an alias some gateway versions call instead. The default object
// carries the manifest fields for gateway discovery that don't come
// from openclaw.plugin.json.
export function register(api) {
    const log = api.log || console;
    const cfg = { ...DEFAULTS, ...(api.pluginConfig || {}) };

    // Surface configuration problems BEFORE constructing the API client.
    // createNimaApi throws when NIMA_API_URL and config.baseUrl are both
    // unset — without this pre-check the operator only sees the throw,
    // not the actionable explanation of which env var to set.
    if (!cfg.baseUrl) {
      log.error?.(
        "[nima-plugin] NIMA_API_URL is not set and config.baseUrl is empty — "
        + "memory + affect will fail. Set NIMA_API_URL in ~/.nima/.env."
      );
    }

    let identityName = process.env.NIMA_IDENTITY_NAME
      || process.env.NIMA_BOT_DISPLAY_NAME
      || cfg.identityName
      || null;

    // Resolve canonical human-author name from env / config. Used by
    // toNimaMessages to override inferSender for user-role turns.
    cfg.humanWho = process.env.NIMA_HUMAN_WHO
      || cfg.humanWho
      || process.env.NIMA_CLAUDE_CODE_HUMAN_WHO
      || null;

    if (!identityName && cfg.affectEnabled) {
      log.warn?.(
        "[nima-plugin] affect identity not set "
        + "(NIMA_IDENTITY_NAME / NIMA_BOT_DISPLAY_NAME / config.identityName all unset) "
        + "— disabling affect persistence for this gateway"
      );
      cfg.affectEnabled = false;
    }

    const nimaApi = createNimaApi(cfg);
    const baseline = resolveBaseline(cfg.baseline);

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
      log.info?.("[nima-plugin] Using legacy hook model — registering legacy hooks");
      registerLegacyHooks(api, cfg, nimaApi, baseline, identityName, log);
    }

    log.info?.(`[nima-plugin] NIMA 2.0 memory plugin loaded — retrieve=${cfg.retrieveEnabled} memorize=${cfg.memorizeEnabled} affect=${cfg.affectEnabled}`);
}

// Some gateway versions call `activate(api)` instead of `register(api)`.
// Alias keeps us compatible either way.
export const activate = register;

// Default object — matches the shape skill-router uses. The gateway
// reads `id` + `name` from here during discovery and then calls
// `register(api)` or `activate(api)`.
export default {
  id: "nima-openclaw-plugin",
  name: "NIMA Memory Plugin",
  description: "NIMA 2.0 memory + affect",
  kind: "memory",
  register,
  activate,
};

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
        const { affects, intensity, matchCount } = analyzeAffect(content);
        const detectMs = (performance.now() - t0).toFixed(2);
        if (matchCount === 0) return;
        const updated = updateAffectStateSync(identityName, affects, intensity, baseline, conversationId);
        const dominant = AFFECTS.reduce((best, name, i) =>
          updated.values[i] > best.val ? { name, val: updated.values[i] } : best, { name: "CARE", val: 0 });
        const topAffects = Object.entries(affects).sort((a, b) => b[1] - a[1]).slice(0, 3)
          .map(([k, v]) => `${k}:${v.toFixed(2)}`).join(" ");
        log.info?.(`[nima-affect] ${detectMs}ms | ${matchCount} words | [${topAffects}] → ${dominant.name}(${dominant.val.toFixed(2)})`);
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
        // LLM classification with VADER fallback
        let affectResult = null;
        if (detectTarget.length > 10) {
          affectResult = await classifyAffectLLM(detectTarget);
        }
        if (!affectResult) {
          const vaderResult = analyzeAffect(detectTarget);
          if (vaderResult.matchCount > 0) affectResult = vaderResult;
        }
        if (affectResult) {
          updateAffectStateSync(identityName, affectResult.affects, affectResult.intensity, baseline, conversationId);
        }
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        const affectContext = formatAffectContext(affect);
        writeAffectOverlay(affect, baseline);
        // Wire Issue 4: inject affect into prompt.text so LLM actually reads it
        if (!prompt.context) prompt.context = {};
        // Use affect_map to avoid overwriting structured affect context
        prompt.context.affect_map = affectContext;
        // Merge with existing affect object if present, don't overwrite
        if (typeof prompt.context.affect === "string") {
          // Already a string — keep it, affect_map has the structured data
        } else if (!prompt.context.affect) {
          prompt.context.affect = affectContext;
        }
        // Format: [Affect State] SEEKING(0.72) CARE(0.15) | FEAR(0.02) | Overall: Seeking/Active
        const affectBlock = `[Affect State] ${affect.named ? Object.entries(affect.named).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([n, v]) => `${n}(${v.toFixed(2)})`).join(" ") : ""} | Overall: ${affect.dominant?.name || "neutral"}/${affect.deviation > 0.2 ? "elevated" : "balanced"}`;
        // Wire Issue 4: prepend affectBlock to prompt.text so the LLM actually sees it
        prompt.text = affectBlock + "\n\n" + (prompt.text || "");
      } catch (err) {
        log.warn?.("[nima-plugin/affect] prompt build affect error: " + err.message);
      }
    }

    // Precognition: scan + briefing (async, non-blocking)
    try {
      await runPrecognitionSubcommandAsync("scan", cfg);
    } catch (err) {
      log.debug?.("[nima-plugin/precog] scan failed (non-fatal): " + err.message);
    }

    try {
      const precogContext = await runPrecognitionSubcommandAsync("briefing", cfg);
      if (precogContext && precogContext !== "No follow-up items to surface.") {
        if (!prompt.context) prompt.context = {};
        prompt.context.precognition = precogContext;
        // Wire Issue 5: prepend precognition to prompt.text so LLM actually reads it
        const precogBlock = `[Precognition] ${precogContext}`;
        prompt.text = precogBlock + "\n\n" + (prompt.text || "");
        log.debug?.("[nima-plugin] Injected precog briefing");
      }
    } catch (err) {
      log.debug?.("[nima-plugin/precog] briefing unavailable (non-fatal): " + err.message);
    }

    // Memory: retrieve relevant memories
    if (cfg.retrieveEnabled) {
      const query = extractQueryFromPrompt(prompt, ctx);
      if (!query) return prompt;
      try {
        // Dream insights injection disabled — statistical patterns (word frequency,
        // similarity scores) were adding noise. Re-enable after insight quality
        // is improved to LLM-generated synthesis.
        // const dreamInsights = loadDreamInsights();
        // if (dreamInsights) {
        //   if (!prompt.context) prompt.context = {};
        //   prompt.context.dreamInsights = dreamInsights;
        //   prompt.text = dreamInsights + "\n\n" + (prompt.text || "");
        //   log.debug?.("[nima-plugin] Injected dream insights");
        // }

        // nimaApi.retrieve() always returns { memories: [...], degraded: bool }
        // (see src/nima-api.js JSDoc). Unwrap to the array — pre-fix this code
        // bound the response object to `memories` and called .some() on it,
        // which never matches the expected shape and threw "memories.some is
        // not a function" on every retrieve attempt, silently disabling
        // memory injection.
        const { memories = [] } = await nimaApi.retrieve({
          query,
          topK: cfg.topK,
          types: cfg.memoryTypes,
          method: cfg.retrieveMethod,
          userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ctx.userId || ctx.senderId,
        });
        if (!memories || memories.length === 0) return prompt;
        // Wire Issue 1: pass formatMode so format() uses formatStructured internally
        const block = format(memories, {
          title: `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}`,
          formatMode: cfg.formatMode || "hybrid",
        });
        if (block) {
          if (!prompt.context) prompt.context = {};
          prompt.context.memories = block;
          log.debug?.(`[nima-plugin] Injected ${memories.length} memories (formatMode=${cfg.formatMode || "hybrid"})`);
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
      // Per-agent authorship. Subagent turns win (each subagent gets
      // its own `who`); otherwise use the explicit cfg.agentId override
      // or fall back to the persona name (identityName).
      const authorId = resolveAuthorId(ctx, cfg, identityName);
      // Per-call human attribution. resolveHumanWho widens the chain
      // beyond cfg.humanWho so multi-human gateways (shared chat,
      // family channel) can attribute each turn to the actual speaker
      // via ctx.userName/userDisplayName or NIMA_USER_MAP.
      const nimaMessages = toNimaMessages(messages, ctx, {
        agentId: authorId,
        humanWho: resolveHumanWho(ctx, cfg),
      });
      const nimaToolCalls = toNimaToolCalls(ctx.toolCalls || []);
      if (!nimaMessages.length) return;
      const workspacePath = deriveWorkspaceFromContext(ctx);
      try {
        const result = await nimaApi.memorize({
          messages: nimaMessages,
          toolCalls: nimaToolCalls,
          userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ctx.userId || ctx.senderId,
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
  // Legacy Hook 1: message_received (affect + immediate memory capture)
  api.on("message_received", async (event, ctx) => {
    log.debug?.(`[nima-plugin] 🔥 message_received ENTERED — len=${(event.content || "").length}, sessionKey=${ctx?.sessionKey?.slice(0, 8)}…`);
    try {
      const content = event.content || "";
      if (!content || content.length < 2) {
        log.info?.(`[nima-plugin] skipped — content too short`);
        return;
      }
      if (content.startsWith("Pre-compaction")) {
        log.info?.(`[nima-plugin] skipped — Pre-compaction`);
        return;
      }
      
      // Affect detection
      if (cfg.affectEnabled) {
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const t0 = performance.now();
        const { affects, intensity, matchCount } = analyzeAffect(content);
        const detectMs = (performance.now() - t0).toFixed(2);
        if (matchCount > 0) {
          log.info?.(`[nima-plugin/affect] BEFORE save — identity=${identityName}, conv=${conversationId}`);
          const updated = updateAffectStateSync(identityName, affects, intensity, baseline, conversationId);
          // `updated` is state.current (returned by updateAffectStateSync),
          // not the top-level wrapper — so `.version` is undefined here.
          // Log the persisted timestamp instead; that's a real field on
          // the current slice and proves the save happened.
          log.info?.(`[nima-plugin/affect] AFTER save — timestamp=${updated.timestamp}`);
          const dominant = AFFECTS.reduce((best, name, i) =>
            updated.values[i] > best.val ? { name, val: updated.values[i] } : best, { name: "CARE", val: 0 });
          const topAffects = Object.entries(affects).sort((a, b) => b[1] - a[1]).slice(0, 3)
            .map(([k, v]) => `${k}:${v.toFixed(2)}`).join(" ");
          log.info?.(`[nima-affect] ${detectMs}ms | ${matchCount} words | [${topAffects}] → ${dominant.name}(${dominant.val.toFixed(2)})`);
        } else {
          log.info?.(`[nima-plugin/affect] SKIPPED — matchCount=0`);
        }
      }
      
      // IMMEDIATE MEMORY CAPTURE for user messages
      if (cfg.memorizeEnabled && !shouldSkip(ctx, cfg)) {
        const msg = {
          role: "user",
          content: content,
          // Run the same canonical-name resolution chain the batch
          // toNimaMessages call uses, so this legacy immediate-capture
          // path produces the SAME `who` as the agent_end batch path.
          // resolveHumanWho prefers ctx.userName / NIMA_USER_MAP /
          // cfg.humanWho before falling through to inferSender — which
          // means the senderId / userId raw values only land as `who`
          // when nothing better is configured.
          who: resolveHumanWho(ctx, cfg),
          timestamp: Date.now()
        };
        try {
          const result = await nimaApi.memorize({
            messages: [msg],
            userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ctx.userId || ctx.senderId,
            sessionKey: ctx.sessionKey,
            conversationId: ctx.conversationId || ctx.channelId,
            workspacePath: deriveWorkspaceFromContext(ctx),
          });
          if (result.stored) {
            log.info?.(`[nima-plugin] ✅ STORED user message (ID: ${result.memory_id})`);
            ctx._nimaImmediateMemorized = true;
          }
        } catch (err) {
          log.debug?.(`[nima-plugin] immediate memorize failed: ${err.message}`);
        }
      }
    } catch (err) {
      log.warn?.("[nima-plugin] message_received error: " + err.message);
    }
  });

  // Legacy Hook 2: before_prompt_build (was before_agent_start)
  api.on("before_prompt_build", async (event, ctx) => {
    log.info?.("[nima-plugin] 🔥 before_prompt_build ENTERED");
    log.info?.("[nima-plugin] 🔥 before_agent_start ENTERED");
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
        // LLM classification with VADER fallback (legacy hook path)
        let affectResult = null;
        if (detectTarget.length > 10) {
          affectResult = await classifyAffectLLM(detectTarget);
        }
        if (!affectResult) {
          const vaderResult = analyzeAffect(detectTarget);
          if (vaderResult.matchCount > 0) affectResult = vaderResult;
        }
        if (affectResult) {
          updateAffectStateSync(identityName, affectResult.affects, affectResult.intensity, baseline, conversationId);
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
      runPrecognitionSubcommand("scan", cfg);
    } catch (err) {
      log.debug?.("[nima-plugin/precog] scan failed (non-fatal): " + err.message);
    }

    try {
      const precogContext = runPrecognitionSubcommand("briefing", cfg);
      if (precogContext && precogContext !== "No follow-up items to surface.") {
        ctx.inject?.(precogContext);
        log.debug?.("[nima-plugin] Injected precog briefing");
      }
    } catch (err) {
      log.debug?.("[nima-plugin/precog] briefing unavailable (non-fatal): " + err.message);
    }

    if (cfg.retrieveEnabled) {
      const query = extractQueryFromEvent(event, ctx);
      if (!query) return;
      try {
        // Same unwrap-into-array pattern as the modern retrieve handler — see
        // the comment block above the matching call site.
        const { memories = [] } = await nimaApi.retrieve({
          query,
          topK: cfg.topK,
          types: cfg.memoryTypes,
          method: cfg.retrieveMethod,
          userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ctx.userId || ctx.senderId,
        });
        if (!memories || memories.length === 0) return;
        const block = format(memories, { title: `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}`, formatMode: cfg.formatMode || "hybrid" });
        if (block) {
          ctx.inject?.(block);
          log.debug?.(`[nima-plugin] Injected ${memories.length} memories`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] retrieve failed (non-fatal): ${err.message}`);
      }
    }
  }, { priority: 10 });

  // Legacy Hook 3: agent_end
  api.on("agent_end", async (event, ctx) => {
    log.info?.(`[nima-plugin] 🔥 agent_end ENTERED — shouldSkip=${shouldSkip(ctx, cfg)}`);
    log.info?.(`[nima-plugin] 🔥 agent_end ENTERED — shouldSkip=${shouldSkip(ctx, cfg)}, sessionKey=${ctx?.sessionKey?.slice(0, 40)}`);
    if (shouldSkip(ctx, cfg)) return;

    if (cfg.affectEnabled) {
      try {
        const conversationId = ctx?.conversationId || ctx?.channelId || null;
        const affect = getCurrentAffect(identityName, baseline, conversationId);
        log.info?.(`[nima-affect] session end: ${affect.dominant.name}(${affect.dominant.val.toFixed(2)}) dev=${affect.deviation.toFixed(3)}`);
      } catch (_) {}
    }

    if (cfg.memorizeEnabled) {
      // DEBUG: log what we receive
      log.info?.(`[nima-plugin] agent_end fired — success=${event.success}, msgs=${(event.messages || ctx.conversation || []).length}`);
      
      // OpenClaw 2026.4.14+ does not set event.success — omitting the guard
      // ensures storage runs regardless of gateway version.
      const rawMessages = event.messages || ctx.conversation || [];
      // User messages already captured individually by message_received; skip
      // them here to avoid double-storage in the batch.
      const messages = ctx._nimaImmediateMemorized
        ? rawMessages.filter(m => m.role !== "user")
        : rawMessages;
      if (!messages.length) {
        log.debug?.(`[nima-plugin] agent_end skipped — no messages`);
        return;
      }
      // Per-agent authorship — see matching block in onAfterModelResponse.
      // Per-call resolveHumanWho mirror so agent_end matches the modern
      // path's per-turn attribution.
      const authorId = resolveAuthorId(ctx, cfg, identityName);
      const nimaMessages = toNimaMessages(messages, ctx, {
        agentId: authorId,
        humanWho: resolveHumanWho(ctx, cfg),
      });
      const nimaToolCalls = toNimaToolCalls(ctx.toolCalls || event.toolCalls || []);
      if (!nimaMessages.length) {
        log.debug?.(`[nima-plugin] agent_end skipped — no nimaMessages after conversion`);
        return;
      }
      const workspacePath = deriveWorkspaceFromContext(ctx);
      try {
        const result = await nimaApi.memorize({
          messages: nimaMessages,
          toolCalls: nimaToolCalls,
          userId: namespaceFromAgent(ctx, cfg.userIdByAgent || {}) || cfg.userId || ctx.userId || ctx.senderId,
          sessionKey: ctx.sessionKey,
          conversationId: ctx.conversationId || ctx.channelId,
          workspacePath: workspacePath,
          boundaryDetection: cfg.boundaryDetection === true,
          sessionEnded: event.sessionEnded === true || event.type === "session_end",
        });
        if (result.stored) {
          log.info?.(`[nima-plugin] ✅ STORED ${nimaMessages.length} messages (ID: ${result.memory_id})`);
        } else {
          log.debug?.(`[nima-plugin] agent_end memorize not stored — ${result.message}`);
        }
      } catch (err) {
        log.warn?.(`[nima-plugin] memorize failed (non-fatal): ${err.message}`);
      }
    }
  });
}

// ── Internal helpers ───────────────────────────────────────────────────────────

/**
 * Wire Issue 8: Load dream insights from dream consolidation output.
 * Reads ~/.nima/dreams/insights.json and patterns.json.
 * Returns formatted string or null.
 */
function loadDreamInsights() {
  try {
    const nimaHome = process.env.NIMA_HOME || join(os.homedir(), ".nima");
    const dreamsDir = join(nimaHome, "dreams");
    const insightsPath = join(dreamsDir, "insights.json");
    const patternsPath = join(dreamsDir, "patterns.json");


    if (!existsSync(insightsPath) && !existsSync(patternsPath)) {
      return null;
    }

    const lines = [];
    let count = 0;

    if (existsSync(insightsPath)) {
      try {
        const insightsData = JSON.parse(readFileSync(insightsPath, "utf-8"));
        const insights = Array.isArray(insightsData) ? insightsData : insightsData.insights || [];
        for (const insight of insights.slice(0, 3)) {
          if (insight.pattern || insight.text) {
            lines.push(`Pattern: ${insight.pattern || insight.text}`.slice(0, 150));
            count++;
          }
        }
      } catch (_) {}
    }

    if (existsSync(patternsPath)) {
      try {
        const patternsData = JSON.parse(readFileSync(patternsPath, "utf-8"));
        const patterns = Array.isArray(patternsData) ? patternsData : patternsData.patterns || [];
        for (const pat of patterns.slice(0, 2)) {
          if (pat.name || pat.description) {
            lines.push(`Recurring: ${pat.name || pat.description}`.slice(0, 150));
            count++;
          }
        }
      } catch (_) {}
    }

    if (lines.length === 0) return null;
    return `[Dream Insights] ${lines.join(" | ")}`;
  } catch (err) {
    return null;
  }
}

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
  const msg = event.message || event.userMessage || event.prompt || ctx.message || "";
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
