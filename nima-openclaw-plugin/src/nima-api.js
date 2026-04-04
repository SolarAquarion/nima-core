/**
 * nima-api.js — REST client to NIMA FastAPI server
 *
 * Thin fetch wrapper. All calls go to http://localhost:8766 by default.
 * Retry on transient errors (network, 5xx).
 * Respects plugin config (baseUrl, topK, memoryTypes, retrieveMethod, userId).
 *
 * Co-Authored-By: Nova <nova@nova.ai>
 */

const DEFAULT_BASE_URL = "http://localhost:8766";
const DEFAULT_TOP_K = 7;
const DEFAULT_MEMORY_TYPES = ["episodic", "semantic", "profile", "case", "skill"];
const DEFAULT_RETRIEVE_METHOD = "hebbian_rrf";

const MAX_RETRIES = 2;
const BASE_DELAY_MS = 300;
const REQUEST_TIMEOUT_MS = 8000;

// ── Retry helpers ─────────────────────────────────────────────────────────────

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const isRetryable = (status) => status === 429 || (status >= 500 && status < 600);

async function fetchWithRetry(url, options, retries = MAX_RETRIES) {
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      const res = await fetch(url, { ...options, signal: controller.signal });
      clearTimeout(timer);

      if (!res.ok && isRetryable(res.status) && attempt < retries) {
        const delay = BASE_DELAY_MS * Math.pow(2, attempt);
        await sleep(delay);
        continue;
      }
      return res;
    } catch (err) {
      lastErr = err;
      if (attempt < retries) {
        await sleep(BASE_DELAY_MS * Math.pow(2, attempt));
      }
    }
  }
  throw lastErr || new Error("fetchWithRetry: all attempts failed");
}

// ── API client factory ────────────────────────────────────────────────────────

/**
 * Create a NIMA API client bound to the given config.
 *
 * @param {object} config - Plugin config (baseUrl, topK, memoryTypes, retrieveMethod, userId)
 * @returns {{ retrieve, memorize, getProfile, health }}
 */
export function createNimaApi(config = {}) {
  const baseUrl = (config.baseUrl || DEFAULT_BASE_URL).replace(/\/$/, "");
  const defaultTopK = config.topK ?? DEFAULT_TOP_K;
  const defaultTypes = config.memoryTypes ?? DEFAULT_MEMORY_TYPES;
  const defaultMethod = config.retrieveMethod ?? DEFAULT_RETRIEVE_METHOD;
  const defaultUserId = config.userId ?? null;

  const headers = { "Content-Type": "application/json" };

  /**
   * Retrieve relevant memories for a query.
   *
   * @param {{ query: string, topK?: number, types?: string[], method?: string, userId?: string }} params
   * @returns {Promise<import('./formatter.js').RawMemory[]>}
   */
  async function retrieve({ query, topK, types, method, userId } = {}) {
    const body = {
      query,
      topK: topK ?? defaultTopK,
      types: types ?? defaultTypes,
      method: method ?? defaultMethod,
      userId: userId ?? defaultUserId,
    };

    const res = await fetchWithRetry(`${baseUrl}/retrieve`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });

    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`NIMA /retrieve ${res.status}: ${text.slice(0, 200)}`);
    }

    const data = await res.json();
    return data.memories ?? [];
  }

  /**
   * Persist a conversation turn to NIMA memory.
   *
   * @param {{ messages: object[], toolCalls?: object[], userId?: string, sessionKey?: string, conversationId?: string, workspacePath?: string, boundaryDetection?: boolean, sessionEnded?: boolean }} params
   * @returns {Promise<{ ok: boolean, stored: boolean, message: string }>}
   */
  async function memorize({ messages, toolCalls = [], userId, sessionKey, conversationId, workspacePath, boundaryDetection, sessionEnded } = {}) {
    const body = {
      messages,
      toolCalls,
      userId: userId ?? defaultUserId,
      sessionKey,
      conversationId,
      workspacePath,
      boundaryDetection,
      sessionEnded,
    };

    const res = await fetchWithRetry(`${baseUrl}/memorize`, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });

    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`NIMA /memorize ${res.status}: ${text.slice(0, 200)}`);
    }

    return res.json();
  }

  /**
   * Fetch user profile from NIMA.
   *
   * @param {string} userId
   * @returns {Promise<object>}
   */
  async function getProfile(userId) {
    const id = userId ?? defaultUserId;
    if (!id) throw new Error("getProfile: userId is required");

    const res = await fetchWithRetry(`${baseUrl}/profile/${encodeURIComponent(id)}`, {
      method: "GET",
      headers,
    });

    if (!res.ok) {
      const text = await res.text().catch(() => "");
      throw new Error(`NIMA /profile ${res.status}: ${text.slice(0, 200)}`);
    }

    return res.json();
  }

  /**
   * Liveness check. Returns true if NIMA API is reachable.
   *
   * @returns {Promise<boolean>}
   */
  async function health() {
    try {
      const res = await fetchWithRetry(`${baseUrl}/health`, { method: "GET", headers });
      return res.ok;
    } catch {
      return false;
    }
  }

  return { retrieve, memorize, getProfile, health };
}
