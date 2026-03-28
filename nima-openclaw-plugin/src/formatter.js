/**
 * formatter.js — Format retrieved NIMA memories into injectable context text
 *
 * The formatted block is injected into the agent's context via ctx.inject()
 * before each turn. Matches the style of the existing nima-recall-live plugin
 * so the agent's behavior stays consistent.
 *
 * Co-Authored-By: Nova <nova@nova.ai>
 */

const MAX_TEXT_PER_MEMORY = 400;
const MAX_SUMMARY_LEN = 120;

/**
 * @typedef {Object} RawMemory
 * @property {string}  turn_id
 * @property {number}  timestamp
 * @property {string}  who
 * @property {string}  layer
 * @property {string}  summary
 * @property {string}  text
 * @property {number}  score
 * @property {number}  [strength]
 * @property {boolean} [is_ghost]
 */

/**
 * Format a list of raw memories into a single injected context block.
 *
 * @param {RawMemory[]} memories
 * @param {{ title?: string, includeScore?: boolean, includeWho?: boolean }} [options]
 * @returns {string}  The text to inject, or "" if no memories.
 */
export function format(memories, options = {}) {
  if (!memories || memories.length === 0) return "";

  const {
    title = `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}`,
    includeScore = false,
    includeWho = true,
  } = options;

  const lines = [`[${title}]`];

  for (const mem of memories) {
    const text = pickBestText(mem);
    if (!text) continue;

    const prefix = mem.is_ghost ? "👻" : "⭐";
    const who = includeWho && mem.who && mem.who !== "unknown" ? `[${mem.who}] ` : "";
    const score = includeScore ? ` (score: ${mem.score?.toFixed(3) ?? "?"})` : "";

    lines.push(`${prefix} ${who}${text}${score}`);
  }

  lines.push(`[End recall]`);

  return lines.join("\n");
}

/**
 * Format memories grouped by type/layer for richer context.
 *
 * @param {RawMemory[]} memories
 * @returns {string}
 */
export function formatGrouped(memories) {
  if (!memories || memories.length === 0) return "";

  const groups = groupByLayer(memories);
  const lines = [`[NIMA RECALL — ${memories.length} memories]`];

  const layerLabels = {
    episodic: "📅 Episodic",
    input: "📅 Episodic",
    output: "💬 Responses",
    semantic: "🧠 Semantic",
    contemplation: "💭 Reasoning",
    profile: "👤 Profile",
    case: "📋 Case",
    skill: "🛠 Skill",
    procedural: "🛠 Procedural",
    synthesis: "✨ Synthesis",
  };

  for (const [layer, mems] of Object.entries(groups)) {
    const label = layerLabels[layer] ?? `📂 ${layer}`;
    lines.push(`\n${label}:`);
    for (const mem of mems) {
      const text = pickBestText(mem);
      if (text) lines.push(`  • ${text}`);
    }
  }

  lines.push(`\n[End recall]`);
  return lines.join("\n");
}

// ── Internal helpers ──────────────────────────────────────────────────────────

/**
 * Pick the best display text from a memory result.
 * Prefers summary over full text, applies length limit.
 *
 * @param {RawMemory} mem
 * @returns {string}
 */
function pickBestText(mem) {
  if (mem.is_ghost) {
    const base = mem.summary || mem.text || "";
    return `[Faded] ${base.slice(0, 60)}...`;
  }

  const summary = (mem.summary || "").trim();
  const text = (mem.text || "").trim();

  if (summary && summary.length >= 20) {
    return summary.slice(0, MAX_SUMMARY_LEN);
  }
  if (text) {
    return text.slice(0, MAX_TEXT_PER_MEMORY);
  }
  return summary || text;
}

/**
 * Group memories by layer.
 *
 * @param {RawMemory[]} memories
 * @returns {Record<string, RawMemory[]>}
 */
function groupByLayer(memories) {
  return memories.reduce((acc, mem) => {
    const key = mem.layer || "unknown";
    (acc[key] = acc[key] || []).push(mem);
    return acc;
  }, {});
}
