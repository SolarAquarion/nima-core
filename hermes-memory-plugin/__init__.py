"""NIMA Memory Provider for Hermes Agent.

Thin HTTP bridge that wires Hermes' MemoryProvider lifecycle into the NIMA
v4.0 memory system. All retrieval, graph traversal, affect tagging,
boundary detection, and federation sync happen inside NIMA — this plugin
just forwards turns and recalls context.

Environment variables (all optional):
  NIMA_API_URL        — NIMA FastAPI base URL (default: http://localhost:8766)
  NIMA_BOT_NAME       — Memory namespace / user_id (default: $USER). Drives
                        the `userId` field on /memorize and /retrieve so
                        Hermes' writes land in the same pool as the rest of
                        this operator's bot/agent traffic. Stays constant
                        across multi-human sessions ("Option A": shared
                        namespace, distinct authorship).
  NIMA_HUMAN_WHO      — Default human-author identity stamped on user-role
                        rows' `who` column when the gateway hasn't supplied
                        a per-session identity (default: "human"). MUST
                        NEVER fall back to NIMA_BOT_NAME; the bot's name
                        is not a valid attribution for the human's turn.
  NIMA_USER_MAP       — Optional JSON map from gateway user_id to canonical
                        human name. When the Hermes gateway calls
                        ``initialize(user_id=...)`` for a session, the
                        plugin looks up that id in this map and uses the
                        result as the per-session ``who``. Lets a multi-
                        human gateway attribute each turn to the correct
                        speaker without baking the operator's identities
                        into source. Shape: ``{"<id>":"<canonical>", ...}``.
                        Falls back to NIMA_HUMAN_WHO when an id has no
                        entry. Operators populate this in their own
                        ``~/.nima/.env``; never commit values.
  NIMA_AGENT_ID       — Agent attribution stamped on assistant-role rows
                        (default: hermes@<hostname>)
  NIMA_HOOK_TOP_K     — Recall depth for prefetch (default: 7)
  NIMA_MEMORY_TYPES   — Comma-separated memory type filter
  NIMA_BOUNDARY_DETECTION — Enable Phase-8 boundary buffering (default: true)
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from agent.memory_provider import MemoryProvider

try:
    from .affect_analyzer import infer_affect, format_affect, dominant_affect
except ImportError:
    # Fallback when loaded outside Hermes plugin system
    from affect_analyzer import infer_affect, format_affect, dominant_affect

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://localhost:8766"
DEFAULT_TOP_K = 7
DEFAULT_MEMORY_TYPES = ["episodic", "semantic", "profile", "case", "skill"]
DEFAULT_TIMEOUT = 8  # seconds — retrieval under load (concurrent agents, backfill) can hit 3s+; 4s caused spurious timeouts and silent memory loss


# ---------------------------------------------------------------------------
# Env helper — fallback to ~/.nima/.env if var not in os.environ
# ---------------------------------------------------------------------------

_NIMA_DOTENV_CACHE: Optional[Dict[str, str]] = None


def _read_nima_dotenv() -> Dict[str, str]:
    """Parse ~/.nima/.env into a dict (cached)."""
    global _NIMA_DOTENV_CACHE
    if _NIMA_DOTENV_CACHE is not None:
        return _NIMA_DOTENV_CACHE
    env_path = os.path.expanduser("~/.nima/.env")
    result: Dict[str, str] = {}
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    result[key.strip()] = val.strip().strip('"\'')
    except Exception:
        pass
    _NIMA_DOTENV_CACHE = result
    return result


def _env_with_fallback(key: str, default: str = "") -> str:
    """Read env var, falling back to ~/.nima/.env, then default."""
    return os.environ.get(key, _read_nima_dotenv().get(key, default))


def _resolve_human_who(kwargs: Dict[str, Any]) -> str:
    """Per-session canonical human identity resolution.

    Resolution order:

      1. ``kwargs["user_name"]`` — gateway provided a canonical name
         directly (most precise; trusted as-is when stripped non-empty).
      2. ``NIMA_USER_MAP`` lookup against ``kwargs["user_id"]`` — gateway
         identifies the speaker only by an opaque id (Telegram chat id,
         Discord user id, etc.) and the operator has mapped that id to
         a canonical name in their local env. Map values are passed
         through unmodified.
      3. ``NIMA_HUMAN_WHO`` env — single-human fallback, current
         single-user behavior.
      4. ``"human"`` — generic placeholder; the bot's name is never
         valid here.

    The bot identity (``NIMA_BOT_NAME`` / ``self._user_id``) is
    deliberately NOT in the chain. Stamping the bot's name on a
    human-authored row is the failure mode that keeps recurring across
    integrations; this helper exists specifically to keep the human's
    ``who`` column distinct from the namespace.
    """
    name = kwargs.get("user_name")
    if isinstance(name, str) and name.strip():
        return name.strip()

    raw_map = _env_with_fallback("NIMA_USER_MAP", "").strip()
    if raw_map:
        user_map: Dict[str, Any] = {}
        try:
            parsed = json.loads(raw_map)
        except Exception as exc:
            logger.warning("NIMA_USER_MAP is not valid JSON, ignoring: %s", exc)
            parsed = None
        # json.loads returns whatever the input encodes — list, string,
        # number, null. Only dict shapes have a meaningful `.get()`;
        # anything else is operator misconfiguration and we degrade to
        # the env fallback rather than crashing the session at init.
        if isinstance(parsed, dict):
            user_map = parsed
        elif parsed is not None:
            logger.warning(
                "NIMA_USER_MAP must be a JSON object (got %s), ignoring",
                type(parsed).__name__,
            )
        gw_id = kwargs.get("user_id")
        if gw_id is not None:
            mapped = user_map.get(str(gw_id))
            if isinstance(mapped, str) and mapped.strip():
                return mapped.strip()

    fallback = _env_with_fallback("NIMA_HUMAN_WHO", "").strip()
    return fallback or "human"


# ---------------------------------------------------------------------------
# Thin NIMA HTTP client (sync, zero extra deps)
# ---------------------------------------------------------------------------

class _NimaClient:
    """Synchronous HTTP client to the NIMA FastAPI server."""

    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _post(self, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            f"{self.base_url}{endpoint}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"NIMA POST {endpoint} failed: {exc}") from exc

    def _get(self, endpoint: str) -> Dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}{endpoint}",
            headers={"Content-Type": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"NIMA GET {endpoint} failed: {exc}") from exc

    def health(self) -> bool:
        try:
            self._get("/health")
            return True
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError):
            return False

    def retrieve(self, query: str, user_id: str, top_k: int,
                 memory_types: List[str],
                 current_affect: Optional[List[float]] = None,
                 affect_weight: float = 0.3) -> List[Dict[str, Any]]:
        payload = {
            "query": query,
            "userId": user_id,
            "topK": top_k,
            "types": memory_types,
            "method": "hebbian_rrf",
            "affectWeight": affect_weight,
        }
        if current_affect and len(current_affect) == 7:
            payload["currentAffect"] = current_affect
        result = self._post("/retrieve", payload)
        return result.get("memories") or result.get("results") or []

    def memorize(self, messages: List[Dict[str, Any]], user_id: str,
                 session_key: str, conversation_id: str,
                 boundary_detection: bool, session_ended: bool) -> Dict[str, Any]:
        return self._post("/memorize", {
            "messages": messages,
            "userId": user_id,
            "sessionKey": session_key,
            "conversationId": conversation_id,
            "boundaryDetection": boundary_detection,
            "sessionEnded": session_ended,
        })

    def profile(self, user_id: str) -> Dict[str, Any]:
        return self._get(f"/profile/{urllib.parse.quote(user_id, safe='')}")

    def detect_affect(self, text: str, fast: bool = True) -> Optional[list]:
        """Call POST /affect/detect. Returns 7-element list or None on failure."""
        payload: Dict[str, Any] = {"text": text, "fast": fast}
        try:
            result = self._post("/affect/detect", payload)
            affect = result.get("affect")
            if isinstance(affect, list) and len(affect) == 7:
                return affect
        except Exception:
            pass
        return None


# ---------------------------------------------------------------------------
# MemoryProvider implementation
# ---------------------------------------------------------------------------

class NimaMemoryProvider(MemoryProvider):
    """Hermes → NIMA memory bridge.

    Lifecycle mapping:
      prefetch(query)        → POST /retrieve
      sync_turn(user, asst)  → POST /memorize
      on_session_end()       → POST /memorize  with sessionEnded=true
      on_memory_write()      → POST /memorize  (mirror built-in writes)
      on_delegation()        → POST /memorize  (task + result as observation)
    """

    def __init__(self):
        self._client: Optional[_NimaClient] = None
        self._base_url = ""
        self._user_id = ""
        self._agent_id = ""
        self._top_k = DEFAULT_TOP_K
        self._memory_types = list(DEFAULT_MEMORY_TYPES)
        self._boundary_detection = True
        self._session_id = ""
        self._prefetch_result = ""
        self._prefetch_lock = threading.Lock()
        self._prefetch_thread: Optional[threading.Thread] = None
        self._sync_thread: Optional[threading.Thread] = None
        self._turn_count = 0
        self._enabled = True
        self._current_affect: List[float] = [0.0] * 7
        self._affect_weight = 0.3
        self._affect_history: List[List[float]] = []
        self._affect_lock = threading.Lock()
        self._prefetch_seq = 0
        self._sync_sem = threading.Semaphore(3)  # allows up to 3 concurrent sync threads
        self._last_flush_thread: Optional[threading.Thread] = None

    # -- Identification -------------------------------------------------------

    @property
    def name(self) -> str:
        return "nima"

    # -- Availability ---------------------------------------------------------

    def is_available(self) -> bool:
        """Return True if NIMA_API_URL is set or localhost:8766 is healthy.

        No network calls by default -- we just check for explicit config.
        If NIMA_API_URL is unset we do a quick socket check to avoid
        blocking agent startup when NIMA isn't running.
        """
        explicit_url = os.environ.get("NIMA_API_URL", "")
        if explicit_url:
            return True
        # Quick localhost:8766 connectivity probe (non-blocking, cached)
        now = os.times().elapsed
        if getattr(self, "_avail_cache_time", 0) + 5.0 > now:
            return getattr(self, "_avail_cache_val", False)
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.5)
            sock.connect(("127.0.0.1", 8766))
            sock.close()
            self._avail_cache_val = True
        except Exception:
            self._avail_cache_val = False
        self._avail_cache_time = now
        return self._avail_cache_val

    # -- Config ---------------------------------------------------------------

    def get_config_schema(self) -> List[Dict[str, Any]]:
        return [
            {
                "key": "api_url",
                "description": "NIMA FastAPI base URL",
                "default": DEFAULT_BASE_URL,
                "env_var": "NIMA_API_URL",
            },
            {
                "key": "bot_name",
                "description": "Memory namespace / user_id",
                "default": os.environ.get("USER", "user"),
                "env_var": "NIMA_BOT_NAME",
            },
            {
                "key": "human_who",
                "description": (
                    "Canonical human-author identity stamped on user-role "
                    "rows' `who` column. Set this to the operator's name so "
                    "retrieval-by-author works; the bot's name is never a "
                    "valid fallback. Defaults to 'human' when unset."
                ),
                "default": "human",
                "env_var": "NIMA_HUMAN_WHO",
            },
            {
                "key": "agent_id",
                "description": "Agent attribution for assistant turns (e.g. hermes@host)",
                "default": f"hermes@{socket.gethostname()}",
                "env_var": "NIMA_AGENT_ID",
            },
            {
                "key": "top_k",
                "description": "Recall depth for prefetch",
                "default": DEFAULT_TOP_K,
            },
            {
                "key": "boundary_detection",
                "description": "Enable Phase-8 topic-boundary buffering",
                "default": True,
            },
        ]

    def save_config(self, values: Dict[str, Any], hermes_home: str) -> None:
        """Env-var-only provider — no native config file needed."""
        pass

    # -- Lifecycle ------------------------------------------------------------

    def initialize(self, session_id: str, **kwargs) -> None:
        if self._client is not None:
            logger.debug("NimaMemoryProvider already initialized")
            return

        self._base_url = _env_with_fallback("NIMA_API_URL", DEFAULT_BASE_URL)
        self._user_id = _env_with_fallback("NIMA_BOT_NAME",
                                            os.environ.get("USER", "user"))
        # Canonical human-author identity — stamped on user-role messages'
        # `who` column. The Hermes gateway (or any other host) can pass
        # the speaker's identity as ``user_name`` / ``user_id`` kwargs at
        # session-init time, and operators can map opaque ids to
        # canonical names via NIMA_USER_MAP for multi-human gateways.
        # Falls back to NIMA_HUMAN_WHO env, then "human". `_user_id`
        # (bot namespace) is intentionally NOT in this chain — that's
        # the column-conflation bug we keep correcting across hooks.
        self._human_who = _resolve_human_who(kwargs)
        try:
            host = socket.gethostname()
        except Exception:
            host = "localhost"
        self._agent_id = _env_with_fallback("NIMA_AGENT_ID", f"hermes@{host}")

        try:
            self._top_k = int(_env_with_fallback("NIMA_HOOK_TOP_K", str(DEFAULT_TOP_K)))
        except ValueError:
            logger.warning("Invalid NIMA_HOOK_TOP_K, using default %s", DEFAULT_TOP_K)
            self._top_k = DEFAULT_TOP_K

        self._boundary_detection = (
            _env_with_fallback("NIMA_BOUNDARY_DETECTION", "true").lower() != "false"
        )

        try:
            self._affect_weight = float(_env_with_fallback("NIMA_AFFECT_WEIGHT", "0.3"))
        except ValueError:
            logger.warning("Invalid NIMA_AFFECT_WEIGHT, using default 0.3")
            self._affect_weight = 0.3

        self._session_id = session_id

        # Parse comma-separated memory types
        raw_types = _env_with_fallback("NIMA_MEMORY_TYPES", "")
        if raw_types:
            self._memory_types = [t.strip() for t in raw_types.split(",") if t.strip()]

        self._client = _NimaClient(self._base_url)

        # Validate connectivity
        if not self._client.health():
            self._enabled = False
            logger.warning(
                "NIMA memory provider initialized but API is not reachable at %s -- "
                "memory operations disabled",
                self._base_url,
            )
        else:
            logger.info(
                "NIMA memory provider active: url=%s user=%s agent=%s",
                self._base_url, self._user_id, self._agent_id,
            )

    def shutdown(self) -> None:
        """Flush any pending sync thread before exit."""
        if self._sync_thread and self._sync_thread.is_alive():
            self._sync_thread.join(timeout=5.0)
        if self._last_flush_thread and self._last_flush_thread.is_alive():
            self._last_flush_thread.join(timeout=5.0)
        self._client = None

    # -- Context injection ----------------------------------------------------

    def system_prompt_block(self) -> str:
        """Static prompt block explaining NIMA is active."""
        return (
            "You are connected to NIMA (Neural Intelligence Memory Architecture) — "
            "a persistent memory mesh with affective tagging, graph traversal, and "
            "federation. Relevant memories are injected automatically before each turn. "
            "You may also use nima_recall and nima_memorize tools for explicit control."
        )

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Return cached recall result for this turn.

        The actual HTTP call is fired in queue_prefetch() after the previous
        turn completes, so this method is instantaneous.
        """
        with self._prefetch_lock:
            result = self._prefetch_result
            self._prefetch_result = ""  # consume
            return result

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        """Fire a background /retrieve for the NEXT turn.

        Infers the emotional tone of the query and passes a Panksepp
        seven-D affect vector to NIMA so retrieval can boost emotionally
        resonant memories.
        """
        if not self._client or not self._enabled:
            return

        # Thread-safe affect update with local snapshot
        with self._affect_lock:
            self._current_affect = infer_affect(query, previous_vector=self._current_affect)
            self._affect_history.append(list(self._current_affect))
            if len(self._affect_history) > 50:
                self._affect_history.pop(0)
            local_affect = list(self._current_affect)

        # Increment sequence for stale-result rejection
        self._prefetch_seq += 1
        my_seq = self._prefetch_seq

        def _do_prefetch():
            # Get server-side affect vector (same algorithm as memory_affective_tags)
            # fast=True uses keyword fallback (~1ms) instead of LLM (~1500ms)
            prefetch_affect = local_affect
            server_affect = self._client.detect_affect(query, fast=True)
            if server_affect:
                prefetch_affect = server_affect
                # Keep provider state in sync with server-side affect
                with self._affect_lock:
                    self._current_affect = list(server_affect)
                    self._affect_history.append(list(server_affect))
                    if len(self._affect_history) > 50:
                        self._affect_history.pop(0)
            else:
                logger.debug("[nima] /affect/detect failed in prefetch, using local heuristics")

            try:
                memories = self._client.retrieve(
                    query=query,
                    user_id=self._user_id,
                    top_k=self._top_k,
                    memory_types=self._memory_types,
                    current_affect=prefetch_affect,
                    affect_weight=self._affect_weight,
                )
            except Exception as exc:
                logger.debug("[nima] prefetch retrieve error: %s", exc)
                return

            if not memories:
                return

            dom_name, dom_val = dominant_affect(prefetch_affect)
            lines = [
                "<nima_memory>",
                f"Relevant memories (top {len(memories)}) -- affect: {dom_name}={dom_val:.2f}:",
            ]
            for i, m in enumerate(memories, 1):
                text = (m.get("content") or m.get("text") or "").strip()[:280]
                mtype = m.get("memory_type") or m.get("type") or "memory"
                score = m.get("score") or m.get("relevance")
                score_str = f" [{score:.2f}]" if isinstance(score, (int, float)) else ""
                if text:
                    lines.append(f"{i}. [{mtype}]{score_str} {text}")
            lines.append("</nima_memory>")

            with self._prefetch_lock:
                if my_seq == self._prefetch_seq:
                    self._prefetch_result = "\n".join(lines)

        self._prefetch_thread = threading.Thread(
            target=_do_prefetch, daemon=True, name="nima-prefetch"
        )
        self._prefetch_thread.start()

    # -- Persistence ----------------------------------------------------------

    def sync_turn(self, user_content: str, assistant_content: str,
                  *, session_id: str = "") -> None:
        """Persist a completed turn to NIMA.

        Non-blocking -- the HTTP call runs in a daemon thread.
        """
        if not self._client or not self._enabled:
            return

        acquired = self._sync_sem.acquire(blocking=False)
        if not acquired:
            logger.debug("[nima] sync queue full, skipping turn")
            return

        sid = session_id or self._session_id
        messages = [
            {"role": "user", "content": user_content, "who": self._human_who},
            {"role": "assistant", "content": assistant_content, "who": self._agent_id},
        ]

        def _sync():
            try:
                self._client.memorize(
                    messages=messages,
                    user_id=self._user_id,
                    session_key=sid,
                    conversation_id=sid,
                    boundary_detection=self._boundary_detection,
                    session_ended=False,
                )
                logger.debug("[nima] sync_turn ok for session %s", sid)
            except Exception as exc:
                logger.debug("[nima] sync_turn error: %s", exc)
            finally:
                self._sync_sem.release()

        self._sync_thread = threading.Thread(
            target=_sync, daemon=True, name="nima-sync"
        )
        self._sync_thread.start()

    # -- Optional hooks -------------------------------------------------------

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        """Track turn count for cadence-aware features."""
        self._turn_count = turn_number

    def on_session_end(self, messages: List[Dict[str, Any]]) -> None:
        """Force-flush boundary detector and store final session memory."""
        if not self._client:
            return

        sid = self._session_id
        # Extract last user/assistant pair for final memorize
        last_user = ""
        last_assistant = ""
        for msg in reversed(messages):
            role = msg.get("role", "")
            content = str(msg.get("content", ""))
            if role == "user" and not last_user:
                last_user = content
            elif role == "assistant" and not last_assistant:
                last_assistant = content
            if last_user and last_assistant:
                break

        def _flush() -> None:
            try:
                if last_user or last_assistant:
                    self._client.memorize(
                        messages=[
                            {"role": "user", "content": last_user or "(session end)", "who": self._human_who},
                            {"role": "assistant", "content": last_assistant or "(session end)", "who": self._agent_id},
                        ],
                        user_id=self._user_id,
                        session_key=sid,
                        conversation_id=sid,
                        boundary_detection=self._boundary_detection,
                        session_ended=True,
                    )
                logger.debug("[nima] on_session_end flushed for %s", sid)
            except Exception as exc:
                logger.debug("[nima] on_session_end error: %s", exc)

        self._last_flush_thread = threading.Thread(
            target=_flush, daemon=False, name="nima-session-end"
        )
        self._last_flush_thread.start()

    def on_memory_write(self, action: str, target: str, content: str) -> None:
        """Mirror built-in memory tool writes into NIMA.

        When the agent calls memory(action='add', target='memory', ...),
        we also persist it through NIMA so it participates in vector search,
        graph linking, affect tagging, and federation.
        """
        if not self._client or action not in ("add", "replace"):
            return

        def _mirror() -> None:
            try:
                # Agent-authored mirror: the agent itself called the
                # built-in memory tool, so the `who` column should be
                # the agent's id, not the human's. Earlier revisions
                # stamped this with `_user_id` (the bot, wrong) and
                # then `_human_who` (the human, also wrong since the
                # human didn't write the mirror note). The role stays
                # "user" because Hermes' buffer treats this as the
                # input side of the mirror turn.
                self._client.memorize(
                    messages=[
                        {
                            "role": "user",
                            "content": f"[{target}] {action}: {content}",
                            "who": self._agent_id,
                        },
                    ],
                    user_id=self._user_id,
                    session_key=f"builtin-{self._session_id}",
                    conversation_id=f"builtin-{self._session_id}",
                    boundary_detection=False,
                    session_ended=False,
                )
                logger.debug("[nima] mirrored built-in memory write")
            except Exception as exc:
                logger.debug("[nima] mirror write error: %s", exc)

        threading.Thread(target=_mirror, daemon=True, name="nima-mirror").start()

    def on_delegation(self, task: str, result: str, *,
                      child_session_id: str = "", **kwargs) -> None:
        """Store subagent delegation observations in NIMA.

        This lets the memory mesh accumulate knowledge about what was
        delegated and what came back, even though the subagent itself
        ran without a memory provider.
        """
        if not self._client:
            return

        def _store() -> None:
            try:
                # The "user" turn here is the *parent agent* issuing a
                # task to a subagent — not the human. Stamp it with
                # `_agent_id` (the parent's identity) so retrieval
                # filters like "show me everything david wrote" don't
                # surface delegation prompts the human never typed.
                self._client.memorize(
                    messages=[
                        {"role": "user", "content": f"[delegation] Task: {task}", "who": self._agent_id},
                        {"role": "assistant", "content": f"[delegation] Result: {result}", "who": self._agent_id},
                    ],
                    user_id=self._user_id,
                    session_key=child_session_id or self._session_id,
                    conversation_id=child_session_id or self._session_id,
                    boundary_detection=False,
                    session_ended=False,
                )
                logger.debug("[nima] stored delegation observation")
            except Exception as exc:
                logger.debug("[nima] delegation store error: %s", exc)

        threading.Thread(target=_store, daemon=True, name="nima-delegation").start()

    def on_pre_compress(self, messages: List[Dict[str, Any]]) -> str:
        """Before context compression, optionally extract key facts.

        We don't need to do much here — NIMA already stores every turn.
        But we can return a hint so the compressor preserves NIMA-related
        instructions.
        """
        return ""

    # -- Tools ----------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        """Expose explicit NIMA tools for model-driven recall and storage."""
        return [
            {
                "name": "nima_recall",
                "description": (
                    "Query NIMA's persistent memory mesh. Returns relevant memories "
                    "with semantic + keyword + Hebbian + graph traversal + affect resonance fusion. "
                    "Use this when you need specific past context that wasn't "
                    "automatically injected, or for deep memory archaeology."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Natural language query",
                        },
                        "top_k": {
                            "type": "integer",
                            "description": f"Max memories to return (default {self._top_k})",
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "nima_memorize",
                "description": (
                    "Explicitly persist a fact, insight, or conclusion to NIMA. "
                    "Use for important discoveries the user wants remembered, "
                    "or facts that should outlive this session."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "The memory text to persist",
                        },
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "nima_profile",
                "description": (
                    "Fetch the user's structured profile from NIMA. "
                    "Returns facts, preferences, and relationship graph."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
            {
                "name": "nima_affect",
                "description": (
                    "Show the current Panksepp 7-affect emotional state. "
                    "SEEKING=curiosity, RAGE=anger, FEAR=anxiety, LUST=desire, "
                    "CARE=nurturing, PANIC=distress, PLAY=joy. "
                    "Use to understand the emotional tone of the conversation."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
        ]

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any], **kwargs) -> str:
        if not self._client:
            return json.dumps({"error": "NIMA client not initialized"})

        if tool_name == "nima_recall":
            try:
                # Update affect from the query before recalling
                query = args["query"]
                with self._affect_lock:
                    self._current_affect = infer_affect(query, previous_vector=self._current_affect)
                    self._affect_history.append(list(self._current_affect))
                    if len(self._affect_history) > 50:
                        self._affect_history.pop(0)
                    local_affect = list(self._current_affect)
                memories = self._client.retrieve(
                    query=query,
                    user_id=self._user_id,
                    top_k=args.get("top_k", self._top_k),
                    memory_types=self._memory_types,
                    current_affect=local_affect,
                    affect_weight=self._affect_weight,
                )
                return json.dumps({
                    "memories": memories,
                    "count": len(memories),
                    "affect": format_affect(local_affect),
                }, indent=2)
            except Exception as exc:
                return json.dumps({"error": str(exc)})

        if tool_name == "nima_memorize":
            try:
                result = self._client.memorize(
                    messages=[
                        {"role": "user", "content": args["text"], "who": self._human_who},
                    ],
                    user_id=self._user_id,
                    session_key=self._session_id,
                    conversation_id=self._session_id,
                    boundary_detection=False,
                    session_ended=False,
                )
                return json.dumps(result, indent=2)
            except Exception as exc:
                return json.dumps({"error": str(exc)})

        if tool_name == "nima_profile":
            try:
                profile = self._client.profile(self._user_id)
                return json.dumps(profile, indent=2)
            except Exception as exc:
                return json.dumps({"error": str(exc)})

        if tool_name == "nima_affect":
            return json.dumps({
                "current_affect": {
                    "vector": self._current_affect,
                    "formatted": format_affect(self._current_affect),
                    "dominant": dominant_affect(self._current_affect),
                },
                "history_length": len(self._affect_history),
                "weight": self._affect_weight,
            }, indent=2)

        raise NotImplementedError(f"NIMA provider does not handle tool {tool_name}")


# ---------------------------------------------------------------------------
# Plugin entry point
# ---------------------------------------------------------------------------

def register(ctx) -> None:
    """Called by Hermes memory plugin discovery."""
    ctx.register_memory_provider(NimaMemoryProvider())
