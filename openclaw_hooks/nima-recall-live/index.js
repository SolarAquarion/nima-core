/**
 * NIMA Live Recall Hook
 * ======================
 * Queries experiential memory on EVERY message via before_agent_start.
 * Lightweight: FTS5 search only (no full graph traversal), ~50-100ms.
 * 
 * Hooks:
 *   before_agent_start → query recent user message against graph → prepend memories
 * 
 * Author: NIMA Core Team
 * Date: Feb 14, 2026
 */

import { execFileSync } from "node:child_process";
import { execPython } from "../utils/async-python.js"; // Async wrapper
import { existsSync, writeFileSync, readFileSync, unlinkSync, mkdtempSync, mkdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import os from "node:os";

// Process guard - prevent multiple gateways
import { acquireGatewayLock } from "./process_guard.js";
acquireGatewayLock();

// ESM __dirname polyfill
const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const GRAPH_DB = join(os.homedir(), ".nima", "memory", "graph.sqlite");
const DEBUG_RECALL = process.env.NIMA_DEBUG_RECALL === "1" || process.env.NIMA_DEBUG_RECALL === "true";
const LADYBUG_DB = join(os.homedir(), ".nima", "memory", "ladybug.lbug");
const MAX_RESULTS = 7; // Increased from 3 for richer context
const QUERY_TIMEOUT = 10000; // 10s max — includes Voyage embedding call
const MIN_QUERY_LENGTH = 3; // Skip very short messages (was 10, lowered for testing)
const COOLDOWN_MS = 10000; // Reduced from 30s for more responsive conversations
const MAX_QUERY_CHARS = 300;
const FTS_ONLY_MODE = false; // Hybrid mode: FTS first, then Voyage if needed (uses pre-computed index)
const USE_LADYBUG = true; // LadybugDB backend (13K+ memories) — multi-word CONTAINS bug fixed

// ─── Adaptive Threshold (Trajectory Engineering) ──────────────────────────
// As context fills toward compaction ("dumb zone"), lower the push trigger
// threshold so relevant memories surface more aggressively.
// Inspired by: "The 3 Levels of Context Engineering" (Roman, 2026)

/**
 * Compute effective push-trigger threshold based on context fill level.
 * @param {number} base      - Configured base threshold (default 0.72)
 * @param {number|null} pct  - Context fill 0–1 (null = unknown → use base)
 */
function adaptiveThreshold(base, pct) {
  if (pct == null || pct < 0.50) return base;
  if (pct >= 0.85) return Math.max(0.45, base - 0.27);
  if (pct >= 0.70) return Math.max(0.52, base - 0.18);
  if (pct >= 0.55) return Math.max(0.58, base - 0.12);
  return base;
}

/**
 * Compute effective max_surfaces based on context fill level.
 * More surfaces as context approaches compaction.
 */
function adaptiveMaxSurfaces(base, pct) {
  if (pct == null || pct < 0.70) return base;
  if (pct >= 0.85) return base + 2;
  return base + 1;
}

// Session-level memory tracking for deduplication and budget
const SESSION_MEMORY_IDS = new Set();
let recallCounter = 0; // Cycles for dedup reset
const SESSION_TOKEN_BUDGET = 3000; // Max memory tokens per session (increased from 500)
const USE_COMPRESSED_FORMAT = true; // Compressed format saves ~80% tokens
let sessionTokensUsed = 0;
let lastConversationId = null; // Track conversation changes

function debugRecall(message) {
  if (DEBUG_RECALL) {
    console.error(message);
  }
}

function logRecallError(message, err) {
  const suffix = err?.message ? `: ${err.message}` : "";
  console.error(`${message}${suffix}`);
}

/**
 * Reset session state when conversation changes
 */
function resetSessionIfNeeded(conversationId) {
  if (conversationId && conversationId !== lastConversationId) {
    if (lastConversationId !== null) {
      debugRecall("[nima-recall-live] 🔄 New conversation detected, resetting session state");
    }
    SESSION_MEMORY_IDS.clear();
    sessionTokensUsed = 0;
    lastConversationId = conversationId;
  }
}

// Simple cache to avoid redundant queries
let lastQuery = "";
let lastQueryTime = 0;
let lastResult = "";
let lastBleed = null;  // Cache affect bleed too

// =============================================================================
// SECURITY: Path Sanitization
// =============================================================================

/**
 * Sanitize a string for safe use in file paths.
 * Prevents path traversal attacks (e.g., "../../etc/passwd").
 * 
 * @param {string} name - Input string (e.g., identityName, conversationId)
 * @param {number} maxLength - Maximum allowed length (default 100)
 * @returns {string} Sanitized string containing only [a-zA-Z0-9_-]
 */
function sanitizePathComponent(name, maxLength = 100) {
  if (typeof name !== "string") {
    name = name != null ? String(name) : "";
  }
  // Remove path separators and parent directory references
  name = name.replace(/\//g, "_").replace(/\\/g, "_").replace(/\.\./g, "");
  // Keep only alphanumeric, dash, underscore
  name = name.replace(/[^a-zA-Z0-9_-]/g, "_");
  // Collapse multiple underscores
  name = name.replace(/_+/g, "_");
  // Remove leading/trailing underscores
  name = name.replace(/(?:^_+)|(?:_+$)/g, "");
  // Ensure non-empty
  if (!name) name = "default";
  // Truncate if too long
  if (name.length > maxLength) name = name.slice(0, maxLength);
  return name;
}

/**
 * Sanitize FTS5 query — escape operators
 */
function sanitizeFTS5(query) {
  return query
    .replace(/["():*^~{}[\]]/g, " ")
    .replace(/\b(AND|OR|NOT|NEAR)\b/gi, " ")
    .trim()
    .split(/\s+/)
    .filter(w => w.length > 2)
    .slice(0, 8)
    .map(w => `"${w.replace(/"/g, "")}"`)
    .join(" OR ");
}

/**
 * Strip channel prefix from message (e.g., [Telegram David id:123 ...] → actual message)
 */
function stripChannelPrefix(text) {
  return text.replace(/^\[(?:Telegram|Discord|Signal|SMS|Slack|Matrix|WhatsApp|iMessage|Email)\s+[^\]]*\]\s*/i, "").trim();
}

/**
 * Strip timestamp prefix from message (e.g., [Mon 2026-02-16 21:16 EST] → actual message)
 */
function stripTimestampPrefix(text) {
  return text.replace(/^\[[A-Z][a-z]{2}\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}\s+[A-Z]{3}\]\s*/i, "").trim();
}

function shouldSkipPrompt(prompt) {
  return !prompt || typeof prompt !== "string" ||
    prompt.includes("GatewayRestart") ||
    prompt.includes("Pre-compaction memory flush") ||
    prompt.includes("HEARTBEAT_OK") ||
    prompt.includes("Read HEARTBEAT.md");
}

function shouldSkipPromptLine(line) {
  return !line ||
    line.includes("AFFECT STATE") ||
    line.includes("[Dynamic affect") ||
    line.startsWith("🎭") ||
    line.length < 10 ||
    line.startsWith("[message_id:") ||
    (line.startsWith("<media:") && !line.includes("<media:audio>")) ||
    line.startsWith("{") ||
    line.startsWith("}") ||
    (line.startsWith('"') && line.endsWith(",")) ||
    line.includes("doctorHint") ||
    line.includes("sessionKey") ||
    line.includes("[NIMA RECALL") ||
    line.includes("Conversation info (untrusted metadata)") ||
    line.includes('"sender"') ||
    line.includes('"message_id"') ||
    line.startsWith("```json") ||
    line.startsWith("```") ||
    line.includes("gateway-client");
}

function extractAudioTranscript(line) {
  if (!line.startsWith("[Audio]") && !line.includes("<media:audio>")) {
    return line;
  }
  const transcriptMatch = line.match(/Transcript:\s*(?:\[\d{2}:\d{2}[^\]]*\]\s*)+(.*)/i);
  return transcriptMatch ? transcriptMatch[1].trim() : null;
}

function normalizePromptLine(line) {
  const transcript = extractAudioTranscript(line);
  if (!transcript) {
    return null;
  }
  const cleaned = stripTimestampPrefix(stripChannelPrefix(transcript));
  return cleaned.length > 5 ? cleaned : null;
}

/**
 * Extract the user's actual message text from the prompt
 */
function extractUserMessage(prompt) {
  if (shouldSkipPrompt(prompt)) return "";

  const lines = prompt.split("\n");
  const userLines = [];

  for (let i = lines.length - 1; i >= 0 && userLines.length < 3; i--) {
    const line = lines[i].trim();
    if (shouldSkipPromptLine(line)) continue;
    const cleaned = normalizePromptLine(line);
    if (cleaned) userLines.unshift(cleaned);
  }

  return userLines.join(" ").substring(0, MAX_QUERY_CHARS);
}

// =============================================================================
// quickRecall helpers
// =============================================================================

/**
 * Try the LadybugDB backend for recall. Returns parsed JSON or null.
 */
async function tryLadybugBackend(query) {
  if (!USE_LADYBUG || !existsSync(LADYBUG_DB)) return null;

  const ladybugPath = join(os.homedir(), ".openclaw", "extensions", "nima-recall-live", "ladybug_recall.py");
  if (!existsSync(ladybugPath)) return null;

  try {
    const result = await execPython(ladybugPath, [query, "--top", String(MAX_RESULTS), "--json"], {
      timeout: QUERY_TIMEOUT,
      encoding: "utf-8",
      breakerId: "recall-ladybug"
    });

    if (result && result.trim() !== "[]") {
      debugRecall("[nima-recall-live] ✅ LadybugDB backend");
      return JSON.parse(result.trim());
    }
  } catch (err) {
    logRecallError("[nima-recall-live] LadybugDB recall failed, trying SQLite fallback", err);
  }
  return null;
}

/**
 * Resolve the best available lazy_recall script path.
 */
function resolveLazyRecallScript() {
  const scriptPath   = join(os.homedir(), ".openclaw", "extensions", "nima-recall-live", "lazy_recall.py");
  const fallbackPath = join(os.homedir(), ".openclaw", "extensions", "nima-recall-live", "lazy_recall_legacy_v2.py");
  const legacyPath   = join(os.homedir(), ".openclaw", "extensions", "nima-recall-live", "lazy_recall_legacy_v1.py");

  if (existsSync(scriptPath))   return scriptPath;
  if (existsSync(fallbackPath)) return fallbackPath;
  if (existsSync(legacyPath))   return legacyPath;
  return null;
}

/**
 * Try the SQLite / lazy_recall backend for recall. Returns parsed JSON or null.
 */
async function trySQLiteBackend(query) {
  if (!existsSync(GRAPH_DB)) {
    console.error(`[nima-recall-live] ❌ Graph DB not found at ${GRAPH_DB}`);
    return null;
  }

  const actualPath = resolveLazyRecallScript();
  if (!actualPath) {
    console.error(`[nima-recall-live] ❌ No recall script found`);
    return null;
  }

  const isV3 = actualPath.endsWith("lazy_recall.py") || actualPath.includes("lazy_recall_v3.py");
  const args = isV3
    ? [query, "--max-results", String(MAX_RESULTS), ...(FTS_ONLY_MODE ? ["--fts-only"] : [])]
    : [query];

  try {
    const result = await execPython(actualPath, args, {
      timeout: QUERY_TIMEOUT,
      encoding: "utf-8",
      breakerId: "recall-lazy"
    });

    if (!result || result.trim() === "[]") return null;
    return JSON.parse(result.trim());
  } catch (err) {
    console.error(`[nima-recall-live] Lazy recall failed: ${err.message}`);
    return null;
  }
}

/**
 * Run LAZY recall: Three-tier loading for context efficiency
 * Tier 1: Index scan (turn_ids only)
 * Tier 2: Summary load (compressed)
 * Tier 3: Full decode (on demand only)
 */
async function quickRecall(query) {
  debugRecall(`[nima-recall-live] 🚀 LAZY RECALL with: "${query.substring(0,50)}"`);

  const ladybugResult = await tryLadybugBackend(query);
  if (ladybugResult !== null) return ladybugResult;

  return trySQLiteBackend(query);
}

function buildLegacyRecallPayload(query, sanitized) {
  return {
    db_path: GRAPH_DB,
    fts_query: sanitized,
    query_text: query.substring(0, 500),
    max_results: MAX_RESULTS,
    use_embeddings: true
  };
}

function buildLegacyRecallScript() {
  return `
import json, sqlite3, sys, os, struct

def decode_vector(blob):
    if not blob: return None
    n = len(blob) // 4
    return list(struct.unpack(f'{n}f', blob))

def cosine_sim(a, b):
    if not a or not b: return 0.0
    dot = sum(x*y for x,y in zip(a,b))
    norm_a = sum(x*x for x in a)**0.5
    norm_b = sum(x*x for x in b)**0.5
    if norm_a == 0 or norm_b == 0: return 0.0
    return dot / (norm_a * norm_b)

def get_embedding(text):
    import os
    api_key = os.environ.get("VOYAGE_API_KEY")
    if not api_key:
        raise ValueError("VOYAGE_API_KEY environment variable not set")
    import voyageai
    client = voyageai.Client(api_key=api_key)
    result = client.embed([text], model="voyage-3-lite")
    return result.embeddings[0]

with open(sys.argv[1]) as f:
    params = json.load(f)

db = sqlite3.connect(params["db_path"])
db.row_factory = sqlite3.Row
results = {}

if params.get("fts_query"):
    try:
        fts_rows = db.execute("""
            SELECT n.turn_id, n.layer, n.summary, n.who, n.timestamp, n.id,
                   fts.rank as score
            FROM memory_fts fts
            JOIN memory_nodes n ON fts.rowid = n.id
            WHERE memory_fts MATCH ?
            ORDER BY fts.rank
            LIMIT ?
        """, (params["fts_query"], params["max_results"] * 5)).fetchall()
        for r in fts_rows:
            tid = r["turn_id"]
            if tid not in results:
                results[tid] = {"layers": {}, "fts_score": 0, "emb_score": 0, "timestamp": r["timestamp"], "who": r["who"], "id": r["id"]}
            results[tid]["layers"][r["layer"]] = r["summary"] or ""
            results[tid]["fts_score"] += abs(r["score"] or 0)
    except Exception:
        pass

if params.get("use_embeddings") and params.get("query_text"):
    try:
        query_vec = get_embedding(params["query_text"][:500])
        emb_rows = db.execute("""
            SELECT id, turn_id, layer, summary, who, timestamp, embedding
            FROM memory_nodes
            WHERE embedding IS NOT NULL
        """).fetchall()
        scored = []
        for r in emb_rows:
            vec = decode_vector(r["embedding"])
            sim = cosine_sim(query_vec, vec)
            if sim > 0.3:
                scored.append((sim, r))
        scored.sort(key=lambda x: x[0], reverse=True)
        for sim, r in scored[:params["max_results"] * 3]:
            tid = r["turn_id"]
            if tid not in results:
                results[tid] = {"layers": {}, "fts_score": 0, "emb_score": 0, "timestamp": r["timestamp"], "who": r["who"], "id": r["id"]}
            if r["layer"] not in results[tid]["layers"]:
                results[tid]["layers"][r["layer"]] = r["summary"] or ""
            results[tid]["emb_score"] = max(results[tid]["emb_score"], sim)
    except Exception:
        pass

for tid, r in results.items():
    fts_norm = min(r["fts_score"] / 100, 1.0) if r["fts_score"] else 0
    r["score"] = (fts_norm * 0.4) + (r["emb_score"] * 0.6)

ranked = sorted(results.values(), key=lambda t: t["score"], reverse=True)[:params["max_results"]]
output = []
for t in ranked:
    parts = []
    if t["layers"].get("input"):
        parts.append(f"In: {t['layers']['input'][:120]}")
    if t["layers"].get("output"):
        parts.append(f"Out: {t['layers']['output'][:120]}")
    if t["layers"].get("contemplation"):
        parts.append(f"Think: {t['layers']['contemplation'][:100]}")
    if parts:
        who = t.get("who", "unknown")
        output.append(f"[{who}] " + " | ".join(parts))

print(json.dumps(output))
db.close()
`;
}

function writeLegacyRecallQueryFile(tmpDir, query, sanitized) {
  const queryFile = join(tmpDir, "query.json");
  writeFileSync(queryFile, JSON.stringify(buildLegacyRecallPayload(query, sanitized)));
  return queryFile;
}

function cleanupLegacyRecallFiles(queryFile, tmpDir) {
  try {
    if (queryFile && existsSync(queryFile)) unlinkSync(queryFile);
  } catch {}
  try {
    if (tmpDir && existsSync(tmpDir)) require("fs").rmdirSync(tmpDir);
  } catch {}
}

/**
 * DEPRECATED: Old inline recall (slower, loads all embeddings)
 * Kept for fallback if lazy_recall.py fails
 */
async function quickRecallLegacy(query) {
  debugRecall(`[nima-recall-live] 🚀 LEGACY quickRecall (slower) with: "${query.substring(0,50)}"`);
  if (!existsSync(GRAPH_DB)) {
    logRecallError(`[nima-recall-live] ❌ Graph DB not found at ${GRAPH_DB}`);
    return null;
  }
  
  const sanitized = sanitizeFTS5(query);
  if (!sanitized && !query) return null;
  
  const tmpDir = mkdtempSync(join(os.tmpdir(), "nima-recall-live-"));
  let queryFile = null;
  try {
    queryFile = writeLegacyRecallQueryFile(tmpDir, query, sanitized);
    const result = await execPython("python3", ["-c", buildLegacyRecallScript(), queryFile], {
      timeout: QUERY_TIMEOUT,
      encoding: "utf-8",
      breakerId: "recall-legacy"
    });
    
    return JSON.parse(result.trim());
  } catch (err) {
    logRecallError("[nima-recall-live] Query failed", err);
    return null;
  } finally {
    cleanupLegacyRecallFiles(queryFile, tmpDir);
  }
}

// =============================================================================
// formatMemories helpers
// =============================================================================

/**
 * Check if session token budget is exhausted.
 * Returns true if we should skip injection.
 */
function isTokenBudgetExhausted() {
  if (sessionTokensUsed >= SESSION_TOKEN_BUDGET) {
    if (DEBUG_RECALL) console.error(`[nima-recall-live] ⚠️ Session token budget exhausted (${sessionTokensUsed}/${SESSION_TOKEN_BUDGET})`);
    return true;
  }
  return false;
}

/**
 * Filter out memories already injected this session (dedup).
 * Adds new IDs to SESSION_MEMORY_IDS as a side-effect.
 */
function deduplicateMemories(memories) {
  const newMemories = [];
  for (const m of memories) {
    const id = m.id || m.turn_id || m.summary?.slice(0, 50);
    if (id && !SESSION_MEMORY_IDS.has(id)) {
      SESSION_MEMORY_IDS.add(id);
      newMemories.push(m);
    }
  }
  return newMemories;
}

/**
 * Format memories in compressed format (~80% token savings).
 */
function formatCompressed(newMemories) {
  const lines = newMemories.map(m => {
    const who = m.who || "unknown";
    const summary = (m.summary || m.text || "").slice(0, 80);
    return `[${who}] ${summary}`;
  });
  const compressed = lines.join(" | ");
  const tokens = Math.ceil(compressed.length / 4);
  sessionTokensUsed += tokens;

  if (DEBUG_RECALL) console.error(`[nima-recall-live] 📊 Tokens: ${tokens} (session total: ${sessionTokensUsed}/${SESSION_TOKEN_BUDGET})`);

  return `\n[NIMA RECALL — ${newMemories.length} memories]\n${compressed}\n`;
}

/**
 * Format memories in verbose format (original style).
 */
function formatVerbose(newMemories) {
  const lines = newMemories.map((m, i) => `  ${i + 1}. ${m}`);
  const formatted = `\n[NIMA RECALL — relevant memories from past conversations]\n${lines.join("\n")}\n[End recall — use naturally, don't announce]\n`;
  const tokens = Math.ceil(formatted.length / 4);
  sessionTokensUsed += tokens;
  return formatted;
}

/**
 * Format memories for context injection
 * Features:
 * - Session-level deduplication (won't repeat same memories)
 * - Token budget tracking (stops at SESSION_TOKEN_BUDGET)
 * - Compressed format (saves ~80% tokens)
 */
function formatMemories(memories) {
  if (!memories || memories.length === 0) return "";
  if (isTokenBudgetExhausted()) return "";

  const newMemories = deduplicateMemories(memories);

  if (newMemories.length === 0) {
    debugRecall("[nima-recall-live] 📋 All memories already injected (dedup)");
    return "";
  }

  debugRecall(`[nima-recall-live] 📋 Injecting ${newMemories.length} new memories (${SESSION_MEMORY_IDS.size} total this session)`);

  return USE_COMPRESSED_FORMAT ? formatCompressed(newMemories) : formatVerbose(newMemories);
}

/**
 * Get active precognitions (predictions) for injection into recall context.
 * 
 * OPTIMIZATIONS (v2):
 * 1. Dedup: Hash-checks output, skips if identical to last injection
 * 2. Inject-once: Only injects on first message per session (or when predictions change)
 * 3. Compact format: Short tag format instead of full sentences
 */
let _lastPrecogHash = null;
let _precogInjectCount = 0;

/**
 * Execute the precognition Python script and return raw trimmed output.
 * Returns empty string when the script is missing or fails.
 */
async function runPrecognitionScript(queryText) {
  const scriptPath = join(__dirname, "query_precognitions.py");
  if (!existsSync(scriptPath)) return "";
  const rawResult = await execPython(scriptPath, [queryText, "--limit", "3"], {
    timeout: 5000,
    breakerId: "recall-precog",
  });
  return rawResult.trim();
}

/**
 * Parse the JSON output from the precognition script.
 * Returns null on empty or invalid input.
 */
function parsePrecogOutput(trimmed) {
  if (!trimmed) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    return null;
  }
}

/**
 * Deduplicate precognition output by hash and format as a compact string.
 * Returns empty string when there is nothing new to inject.
 */
function formatPrecogCompact(parts, hash) {
  if (!parts || !parts.length) return "";
  if (hash === _lastPrecogHash) return "";

  _lastPrecogHash = hash;
  _precogInjectCount++;

  const compact = "🔮 " + parts.join(" | ");
  debugRecall(`[nima-recall-live] Precog injected (${compact.length} chars, hash=${hash})`);
  return compact;
}

async function getPrecognitions(queryText) {
  try {
    const trimmed = await runPrecognitionScript(queryText);
    const parsed = parsePrecogOutput(trimmed);
    if (!parsed) return "";

    const { parts, hash } = parsed;
    return formatPrecogCompact(parts, hash);
  } catch (e) {
    debugRecall(`[nima-recall-live] Precognition query failed: ${e.message}`);
    return "";
  }
}

// =============================================================================
// applyAffectBleed helpers
// =============================================================================

/**
 * Resolve the affect state file path for the given identity and conversation.
 * Creates the conversations directory if needed.
 */
function resolveAffectStatePath(affectDir, safeIdentity, safeConvId) {
  if (safeConvId) {
    const convDir = join(affectDir, "conversations");
    if (!existsSync(convDir)) {
      mkdirSync(convDir, { recursive: true });
    }
    const statePath = join(convDir, `${safeIdentity}_${safeConvId}.json`);
    debugRecall(`[nima-recall-live] 🎭 Looking for: ${statePath}`);
    return statePath;
  }
  const statePath = join(affectDir, `affect_state_${safeIdentity}.json`);
  debugRecall(`[nima-recall-live] 🎭 No conversationId, using: ${statePath}`);
  return statePath;
}

/**
 * Apply a single bleed nudge to an affect dimension value in the state.
 */
function nudgeAffectValue(values, idx, bleedAmount) {
  const nudge = Math.min(0.05, Math.max(-0.05, bleedAmount));
  values[idx] = Math.max(0, Math.min(1, values[idx] + nudge));
}

/**
 * Apply bleed map to all AFFECT dimensions in current state values.
 */
function applyBleedToState(state, bleed) {
  const AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"];
  for (const affect of AFFECTS) {
    if (bleed[affect] && state.current?.values) {
      const idx = AFFECTS.indexOf(affect);
      if (idx >= 0 && idx < state.current.values.length) {
        nudgeAffectValue(state.current.values, idx, bleed[affect]);
      }
    }
  }
  return AFFECTS;
}

/**
 * Rebuild the named affect map and update timestamp after bleed.
 */
function finalizeAffectState(state, AFFECTS) {
  if (state.current?.values) {
    state.current.named = Object.fromEntries(
      AFFECTS.map((name, i) => [name, state.current.values[i]])
    );
    state.current.timestamp = Date.now() / 1000;
    state.current.source = "recall_bleed";
  }
}

/**
 * Apply affect bleed from recalled memories to current affect state.
 * Memories nudge emotions - not displayed as tags, just transferred.
 */
function applyAffectBleed(bleed, identityName = "agent", conversationId = null) {
  if (!bleed || Object.keys(bleed).length === 0) {
    debugRecall("[nima-recall-live] 🎭 No bleed to apply");
    return;
  }

  const nimaHome = process.env.NIMA_HOME || join(os.homedir(), ".nima");
  const affectDir = join(nimaHome, "affect");

  // Security: Sanitize inputs to prevent path traversal attacks
  const safeIdentity = sanitizePathComponent(identityName, 64);
  const safeConvId = conversationId ? sanitizePathComponent(conversationId, 64) : null;

  const statePath = resolveAffectStatePath(affectDir, safeIdentity, safeConvId);

  if (!existsSync(statePath)) {
    debugRecall(`[nima-recall-live] 🎭 State file not found: ${statePath}`);
    return;
  }

  try {
    const state = JSON.parse(readFileSync(statePath, "utf-8"));
    const AFFECTS = applyBleedToState(state, bleed);
    finalizeAffectState(state, AFFECTS);
    writeFileSync(statePath, JSON.stringify(state, null, 2));
    debugRecall(`[nima-recall-live] 🎭 Applied affect bleed: SEEKING ${bleed.SEEKING?.toFixed(3) || 0}, CARE ${bleed.CARE?.toFixed(3) || 0}`);
  } catch (err) {
    logRecallError("[nima-recall-live] ⚠️ Could not apply affect bleed", err);
  }
}

// Export metadata for gateway hook registration
export const metadata = {
  events: ["before_agent_start", "before_compaction"],
  description: "NIMA Live Recall - Injects relevant memories from graph database",
  version: "1.0.0"
};

// =============================================================================
// Plugin event handler helpers
// =============================================================================

/**
 * Extract and resolve conversation ID from event prompt and context.
 */
function resolveConversationId(promptText, ctx) {
  let conversationId = ctx?.conversationId || ctx?.channelId || ctx?.chatId || null;
  if (!conversationId) {
    const channelMatch = promptText.match(/\[(Telegram|Discord|Signal|WhatsApp)\s+[^\]]*id:(\d+)/i);
    if (channelMatch) {
      const channel = channelMatch[1].toLowerCase();
      const id = channelMatch[2];
      conversationId = `${channel}_${id}`;
    }
  }
  return conversationId;
}

/**
 * Determine if this event should be skipped (subagent / heartbeat / non-main).
 */
function shouldSkipRecall(ctx, skipSubagents) {
  if (skipSubagents && ctx.sessionKey?.includes(":subagent:")) return true;
  if (ctx.sessionKey?.includes("heartbeat")) return true;
  const agentId = ctx.agentId || ctx.sessionKey?.split(":")?.[1] || "main";
  if (skipSubagents && agentId !== "main") {
    debugRecall(`[nima-recall-live] SKIP: agent ${agentId} is not main`);
    return true;
  }
  return false;
}

/**
 * Check cooldown cache. If the same query was made recently, return cached
 * result (and re-apply bleed). Returns { hit: true, result } or { hit: false }.
 */
function checkCooldownCache(userMessage, identityName, conversationId) {
  const now = Date.now();
  const queryKey = userMessage.substring(0, 100);
  if (queryKey === lastQuery && (now - lastQueryTime) < COOLDOWN_MS) {
    if (lastBleed && Object.keys(lastBleed).length > 0) {
      applyAffectBleed(lastBleed, identityName, conversationId);
    }
    return { hit: true, result: lastResult ? { prependContext: lastResult } : undefined };
  }
  return { hit: false, queryKey, now };
}

/**
 * Increment the recall dedup counter and clear the ID set every 5 cycles.
 */
function tickDedupCounter() {
  recallCounter++;
  if (recallCounter % 5 === 0) {
    debugRecall(`[nima-recall-live] 🔄 Cycle ${recallCounter}: Clearing dedup cache`);
    SESSION_MEMORY_IDS.clear();
  }
}

/**
 * Extract and validate the user message from an event for recall.
 * Returns the message string, or null if the message should be skipped.
 */
function extractAndValidateMessage(event, ctx, skipSubagents) {
  if (shouldSkipRecall(ctx, skipSubagents)) return null;

  const userMessage = extractUserMessage(event.prompt);
  debugRecall(`[nima-recall-live] extracted userMessage (${userMessage.length}): ${userMessage.substring(0, 100)}`);
  debugRecall(`[nima-recall-live] 🚀 Running ${FTS_ONLY_MODE ? "FTS-only" : "HYBRID"} recall (max ${MAX_RESULTS} results)`);
  if (!userMessage || userMessage.length < MIN_QUERY_LENGTH) {
    debugRecall(`[nima-recall-live] SKIP: too short (${userMessage.length} < ${MIN_QUERY_LENGTH})`);
    return null;
  }
  return userMessage;
}

/**
 * Execute a recall query, format memories, and prepend precognitions.
 * Returns { memories, affectBleed, formatted }.
 */
async function executeAndFormatRecall(userMessage) {
  debugRecall(`[nima-recall-live] 🚀 About to call quickRecall with: "${userMessage.substring(0,30)}"`);
  const result = await quickRecall(userMessage);
  debugRecall(`[nima-recall-live] ✅ Recall complete: ${result?.memories?.length || 0} memories returned`);

  const memories = Array.isArray(result) ? result : (result?.memories || []);
  const affectBleed = result?.affect_bleed || null;
  let formatted = formatMemories(memories);
  formatted = await prependPrecognitions(userMessage, formatted);
  writeRecallTrace(userMessage, result, memories, affectBleed);
  return { memories, affectBleed, formatted };
}

/**
 * Write a debug trace entry for recall execution.
 */
function writeRecallTrace(userMessage, result, memories, affectBleed) {
  const debugPath = join(os.homedir(), ".nima", "recall_trace.log");
  try {
    writeFileSync(debugPath, JSON.stringify({
      timestamp: new Date().toISOString(),
      userMessage: userMessage.substring(0, 50),
      hasResult: !!result,
      memoriesCount: memories?.length || 0,
      affectBleed,
    }, null, 2) + "\n", { flag: "a" });
  } catch (e) {}
}

/**
 * Prepend precognition text to formatted memories block.
 */
async function prependPrecognitions(userMessage, formatted) {
  try {
    const precogText = await getPrecognitions(userMessage);
    if (precogText) return precogText + "\n" + formatted;
  } catch (e) {
    // Silent fail - don't break recall if precog fails
  }
  return formatted;
}

function registerPrimaryRecallHook(api, config, log, skipSubagents) {
  api.on("before_agent_start", async (event, ctx) => {
    const promptText = typeof event?.prompt === "string" ? event.prompt : "";
    const conversationId = resolveConversationId(promptText, ctx);

    debugRecall(`[nima-recall-live] 🔍 CTX: conversationId=${conversationId}, ctx.conversationId=${ctx?.conversationId}`);

    resetSessionIfNeeded(conversationId);
    tickDedupCounter();

    try {
      debugRecall(`[nima-recall-live] FIRED. event keys: ${Object.keys(event || {}).join(",")}, ctx keys: ${Object.keys(ctx || {}).join(",")}`);
      debugRecall(`[nima-recall-live] event.prompt type: ${typeof event?.prompt}, length: ${event?.prompt?.length || 0}`);
      debugRecall(`[nima-recall-live] event.prompt first 200: ${String(event?.prompt || "").substring(0, 200)}`);

      const userMessage = extractAndValidateMessage(event, ctx, skipSubagents);
      if (!userMessage) return;

      const identityName = config?.identity_name || "agent";
      const cacheCheck = checkCooldownCache(userMessage, identityName, conversationId);
      if (cacheCheck.hit) return cacheCheck.result;
      const { queryKey, now } = cacheCheck;

      const { memories, affectBleed, formatted } = await executeAndFormatRecall(userMessage);

      if (affectBleed && Object.keys(affectBleed).length > 0) {
        debugRecall(`[nima-recall-live] 🎭 Applying bleed: identity=${identityName}, convId=${conversationId}`);
        applyAffectBleed(affectBleed, identityName, conversationId);
      }

      lastQuery = queryKey;
      lastQueryTime = now;
      lastResult = formatted;
      lastBleed = affectBleed;

      if (formatted) {
        log.info?.(`[nima-recall-live] Injected ${memories.length} memories`);
        return { prependContext: formatted };
      }
    } catch (err) {
      logRecallError("[nima-recall-live] Error", err);
      return undefined;
    }
  }, { priority: 15 });
}

function registerPushTriggerHook(api, config, log) {
  api.on("before_agent_start", async (event, ctx) => {
    try {
      const pushParams = resolvePushTriggerParams(config?.push_triggers);
      if (!pushParams) return;
      const { baseThreshold, baseMaxSurfaces, minAgeMs } = pushParams;

      if (shouldSkipRecall(ctx, true)) return;

      const userMessage = extractUserMessage(event.prompt);
      if (!userMessage || userMessage.length < 20) return;

      const { threshold, maxSurfaces } = resolveAdaptiveParams(event, baseThreshold, baseMaxSurfaces);
      const result = await quickRecall(userMessage);
      const memories = Array.isArray(result) ? result : (result?.memories || []);
      if (!memories.length) return;

      const surfaces = buildSurfaceBlocks(memories, threshold, minAgeMs, maxSurfaces);
      if (surfaces.length === 0) return;

      const surfaceBlock = surfaces.join("\n");
      log.info?.(`[nima-recall-live] Push-surfaced ${surfaces.length} memory/memories`);
      const existing = ctx.prependContext || "";
      return { prependContext: existing ? `${existing}\n\n${surfaceBlock}` : surfaceBlock };
    } catch (err) {
      logRecallError("[nima-recall-live] push-trigger error (non-fatal)", err);
    }
  }, { priority: 16 });
}

function registerBeforeCompactionHook(api) {
  api.on("before_compaction", async (event, ctx) => {
    debugRecall("[nima-recall-live] 🔄 PRE-COMPACTION HOOK FIRED");

    let trajectoryBlock = "";
    try {
      const promptText = typeof event?.prompt === "string" ? event.prompt : "";
      const topic = extractUserMessage(promptText);
      trajectoryBlock = await buildTrajectoryBlock(topic);
    } catch (e) {
      logRecallError("[nima-recall-live] trajectory checkpoint error (non-fatal)", e);
    }

    return {
      message: `Pre-compaction memory flush. Store durable memories now (use memory/YYYY-MM-DD.md; create memory/ if needed). IMPORTANT: If the file already exists, APPEND new content only and do not overwrite existing entries. If nothing to store, reply with NO_REPLY.${trajectoryBlock}`
    };
  }, { priority: 10 });
}

export default function nimaRecallLivePlugin(api, config) {
  const log = api.log || console;
  const skipSubagents = config?.skipSubagents !== false;

  log.info?.("[nima-recall-live] Live recall hook loaded");
  registerPrimaryRecallHook(api, config, log, skipSubagents);
  registerPushTriggerHook(api, config, log);
  registerBeforeCompactionHook(api);
}

// =============================================================================
// Push-trigger helpers
// =============================================================================

/**
 * Parse and validate push-trigger config, returning normalized params.
 * Returns null when push triggers are disabled.
 */
function resolvePushTriggerParams(pushCfg) {
  const cfg = pushCfg || {};
  if (cfg.enabled === false) return null;
  return {
    baseThreshold:   typeof cfg.threshold    === 'number' ? cfg.threshold    : 0.72,
    baseMaxSurfaces: typeof cfg.max_surfaces === 'number' ? cfg.max_surfaces : 2,
    minAgeMs:        (typeof cfg.min_age_hours === 'number' ? cfg.min_age_hours : 1) * 60 * 60 * 1000,
  };
}

/**
 * Resolve adaptive threshold and maxSurfaces from event context.
 * Logs when adaptive adjustment is applied.
 */
function resolveAdaptiveParams(event, baseThreshold, baseMaxSurfaces) {
  const contextPct = resolvePushContextPct(event);
  const threshold   = adaptiveThreshold(baseThreshold, contextPct);
  const maxSurfaces = adaptiveMaxSurfaces(baseMaxSurfaces, contextPct);
  if (contextPct != null && threshold !== baseThreshold) {
    debugRecall(`[nima-recall-live] 📈 Adaptive threshold: ${baseThreshold} → ${threshold.toFixed(2)} (context ${(contextPct*100).toFixed(0)}%)`);
  }
  return { threshold, maxSurfaces };
}

/**
 * Score a single memory entry for surface eligibility.
 * Returns the combined fe_score + similarity average.
 */
function scoreSurfaceCandidate(mem) {
  const feScore    = typeof mem.fe_score   === 'number' ? mem.fe_score   : 0;
  const similarity = typeof mem.similarity === 'number' ? mem.similarity : 0;
  return (similarity + feScore) / 2;
}

/**
 * Resolve context fill percentage from event fields.
 */
function resolvePushContextPct(event) {
  return event.contextPercent ?? event.context_percent ??
    (event.tokenCount && event.maxTokens ? event.tokenCount / event.maxTokens : null);
}

/**
 * Format age duration into a human-readable string.
 */
function formatMemoryAge(ageMs) {
  const ageDays  = Math.floor(ageMs / 86400000);
  const ageHours = Math.floor((ageMs % 86400000) / 3600000);
  return ageDays > 0 ? `${ageDays}d ago` : `${ageHours}h ago`;
}

/**
 * Build push-surface blocks from a list of scored memories.
 */
/**
 * Check whether a single memory passes score and age filters for surfacing.
 * Returns { pass, ageMs } — pass=false means the memory should be skipped.
 */
function checkSurfaceEligibility(mem, threshold, minAgeMs, now) {
  const surfaceScore = scoreSurfaceCandidate(mem);
  if (surfaceScore < threshold) return { pass: false, ageMs: 0 };

  const memTs = mem.timestamp ? new Date(mem.timestamp).getTime() : 0;
  if (memTs && (now - memTs) < minAgeMs) return { pass: false, ageMs: 0 };

  return { pass: true, ageMs: memTs ? now - memTs : 0 };
}

/**
 * Build push-surface blocks from a list of scored memories.
 */
function buildSurfaceBlocks(memories, threshold, minAgeMs, maxSurfaces) {
  const now = Date.now();
  const surfaces = [];

  for (const mem of memories) {
    if (surfaces.length >= maxSurfaces) break;

    const { pass, ageMs } = checkSurfaceEligibility(mem, threshold, minAgeMs, now);
    if (!pass) continue;

    const ageStr = formatMemoryAge(ageMs);
    const summary = (mem.content || mem.text || mem.summary || '').substring(0, 150).trim();

    if (summary) {
      surfaces.push(`[NIMA SURFACE — ${ageStr}] ${summary}`);
    }
  }

  return surfaces;
}

// =============================================================================
// before_compaction helpers
// =============================================================================

/**
 * Build the trajectory checkpoint block for pre-compaction injection.
 * Returns an empty string if nothing useful is found.
 */
async function buildTrajectoryBlock(topic) {
  if (!topic || topic.length <= 15) return '';

  const result = await quickRecall(topic);
  const mems = Array.isArray(result) ? result : (result?.memories || []);
  if (!mems.length) return '';

  const topSnippets = mems.slice(0, 3)
    .map(m => (m.content || m.text || m.summary || '').slice(0, 100).trim())
    .filter(Boolean)
    .join(' | ');

  if (!topSnippets) return '';

  return (
    `\n\n[TRAJECTORY CHECKPOINT — pre-compaction]\n` +
    `Current focus: ${topic.slice(0, 150)}\n` +
    `Relevant memory: ${topSnippets}\n` +
    `[Resume from this trajectory after compaction]`
  );
}
