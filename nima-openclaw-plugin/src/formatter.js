/**
 * formatter.js — Format retrieved NIMA memories into injectable context text
 *
 * The formatted block is injected into the agent's context via ctx.inject()
 * before each turn. Supports 4 modes: raw, structured, hybrid (default), compact.
 *
 * Co-Authored-By: Nova <nova@nova.ai>
 * Wire: Lilu ⚡ (NIMA Full Wiring pass — Issue 1)
 */

const MAX_TEXT_PER_MEMORY = 400;
const MAX_CORE_FACT_LEN = 120;
const MAX_ENTITIES_DISPLAY = 5;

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
 * @property {string}  [core_fact]
 * @property {string[]} [entities]
 * @property {Object[]} [relationships]
 * @property {string}  [topic]
 * @property {string}  [affect_signal]
 * @property {number}  [importance_hint]
 * @property {string}  [memory_type]
 * @property {string}  [lobe]
 * @property {string}  [region]
 * @property {string}  [cortex]
 */

/**
 * Build entity frequency map from memories.
 * @param {RawMemory[]} memories
 * @returns {Map<string, number>}
 */
function buildEntityMap(memories) {
  const entityMap = new Map();
  for (const mem of memories) {
    const entities = mem.entities || [];
    for (const entity of entities) {
      entityMap.set(entity, (entityMap.get(entity) || 0) + 1);
    }
  }
  return entityMap;
}

/**
 * Build relationship web from memories.
 * @param {RawMemory[]} memories
 * @returns {Object[]}
 */
function buildRelationshipWeb(memories) {
  const rels = [];
  for (const mem of memories) {
    const relationships = mem.relationships || [];
    for (const rel of relationships) {
      if (rel.source && rel.type && rel.target) {
        rels.push(rel);
      }
    }
  }
  return rels;
}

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
    return summary.slice(0, MAX_TEXT_PER_MEMORY);
  }
  if (text) {
    return text.slice(0, MAX_TEXT_PER_MEMORY);
  }
  return summary || text;
}

/**
 * Format memories using structured context (entity map + relationship web + annotated blocks).
 *
 * @param {RawMemory[]} memories
 * @param {{ title?: string, mode?: string, includeScore?: boolean }} [options]
 * @returns {string}
 */
export function formatStructured(memories, options = {}) {
  if (!memories || memories.length === 0) return "";

  const {
    title = `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}`,
    mode = "hybrid",  // "raw" | "structured" | "hybrid" | "compact"
    includeScore = false,
    includeWho = true,
  } = options;

  const lines = [`[${title}]`];

  // ── Phase 1: Aggregate Entity Map ──
  if (mode !== "raw" && memories.some(m => m.entities && m.entities.length > 0)) {
    const entityMap = buildEntityMap(memories);
    if (entityMap.size > 0) {
      lines.push("");
      lines.push("[ENTITY MAP]");
      // Sort by frequency descending
      const sorted = [...entityMap.entries()].sort((a, b) => b[1] - a[1]);
      for (const [entity, count] of sorted.slice(0, 15)) {
        lines.push(`  ${entity} (${count}x)`);
      }
    }
  }

  // ── Phase 2: Aggregate Relationship Web ──
  if (mode !== "raw" && memories.some(m => m.relationships && m.relationships.length > 0)) {
    const rels = buildRelationshipWeb(memories);
    if (rels.length > 0) {
      lines.push("");
      lines.push("[RELATIONSHIP WEB]");
      for (const rel of rels.slice(0, 10)) {
        lines.push(`  ${rel.source} ─${rel.type}──→ ${rel.target}`);
      }
    }
  }

  // ── Phase 3: Individual Memory Blocks ──
  lines.push("");
  lines.push("[MEMORIES]");

  for (const mem of memories) {
    const text = pickBestText(mem);
    if (!text) continue;

    const prefix = mem.is_ghost ? "👻" : "⭐";
    const who = includeWho && mem.who && mem.who !== "unknown" ? `[${mem.who}] ` : "";

    lines.push(`${prefix} ${who}${text}`);

    // Structured enrichment line (skip in raw mode)
    if (mode !== "raw" && (mem.core_fact || (mem.entities && mem.entities.length > 0) || (mem.relationships && mem.relationships.length > 0))) {
      const enrichments = [];

      if (mem.core_fact) {
        enrichments.push(`FACT: ${mem.core_fact.slice(0, MAX_CORE_FACT_LEN)}`);
      }
      if (mem.entities && mem.entities.length > 0) {
        enrichments.push(`ENT: ${mem.entities.slice(0, MAX_ENTITIES_DISPLAY).join(", ")}`);
      }
      if (mem.relationships && mem.relationships.length > 0) {
        const relStr = mem.relationships
          .slice(0, 3)
          .map(r => `${r.subject}→${r.relation}→${r.object}`)
          .join(" | ");
        enrichments.push(`RELS: ${relStr}`);
      }
      if (mem.affect_signal && mem.affect_signal !== "neutral") {
        enrichments.push(`AFFECT: ${mem.affect_signal}`);
      }
      if (mem.cortex) {
        enrichments.push(`TYPE: ${mem.cortex}`);
      }

      if (enrichments.length > 0) {
        lines.push(`  └─ ${enrichments.join(" | ")}`);
      }
    }

    const score = includeScore ? ` (score: ${mem.score?.toFixed(3) ?? "?"})` : "";
    if (score) {
      lines[lines.length - 1] += score;
    }
  }

  lines.push("");
  lines.push("[End recall]");

  return lines.join("\n");
}

/**
 * Format a list of raw memories into a single injected context block.
 * Delegates to formatStructured internally, with backward-compatible default.
 *
 * @param {RawMemory[]} memories
 * @param {{ title?: string, includeScore?: boolean, includeWho?: boolean, formatMode?: string }} [options]
 * @returns {string}  The text to inject, or "" if no memories.
 */
export function format(memories, options = {}) {
  if (!memories || memories.length === 0) return "";

  const {
    title,
    includeScore = false,
    includeWho = true,
    formatMode = "hybrid",  // Wire Issue 1: default to hybrid
  } = options;

  // Wire Issue 1: delegate to formatStructured for all modes
  return formatStructured(memories, {
    title: title || `NIMA RECALL — ${memories.length} memor${memories.length === 1 ? "y" : "ies"}`,
    mode: formatMode,
    includeScore,
    includeWho,
  });
}
