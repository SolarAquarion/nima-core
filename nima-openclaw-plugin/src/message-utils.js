/**
 * message-utils.js — Convert OpenClaw message format to NIMA memorize format
 *
 * OpenClaw passes ctx.conversation as an array of message objects.
 * This module normalises them into the shape NIMA's /memorize endpoint expects.
 *
 * Co-Authored-By: Nova <nova@nova.ai>
 */

/**
 * @typedef {Object} OpenClawMessage
 * @property {string}            role     - "user" | "assistant" | "system"
 * @property {string|Array}      content  - string or content-block array
 * @property {string}            [who]    - display name of sender
 * @property {string}            [id]     - message id
 */

/**
 * @typedef {Object} NimaMessage
 * @property {string} role
 * @property {string} content  - always a plain string
 * @property {string} [who]
 */

/**
 * Convert an OpenClaw conversation snapshot to NIMA message format.
 * Strips system messages and flattens content-block arrays to plain text.
 *
 * @param {OpenClawMessage[]} messages
 * @param {object} [ctx] - OpenClaw context (for sender metadata fallback)
 * @returns {NimaMessage[]}
 */
export function toNimaMessages(messages, ctx = {}) {
  if (!Array.isArray(messages) || messages.length === 0) return [];

  return messages
    .filter((m) => m.role !== "system")
    .map((m) => {
      const role = normalizeRole(m.role);
      const content = extractText(m.content);
      const who = m.who || (role === "user" ? inferSender(m, ctx) : null);

      return who ? { role, content, who } : { role, content };
    })
    .filter((m) => m.content.trim().length > 0);
}

/**
 * Convert an array of OpenClaw tool-call events to NIMA ToolCallItem format.
 *
 * @param {object[]} toolCalls - OpenClaw tool call records from ctx.toolCalls
 * @returns {object[]}  NIMA ToolCallItem array
 */
export function toNimaToolCalls(toolCalls) {
  if (!Array.isArray(toolCalls) || toolCalls.length === 0) return [];

  return toolCalls.map((tc) => ({
    tool: String(tc.name || tc.tool || "unknown"),
    params: tc.params ?? tc.input ?? tc.arguments ?? null,
    result: tc.result ?? tc.output ?? null,
    success: tc.error == null,
    timestamp: tc.timestamp ?? null,
  }));
}

/**
 * Extract just the last user→assistant exchange from a conversation.
 * Useful when we only want to persist the most recent turn.
 *
 * @param {OpenClawMessage[]} messages
 * @param {object} [ctx]
 * @returns {{ userMessage: NimaMessage|null, assistantMessage: NimaMessage|null }}
 */
export function extractLastTurn(messages, ctx = {}) {
  const nima = toNimaMessages(messages, ctx);

  let userMessage = null;
  let assistantMessage = null;

  for (let i = nima.length - 1; i >= 0; i--) {
    if (!assistantMessage && nima[i].role === "assistant") {
      assistantMessage = nima[i];
    }
    if (assistantMessage && nima[i].role === "user") {
      userMessage = nima[i];
      break;
    }
  }

  return { userMessage, assistantMessage };
}

// ── Internal helpers ──────────────────────────────────────────────────────────

/**
 * Normalise role string to "user" | "assistant".
 *
 * @param {string} role
 * @returns {"user"|"assistant"}
 */
function normalizeRole(role) {
  if (typeof role !== "string") return "user";
  const lower = role.toLowerCase();
  if (lower === "assistant" || lower === "bot" || lower === "agent") return "assistant";
  return "user";
}

/**
 * Extract plain text from a message content value.
 * Handles: string | ContentBlock[] | null.
 *
 * @param {string|Array|null|undefined} content
 * @returns {string}
 */
function extractText(content) {
  if (!content) return "";
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .filter((b) => b && b.type === "text" && typeof b.text === "string")
      .map((b) => b.text)
      .join("\n")
      .trim();
  }
  return String(content);
}

/**
 * Infer sender identity from context metadata.
 * Mirrors the heuristic in the existing nima-memory/index.js.
 *
 * @param {OpenClawMessage} msg
 * @param {object} ctx
 * @returns {string}
 */
function inferSender(msg, ctx) {
  // Check common ctx fields
  if (ctx.userName) return ctx.userName;
  if (ctx.userDisplayName) return ctx.userDisplayName;
  if (ctx.userId && typeof ctx.userId === "string" && !ctx.userId.match(/^\d+$/)) {
    return ctx.userId;
  }
  if (ctx.senderId) return ctx.senderId;
  if (ctx.from) return ctx.from;
  // Default
  return "user";
}
