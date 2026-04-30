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
 * `opts.agentId` becomes the `who` on assistant messages — that's how
 * per-agent authorship lands on stored rows so retrieval can tell Claude
 * Code turns apart from OpenCode, Cursor, or spawned-subagent turns.
 *
 * `opts.humanWho`, when provided, overrides `inferSender` for user-role
 * messages — letting operators canonicalize the human author (e.g.
 * always "david") instead of accepting whatever `ctx.userName /
 * ctx.userId / ctx.from` happen to be set to. Without this override,
 * the same human ends up labelled inconsistently as "User" / "user" /
 * "David Dorta" / "5556407150" depending on the entry path.
 *
 * @param {OpenClawMessage[]} messages
 * @param {object} [ctx] - OpenClaw context (for sender metadata fallback)
 * @param {object} [opts] - Conversion options
 * @param {string} [opts.agentId] - Author id for assistant messages
 * @param {string} [opts.humanWho] - Canonical name for user-role messages
 * @returns {NimaMessage[]}
 */
export function toNimaMessages(messages, ctx = {}, opts = {}) {
  if (!Array.isArray(messages) || messages.length === 0) return [];

  const agentId = typeof opts.agentId === "string" && opts.agentId.trim()
    ? opts.agentId.trim()
    : null;
  const humanWho = typeof opts.humanWho === "string" && opts.humanWho.trim()
    ? opts.humanWho.trim()
    : null;

  return messages
    .filter((m) => m.role !== "system")
    .map((m) => {
      const role = normalizeRole(m.role);
      const content = extractText(m.content);
      const who = m.who
        || (role === "user"
          ? (humanWho || inferSender(m, ctx))
          : agentId);

      return who ? { role, content, who } : { role, content };
    })
    .filter((m) => m.content.trim().length > 0);
}

/**
 * Derive a stable author id for a subagent turn from its context.
 *
 * OpenClaw tags subagent sessions with a `:subagent:<uuid>` fragment in
 * `ctx.sessionKey` (e.g. `"agent:main:subagent:abc12345-..."`) or with a
 * `workspace-<name>` workspace directory. We extract the short id from
 * whichever one is present so each subagent's memories land under a
 * distinct `who` without needing the orchestrator to manage ids
 * explicitly.
 *
 * @param {object} ctx
 * @returns {string|null} `"subagent-<short>"` or null if not a subagent
 */
export function subagentIdFrom(ctx) {
  const key = (ctx && ctx.sessionKey) || "";
  const dir = (ctx && ctx.workspaceDir) || "";

  const match = key.match(/:subagent:([^:]+)/);
  if (match) {
    return `subagent-${match[1].slice(0, 8)}`;
  }

  if (dir.includes("workspace-")) {
    // Platform-agnostic basename: split on BOTH "/" and "\" so Windows
    // workspace paths like "C:\\workspace-luna\\..." resolve correctly.
    // A regex split keeps the helper self-contained (no path.basename
    // dependency + no need to know the source platform).
    const base = dir.split(/[/\\]/).filter(Boolean).pop() || "unknown";
    return `subagent-${base}`;
  }

  return null;
}

/**
 * Extract the bare agent slot name from a session key.
 *
 * OpenClaw session keys follow `agent:<slot>:<rest>`. For author-attribution
 * (the `who` column) we want the slot name verbatim — `korben` for sessions
 * that ran in the korben slot, regardless of whether they were spawned as a
 * subagent (`agent:korben:subagent:abc`) or directly (`agent:korben:cron:...`).
 * The caller decides whether to map `main` to a bot-specific identity.
 *
 * Distinct from `namespaceFromAgent`, which applies the userIdByAgent
 * mapping to compute the *namespace* (memory owner) rather than the
 * author. Most installs collapse all slots → one namespace (the bot
 * name) and use `who` to disambiguate between them.
 *
 * @param {object} ctx
 * @returns {string|null} the slot name (e.g. "korben") or null
 */
export function agentSlotFrom(ctx) {
  const key = (ctx && ctx.sessionKey) || "";
  const match = key.match(/^agent:([^:]+):/);
  return match ? match[1] : null;
}


/**
 * Derive the memory namespace (NIMA `userId`) from an agent's session key.
 *
 * OpenClaw's session keys follow the shape `agent:<agentId>:<rest>`, e.g.
 * `agent:korben:cron:nightly:run:...` or `agent:main:telegram:direct:...`.
 * Each sibling agent registered in `openclaw.json` (korben, ruby, vito,
 * diva, ...) gets its own `<agentId>` slot, which gives us a deterministic
 * way to route their writes into a per-agent NIMA namespace without
 * needing per-workspace `.env` files (the plugin runs in the gateway
 * process, so `process.env` can't differ per spawned agent).
 *
 * The optional `mapping` lets callers translate raw agent ids into
 * different namespace names — most commonly to map `main` (OpenClaw's
 * default agent id) to the human-meaningful bot name (e.g. `lilu`).
 * Unknown agent ids pass through unchanged.
 *
 * @param {object} ctx
 * @param {Record<string,string>} [mapping] - agentId → namespace overrides
 * @returns {string|null} resolved namespace, or null if sessionKey doesn't
 *   start with `agent:<id>:` (e.g. CLI direct invocations, hub callbacks)
 */
export function namespaceFromAgent(ctx, mapping = {}) {
  const key = (ctx && ctx.sessionKey) || "";
  const m = key.match(/^agent:([^:]+):/);
  if (!m) return null;
  const agentId = m[1];
  if (mapping && Object.prototype.hasOwnProperty.call(mapping, agentId)) {
    return mapping[agentId];
  }
  return agentId;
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
