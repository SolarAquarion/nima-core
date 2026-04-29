/**
 * nima-api.js — REST client to NIMA FastAPI server
 *
 * Thin fetch wrapper. All calls go to http://localhost:8766 by default.
 * Retry on transient errors (network, 5xx).
 * Circuit breaker prevents cascading failures when the API is slow/unresponsive.
 * Respects plugin config (baseUrl, topK, memoryTypes, retrieveMethod, userId).
 *
 * Co-Authored-By: Nova <nova@nova.ai>
 */

// No string fallback for the base URL — read NIMA_API_URL or fail loud at
// createNimaApi(). Hardcoding localhost here used to silently break clients
// whose NIMA API runs over Tailscale or on a non-default port.
const DEFAULT_BASE_URL = process.env.NIMA_API_URL || null;
const DEFAULT_TOP_K = 7;
const DEFAULT_MEMORY_TYPES = ["episodic", "semantic", "profile", "case", "skill"];
const DEFAULT_RETRIEVE_METHOD = "hebbian_rrf";

const MAX_RETRIES = 2;
const BASE_DELAY_MS = 300;
const REQUEST_TIMEOUT_MS = 5000; // 5s — keep it tight to avoid blocking prompt builds

// ── Circuit breaker ──────────────────────────────────────────────────────────

/**
 * Simple per-endpoint circuit breaker.
 * When tripped, the circuit stays open for `resetAfterMs` milliseconds.
 * In open state, requests fail fast with a DEGRADED marker instead of hanging.
 */
class CircuitBreaker {
  constructor(failureThreshold = 3, resetAfterMs = 30000) {
    this.failureThreshold = failureThreshold;
    this.resetAfterMs = resetAfterMs;
    this.failures = 0;
    this.openedAt = null;
    this._halfOpen = false;
  }

  get isOpen() {
    if (this.openedAt === null) return false;
    if (Date.now() - this.openedAt > this.resetAfterMs) {
      // Auto-transition to half-open (allow one test request)
      this._halfOpen = true;
      return false;
    }
    return true;
  }

  trip() {
    this.failures++;
    if (this.failures >= this.failureThreshold && this.openedAt === null) {
      this.openedAt = Date.now();
      this._halfOpen = false;
    }
  }

  success() {
    this.failures = 0;
    this.openedAt = null;
    this._halfOpen = false;
  }

  /** Returns an error marker object if circuit is open/half-open and test should be skipped, null otherwise. */
  check() {
    if (this.openedAt !== null && Date.now() - this.openedAt < this.resetAfterMs && !this._halfOpen) {
      return { degraded: true, reason: "circuit_open", retryAfterMs: this.resetAfterMs - (Date.now() - this.openedAt) };
    }
    return null;
  }

  recordSuccess() {
    this.success();
  }

  recordFailure() {
    this.trip();
  }
}

const _breakers = new Map();

function getBreaker(name) {
  if (!_breakers.has(name)) _breakers.set(name, new CircuitBreaker());
  return _breakers.get(name);
}

// ── Retry helpers ─────────────────────────────────────────────────────────────

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const isRetryable = (status) => status === 429 || (status >= 500 && status < 600);

async function fetchWithRetry(url, options, breaker, retries = MAX_RETRIES) {
  // Fast-fail if circuit is open (don't even try to contact the API)
  const degraded = breaker.check();
  if (degraded) {
    throw Object.assign(new Error(`NIMA circuit breaker open`), degraded);
  }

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
      // Success or terminal failure (4xx, non-retryable 5xx) — record and return
      if (res.ok) {
        breaker.recordSuccess();
      } else {
        breaker.recordFailure();
      }
      return res;
    } catch (err) {
      lastErr = err;
      breaker.recordFailure();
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
  const resolved = config.baseUrl || DEFAULT_BASE_URL;
  if (!resolved) {
    throw new Error(
      "createNimaApi: NIMA_API_URL is not set and no baseUrl was provided in plugin config. "
      + "Set NIMA_API_URL in ~/.nima/.env (e.g. http://127.0.0.1:8766)."
    );
  }
  const baseUrl = resolved.replace(/\/$/, "");
  const defaultTopK = config.topK ?? DEFAULT_TOP_K;
  const defaultTypes = config.memoryTypes ?? DEFAULT_MEMORY_TYPES;
  const defaultMethod = config.retrieveMethod ?? DEFAULT_RETRIEVE_METHOD;
  const defaultUserId = config.userId ?? null;

  const headers = { "Content-Type": "application/json" };

  const retrieveBreaker = getBreaker(`retrieve:${baseUrl}`);
  const memorizeBreaker = getBreaker(`memorize:${baseUrl}`);
  const profileBreaker = getBreaker(`profile:${baseUrl}`);

  /**
   * Retrieve relevant memories for a query.
   * Returns [] gracefully if circuit is open or API is unreachable.
   *
   * @param {{ query: string, topK?: number, types?: string[], method?: string, userId?: string }} params
   * @returns {Promise<{ memories: import('./formatter.js').RawMemory[], degraded: boolean }>}
   */
  async function retrieve({ query, topK, types, method, userId, currentAffect, affectWeight } = {}) {
    const degraded = retrieveBreaker.check();
    if (degraded) {
      console.warn(`[nima-api] /retrieve degraded (circuit open, retry in ${Math.round(degraded.retryAfterMs / 1000)}s)`);
      return { memories: [], degraded: true };
    }

    try {
      const body = {
        query,
        topK: topK ?? defaultTopK,
        types: types ?? defaultTypes,
        method: method ?? defaultMethod,
        userId: userId ?? defaultUserId,
        ...(currentAffect != null && { currentAffect, affectWeight }),
      };

      const res = await fetchWithRetry(`${baseUrl}/retrieve`, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
      }, retrieveBreaker);

      if (!res.ok) {
        const text = await res.text().catch(() => "");
        console.error(`[nima-api] /retrieve ${res.status}: ${text.slice(0, 200)}`);
        return { memories: [], degraded: false };
      }

      const data = await res.json();
      return { memories: data.memories ?? [], degraded: false };
    } catch (err) {
      if (err.degraded) {
        return { memories: [], degraded: true };
      }
      console.error(`[nima-api] /retrieve fetch error: ${err.message}`);
      retrieveBreaker.recordFailure();
      return { memories: [], degraded: false };
    }
  }

  /**
   * Persist a conversation turn to NIMA memory.
   * Fire-and-forget — errors are logged but don't propagate.
   *
   * @param {{ messages: object[], toolCalls?: object[], userId?: string, sessionKey?: string, conversationId?: string, workspacePath?: string, boundaryDetection?: boolean, sessionEnded?: boolean }} params
   * @returns {Promise<{ ok: boolean, stored: boolean, message: string }>}
   */
  async function memorize({ messages, toolCalls = [], userId, sessionKey, conversationId, workspacePath, boundaryDetection, sessionEnded } = {}) {
    const degraded = memorizeBreaker.check();
    if (degraded) {
      console.warn(`[nima-api] /memorize degraded (circuit open) — skipping store`);
      return { ok: false, stored: false, message: "circuit_open", elapsed_ms: 0 };
    }

    try {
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
      }, memorizeBreaker);

      if (!res.ok) {
        const text = await res.text().catch(() => "");
        console.error(`[nima-api] /memorize ${res.status}: ${text.slice(0, 200)}`);
        return { ok: false, stored: false, message: `http_${res.status}`, elapsed_ms: 0 };
      }

      return res.json();
    } catch (err) {
      if (err.degraded) {
        return { ok: false, stored: false, message: "circuit_open", elapsed_ms: 0 };
      }
      console.error(`[nima-api] /memorize fetch error: ${err.message}`);
      memorizeBreaker.recordFailure();
      return { ok: false, stored: false, message: err.message, elapsed_ms: 0 };
    }
  }

  /**
   * Fetch user profile from NIMA.
   *
   * @param {string} userId
   * @returns {Promise<object>}
   */
  async function getProfile(userId) {
    const degraded = profileBreaker.check();
    if (degraded) {
      return { user_id: userId ?? defaultUserId, facts: [], preferences: {}, relationship_graph: {}, version: 0, updated_at: new Date().toISOString() };
    }

    try {
      const id = userId ?? defaultUserId;
      if (!id) throw new Error("getProfile: userId is required");

      const res = await fetchWithRetry(`${baseUrl}/profile/${encodeURIComponent(id)}`, {
        method: "GET",
        headers,
      }, profileBreaker);

      if (!res.ok) {
        const text = await res.text().catch(() => "");
        console.error(`[nima-api] /profile ${res.status}: ${text.slice(0, 200)}`);
        return { user_id: id, facts: [], preferences: {}, relationship_graph: {}, version: 0, updated_at: new Date().toISOString() };
      }

      return res.json();
    } catch (err) {
      if (err.degraded) {
        return { user_id: userId ?? defaultUserId, facts: [], preferences: {}, relationship_graph: {}, version: 0, updated_at: new Date().toISOString() };
      }
      console.error(`[nima-api] /profile fetch error: ${err.message}`);
      profileBreaker.recordFailure();
      return { user_id: userId ?? defaultUserId, facts: [], preferences: {}, relationship_graph: {}, version: 0, updated_at: new Date().toISOString() };
    }
  }

  /**
   * Liveness check. Returns true if NIMA API is reachable.
   *
   * @returns {Promise<boolean>}
   */
  async function health() {
    try {
      const res = await fetchWithRetry(`${baseUrl}/health`, { method: "GET", headers }, getBreaker(`health:${baseUrl}`));
      return res.ok;
    } catch {
      return false;
    }
  }

  const precognitionsBreaker = getBreaker(`precognitions:${baseUrl}`);
  const precognitionsPrepareBreaker = getBreaker(`precognitions-prepare:${baseUrl}`);

  /**
   * Fire-and-forget refresh of PREP_DIR/latest.json on the server side.
   * Caller should not await for latency — use .catch(noop) at the call site.
   *
   * @returns {Promise<{ status: string }>}
   */
  async function preparePrecognitions() {
    const degraded = precognitionsPrepareBreaker.check();
    if (degraded) return { status: "degraded" };
    try {
      const res = await fetchWithRetry(
        `${baseUrl}/precognitions/prepare`,
        { method: "POST", headers },
        precognitionsPrepareBreaker,
      );
      if (!res.ok) return { status: "error" };
      return await res.json();
    } catch (err) {
      if (err.degraded) return { status: "degraded" };
      precognitionsPrepareBreaker.recordFailure();
      return { status: "error" };
    }
  }

  /**
   * Fetch current precognitions (compact + rich + raw) from the API.
   * Call preparePrecognitions() fire-and-forget before this to ensure freshness.
   *
   * @param {{ topK?: number }} options
   * @returns {Promise<{ compact: string|null, rich: string|null, precognitions: object[], count: number, degraded: boolean }>}
   */
  async function getPrecognitions({ topK = 5 } = {}) {
    const degraded = precognitionsBreaker.check();
    if (degraded) {
      return { compact: null, rich: null, precognitions: [], count: 0, degraded: true };
    }
    try {
      const res = await fetchWithRetry(
        `${baseUrl}/precognitions?top_k=${encodeURIComponent(topK)}`,
        { method: "GET", headers },
        precognitionsBreaker,
      );
      if (!res.ok) {
        return { compact: null, rich: null, precognitions: [], count: 0, degraded: false };
      }
      const data = await res.json();
      return {
        compact: data.compact ?? null,
        rich: data.rich ?? null,
        precognitions: data.precognitions ?? [],
        count: data.count ?? 0,
        oldestPredictionAgeSec: data.oldest_prediction_age_sec ?? null,
        degraded: false,
      };
    } catch (err) {
      if (err.degraded) return { compact: null, rich: null, precognitions: [], count: 0, degraded: true };
      console.error(`[nima-api] /precognitions fetch error: ${err.message}`);
      precognitionsBreaker.recordFailure();
      return { compact: null, rich: null, precognitions: [], count: 0, degraded: false };
    }
  }

  return { retrieve, memorize, getProfile, health, getPrecognitions, preparePrecognitions };
}