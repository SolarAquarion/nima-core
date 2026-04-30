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

/**
 * Per-call canonical human-author resolution for the openclaw plugin.
 *
 * Multi-human gateways (shared chats, family channels, bot serving
 * multiple operators) need to distinguish speakers per-turn. The env
 * value `cfg.humanWho` is install-wide and stamps every user-role
 * row with the same identity, which loses speaker attribution in
 * those settings. This helper widens the resolution chain:
 *
 *   1. ``ctx.userName`` / ``ctx.userDisplayName`` — gateway supplied
 *      a canonical name; trust it.
 *   2. ``NIMA_USER_MAP`` lookup against the gateway-supplied opaque
 *      id (``ctx.userId`` if non-numeric, then ``senderId``, then
 *      ``from``). JSON map; operators populate it in their own
 *      ``~/.nima/.env``. Malformed maps are ignored, never raise.
 *   3. ``cfg.humanWho`` — the install-wide canonical default
 *      (NIMA_HUMAN_WHO env, current single-human behavior).
 *   4. ``inferSender(msg, ctx)`` — last resort; existing fallback
 *      that hits non-numeric user ids and bare "user".
 *
 * Bot identity (``cfg.agentId`` / ``cfg.identityName``) is NEVER in
 * this chain — that's the column-conflation bug we keep correcting.
 *
 * @param {object} ctx
 * @param {object} cfg
 * @returns {string}
 */
// Cache for parsed user-maps so we don't re-parse the same string on
// every resolveHumanWho call. The cache is keyed by the raw string —
// env values and cfg values are typically static for the lifetime of
// the process, so a single entry per distinct input is enough.
// `_warnedMaps` tracks which malformed inputs we've already logged
// about, so a misconfigured env doesn't spam the log on every turn.
const _userMapCache = new Map();
const _warnedMaps = new Set();

function _parseUserMap(raw) {
  if (raw == null || raw === "") return null;
  // Already-parsed object form: caller passed a JS object directly
  // via cfg.userMap. Validate shape and pass through.
  if (typeof raw === "object") {
    if (Array.isArray(raw)) return null;
    return raw;
  }
  if (typeof raw !== "string") return null;
  if (_userMapCache.has(raw)) return _userMapCache.get(raw);

  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch (e) {
    if (!_warnedMaps.has(raw)) {
      _warnedMaps.add(raw);
      // eslint-disable-next-line no-console
      console.warn(
        `[nima-plugin] NIMA_USER_MAP is not valid JSON, ignoring: ${e.message}`,
      );
    }
    _userMapCache.set(raw, null);
    return null;
  }
  // JSON.parse may return any JSON value — null, list, string, number.
  // Only object-shaped values have a meaningful key→name mapping; the
  // rest are operator misconfiguration and we degrade to the env
  // fallback rather than silently returning surprising results.
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    if (!_warnedMaps.has(raw)) {
      _warnedMaps.add(raw);
      // eslint-disable-next-line no-console
      console.warn(
        `[nima-plugin] NIMA_USER_MAP must be a JSON object, got ${
          Array.isArray(parsed) ? "array" : typeof parsed
        }; ignoring`,
      );
    }
    _userMapCache.set(raw, null);
    return null;
  }
  _userMapCache.set(raw, parsed);
  return parsed;
}

export function resolveHumanWho(ctx = {}, cfg = {}) {
  const fromCtx = (val) => typeof val === "string" && val.trim() ? val.trim() : null;

  const named = fromCtx(ctx.userName) || fromCtx(ctx.userDisplayName);
  if (named) return named;

  const userMap = _parseUserMap(process.env.NIMA_USER_MAP || cfg.userMap);
  if (userMap) {
    // Try the opaque id fields in priority order. Stringify so
    // numeric-looking ids (Telegram chat ids, Discord user ids)
    // match map keys regardless of caller-side typing.
    for (const key of [ctx.userId, ctx.senderId, ctx.from]) {
      if (key === undefined || key === null) continue;
      const mapped = userMap[String(key)];
      const cleaned = fromCtx(mapped);
      if (cleaned) return cleaned;
    }
  }

  const envDefault = fromCtx(cfg.humanWho);
  if (envDefault) return envDefault;

  return inferSender(null, ctx);
}
