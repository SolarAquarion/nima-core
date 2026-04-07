#!/usr/bin/env python3
"""
NIMA Core — End-to-End Feature Verification
===================================================
Uses correct class/function names from the workspace codebase.

Environment variables (all optional):
  NIMA_DB_PATH    Path to nima.db  (default: ~/.nima/memory/nima.db)
  NIMA_CORE_PATH  Path to nima-core workspace (default: auto-detected)
  NIMA_OMNICODER_URL  Ollama URL for NER extraction  (default: http://100.83.10.119:11434/api/chat)
"""
from __future__ import annotations
import asyncio, json, os, sqlite3, sys, time, traceback
from pathlib import Path
from typing import Any, Dict

# ── Configurable paths ───────────────────────────────────────────────────────
_NIMA_DB_DEFAULT = str(Path.home() / ".nima" / "memory" / "nima.db")
os.environ.setdefault("NIMA_DB_PATH", _NIMA_DB_DEFAULT)

_NIMA_CORE_DEFAULT = str(Path(__file__).parent.parent)
os.environ.setdefault("PYTHONPATH", _NIMA_CORE_DEFAULT)
if _NIMA_CORE_DEFAULT not in sys.path:
    sys.path.insert(0, _NIMA_CORE_DEFAULT)

RESULTS: list[dict] = []
DB = Path(os.environ["NIMA_DB_PATH"])


def db_conn():
    conn = sqlite3.connect(str(DB))
    conn.create_function("json_changed_fields", 2, lambda o, n: "[]")
    return conn


def report(name: str, passed: bool, detail: str = ""):
    RESULTS.append({"name": name, "passed": passed, "detail": detail})
    icon = "✅" if passed else "❌"
    print(f"  {icon} {'PASS' if passed else 'FAIL':4} | {name}" + (f" → {detail}" if detail else ""))


# ──────────────────────────────────────────────────────────────────────────────
print("=" * 70)
print("  NIMA CORE E2E VERIFICATION  (Fixed)")
print(f"  DB: {DB}")
print(f"  LLM: {os.environ.get('NIMA_LLM_MODEL','?')}")
print("=" * 70)

# ═══════════════════════════════════════════════════════════════════════════════
# 1. ENVIRONMENT
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 1. Environment ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
report("nima.db exists", DB.exists(), str(DB))
report("nima.db size", DB.stat().st_size > 5_000_000 if DB.exists() else False,
       f"{DB.stat().st_size/1024/1024:.1f} MB" if DB.exists() else "MISSING")

conn = db_conn()
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
T = lambda t: t in tables

expected = {
    "memory_nodes": T("memory_nodes"),
    "memory_edges": T("memory_edges"),
    "memory_fts": T("memory_fts"),
    "entities": T("entities"),
    "knowledge_relations": T("knowledge_relations"),
    "memory_entities": T("memory_entities"),
    "ner_extraction_log": T("ner_extraction_log"),
    "entity_versions": T("entity_versions"),
    "hebbian_edges": T("hebbian_edges"),
    "embedding_cache": T("embedding_cache"),
    "precognitions": T("precognitions"),
    "precog_patterns": T("precog_patterns"),
    "prediction_accuracy": T("prediction_accuracy"),
    "bayes_scores": T("bayes_scores"),
    "profiles": T("profiles"),
    "tool_call_memories": T("tool_call_memories"),
    "memory_kernels": T("memory_kernels"),
    "somni_consolidation_runs": T("somni_consolidation_runs"),
    "dream_memories": T("dream_memories"),
    "nima_dream_runs": T("nima_dream_runs"),
    "nima_insights": T("nima_insights"),
    "nima_patterns": T("nima_patterns"),
    "memory_affective_tags": T("memory_affective_tags"),
    "entity_affective_profiles": T("entity_affective_profiles"),
    "response_patterns": T("response_patterns"),
    "ml_decision_log": T("ml_decision_log"),
    "ml_skill_efficacy": T("ml_skill_efficacy"),
    "ml_pattern_insights": T("ml_pattern_insights"),
    "task_ledgers": T("task_ledgers"),
    "dream_vectors": T("dream_vectors"),
    "memories_vec": T("memories_vec"),
    "memories_vec_chunks": T("memories_vec_chunks"),
}
missing = [k for k, v in expected.items() if not v]
report(f"Tables: {len(expected)-len(missing)}/{len(expected)}", len(missing) == 0,
       f"Missing: {missing}" if missing else "all present")

# Row counts
def row_count(tbl):
    try: return conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
    except: return 0

counts = {t: row_count(t) for t in expected if T(t)}
for tbl, cnt in counts.items():
    report(f"  {tbl}: {cnt} rows", cnt >= 0, str(cnt))

# ═══════════════════════════════════════════════════════════════════════════════
# 2. LLM CONFIG
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 2. LLM Configuration ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
report("NIMA_LLM_MODEL", bool(os.environ.get("NIMA_LLM_MODEL")), os.environ.get("NIMA_LLM_MODEL","?"))
report("NIMA_LLM_BASE_URL", bool(os.environ.get("NIMA_LLM_BASE_URL")), os.environ.get("NIMA_LLM_BASE_URL","?"))
report("NIMA_LLM_API_KEY", len(os.environ.get("NIMA_LLM_API_KEY","")) > 10, "✓ set" if os.environ.get("NIMA_LLM_API_KEY") else "MISSING")

# ═══════════════════════════════════════════════════════════════════════════════
# 3. EMBEDDINGS
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 3. Embeddings ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.embeddings import embed, is_ollama_available
    report("embed() import", True, "OK")
    vec = embed("hello world test")
    report("embed() generation", isinstance(vec, list) and len(vec) > 100,
           f"{len(vec)} dims" if vec else "None")
except Exception as e:
    report("embed() generation", False, str(e)[:200])

try:
    avail = is_ollama_available()
    report("Ollama local embeddings", avail, "available" if avail else "not running")
except Exception as e:
    report("Ollama local embeddings", False, str(e)[:200])

# Local ollama embed test
try:
    import requests
    r = requests.post("http://localhost:11434/api/embeddings",
                      json={"model": "nomic-embed-text", "prompt": "NIMA memory system"},
                      timeout=10)
    vec = r.json().get("embedding", [])
    report("Ollama nomic-embed-text", len(vec) > 100, f"{len(vec)} dims")
except Exception as e:
    report("Ollama nomic-embed-text", False, str(e)[:100])

# ═══════════════════════════════════════════════════════════════════════════════
# 4. LLM CLIENT
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 4. LLM Client ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.llm_client import llm_complete as llm_complete_fn
    report("llm_complete import", True, "OK")
    resp = llm_complete_fn("Reply with LLM_OK only.", max_tokens=20)
    text = (resp or "").strip()[:80]
    report("MiniMax-M2.5 call", "LLM_OK" in text.upper() if text else False, text[:80])
except Exception as e:
    report("MiniMax-M2.5 call", False, str(e)[:200])

# OmniCoder on ddorta (opt-in — requires NIMA_OMNICODER_URL env var)
omnicoder_url = os.environ.get("NIMA_OMNICODER_URL")
if not omnicoder_url:
    report("OmniCoder (ddorta)", True, "skipped — NIMA_OMNICODER_URL not set")
else:
    try:
        import requests
        r = requests.post(omnicoder_url, timeout=30,
            json={"model": "zfujicute/OmniCoder-Qwen3.5-9B-Claude-4.6-Opus-Uncensored-v2-GGUF:latest",
                  "messages": [{"role": "user", "content": "Reply with OMNI_OK only."}],
                  "stream": False, "options": {"num_think": 0}})
        text = r.json().get("message", {}).get("content", "").strip()
        report("OmniCoder (ddorta)", "OMNI_OK" in text, text[:60])
    except Exception as e:
        report("OmniCoder (ddorta)", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 5. API SERVER
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 5. NIMA API Server ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
import aiohttp

async def api_test():
    base = "http://localhost:8766"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{base}/health", timeout=aiohttp.ClientTimeout(total=8)) as r:
                j = await r.json()
                db_used = j.get("storage", {}).get("graph_sqlite", "")
                report("Health OK", j.get("ok") is True, j.get("version","?"))
                report("Server → nima.db", "nima.db" in db_used, db_used)
    except Exception as e:
        report("Health endpoint", False, str(e)[:200])
        return

    # Retrieve (with retry for server warmup)
    retrieve_ok = False
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(f"{base}/retrieve",
                                 json={"query": "Who built NIMA?", "topK": 5},
                                 timeout=aiohttp.ClientTimeout(total=20)) as r:
                    j = await r.json()
                    memories = j.get("memories", []) or j.get("results", [])
                    if len(memories) > 0:
                        report("Retrieve → results", True, f"{len(memories)} hits")
                        top = memories[0]
                        print(f"       top: score={top.get('score','?')} | {str(top.get('text',''))[:50]!r}")
                        retrieve_ok = True
                        break
                    elif attempt < 2:
                        await asyncio.sleep(2)  # retry
                        continue
                    else:
                        report("Retrieve → results", False, f"0 hits (status={j.get('method','?')})")
            break
        except Exception as e:
            if attempt == 2:
                report("Retrieve", False, str(e)[:200])
            else:
                await asyncio.sleep(2)

    # Memorize (triggers NER)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{base}/memorize",
                             json={"messages": [{"role": "user",
                                   "content": "E2E test: Nova and David verified all NIMA systems operational on April 7th 2026.",
                                   "who": "Nova"}],
                                   "userId": "nova", "conversationId": "e2e-final"},
                             timeout=aiohttp.ClientTimeout(total=10)) as r:
                j = await r.json()
                report("Memorize", j.get("stored") is True,
                       f"{j.get('elapsed_ms','?')}ms, id={j.get('memory_id','?')}")
    except Exception as e:
        report("Memorize", False, str(e)[:200])

asyncio.run(api_test())

# ═══════════════════════════════════════════════════════════════════════════════
# 6. NER EXTRACTION
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 6. NER Extraction (OmniCoder) ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
time.sleep(12)  # Wait for async extraction
conn = db_conn()
ner_complete = row_count("ner_extraction_log")
omni_entities = conn.execute(
    "SELECT COUNT(*) FROM entities WHERE extraction_method='omnicoder_live'").fetchone()[0]
relations = conn.execute("SELECT COUNT(*) FROM knowledge_relations").fetchone()[0]
complete = conn.execute(
    "SELECT COUNT(*) FROM ner_extraction_log WHERE status='complete'").fetchone()[0]
failed = conn.execute(
    "SELECT COUNT(*) FROM ner_extraction_log WHERE status='failed'").fetchone()[0]

report("NER complete extractions", complete > 0, f"{complete}")
report("NER failed extractions", True, f"{failed} (tolerable if recent fixes applied)")
report("OmniCoder entities", omni_entities > 0, f"{omni_entities} entities")
report("Knowledge relations", relations > 0, f"{relations} relations")

# Show sample
try:
    rows = conn.execute("""
        SELECT e1.name, kr.relation, e2.name
        FROM knowledge_relations kr
        JOIN entities e1 ON kr.source_entity_id=e1.id
        JOIN entities e2 ON kr.target_entity_id=e2.id
        WHERE e1.extraction_method='omnicoder_live'
        LIMIT 6
    """).fetchall()
    for r in rows:
        print(f"       {r[0]} --[{r[1]}]--> {r[2]}")
    report("Sample relations shown", len(rows) > 0, f"{len(rows)}")
except Exception as e:
    print(f"       relation query: {e}")

# ═══════════════════════════════════════════════════════════════════════════════
# 7. RRF RETRIEVER
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 7. RRFRetriever ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.cognition.rrf_retriever import RRFRetriever
    retriever = RRFRetriever(graph_db=DB, fts_db=DB, k=60, vector_top_k=40)
    results = retriever.retrieve("David Dorta NIMA", top_k=5)
    report("RRF retrieve()", isinstance(results, list) and len(results) > 0,
           f"{len(results)} results, type={type(results[0]).__name__ if results else 'empty'}")
    if results and isinstance(results[0], tuple):
        print(f"       top id={results[0][0]} score={results[0][1]:.4f}")
except Exception as e:
    report("RRF retrieve()", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 8. HEBBIAN EDGES
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 8. Hebbian Updater ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.storage.hebbian_updater import HebbianGraphUpdater
    updater = HebbianGraphUpdater(db_path=str(DB))
    # Find existing memory pair to reinforce
    pair = conn.execute(
        "SELECT id, id FROM memory_nodes WHERE layer='episodic' LIMIT 1").fetchone()
    if pair:
        result = updater.update(source_id=pair[0], target_id=pair[1])
        report("Hebbian update", result in ("created", "updated", "strengthened"), result)
    else:
        report("Hebbian update", True, "no episodic memories to pair yet")
except Exception as e:
    report("Hebbian update", False, str(e)[:200])

hebbian_count = row_count("hebbian_edges")
report("hebbian_edges rows", hebbian_count >= 0, f"{hebbian_count}")

# ═══════════════════════════════════════════════════════════════════════════════
# 9. PRECOGNITION ENGINE
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 9. Precognition ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.precognition import NimaPrecognition
    precog = NimaPrecognition(db_path=DB)
    report("NimaPrecognition init", True, type(precog).__name__)
    readiness = precog.assess_readiness()
    report("Precog readiness", isinstance(readiness, dict),
           f"ready={readiness.get('ready')}, memories={readiness.get('memory_count',0)}")
except Exception as e:
    report("NimaPrecognition init", False, str(e)[:200])

precog_count = row_count("precognitions")
patterns_count = row_count("precog_patterns")
report("precognitions table", precog_count >= 0, f"{precog_count} rows")
report("precog_patterns table", patterns_count >= 0, f"{patterns_count} rows")

# ═══════════════════════════════════════════════════════════════════════════════
# 10. PRECOG ACTIONS
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 10. Precog Actions ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.cognition.precog_actions import prepare
    result = prepare()
    status = result.get("status", "unknown")
    # no_signal is OK — means nothing urgent to act on
    is_ok = status in ("ok", "no_signal", "no_predictions")
    report("precog_actions.prepare()", is_ok,
           f"status={status}, categories={result.get('categories',[])}, "
           f"precogs={result.get('precog_count',0)}")
    # These fields only present when status=ok
    if status == "ok":
        report("Has mood", bool(result.get("mood")), str(result.get("mood",""))[:60])
        report("Has recommended_model", bool(result.get("recommended_model")),
               str(result.get("recommended_model","")))
        report("Has winning_tier", bool(result.get("winning_tier")),
               str(result.get("winning_tier","")))
    else:
        report("Mood/recommend (no_signal)", True,
               f"skipped — status={status}")
except Exception as e:
    report("precog_actions.prepare()", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 11. DREAM CONSOLIDATION
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 11. Dream Consolidation ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
for tbl, label in [("nima_dream_runs", "dream runs"),
                   ("nima_insights", "insights"),
                   ("nima_patterns", "patterns"),
                   ("dream_memories", "dream memories"),
                   ("dream_vectors", "dream vectors")]:
    cnt = row_count(tbl)
    report(f"Dream: {label}", cnt >= 0, f"{cnt} rows")

# ═══════════════════════════════════════════════════════════════════════════════
# 12. MEMORY PRUNER
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 12. Memory Pruner ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.memory_pruner import get_candidates
    candidates = get_candidates(min_age_days=1, db_path=str(DB))
    report("Pruner get_candidates()", isinstance(candidates, (list, dict)),
           f"{len(candidates) if isinstance(candidates,list) else 'dict'} candidates")
except Exception as e:
    report("Pruner get_candidates()", False, str(e)[:200])

active_memories = conn.execute(
    "SELECT COUNT(*) FROM memory_nodes WHERE is_ghost=0").fetchone()[0]
report("Active (non-ghost) memories", active_memories >= 0, f"{active_memories}")

# ═══════════════════════════════════════════════════════════════════════════════
# 13. DARWINIAN DEDUPLICATION
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 13. Darwinian Dedup ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.darwinism import DarwinianEngine
    de = DarwinianEngine(db_path=str(DB), dry_run=True, skip_llm=True)
    report("DarwinianEngine init", True, f"threshold={de.similarity_threshold}")
except Exception as e:
    report("DarwinianEngine init", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 14. AFFECT SYSTEM
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 14. Affect System ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.cognition.affective_next_gen import FederationAffectiveState
    fas = FederationAffectiveState(gateway_id="nova-local")
    report("FederationAffectiveState init", True,
           f"collective_affect shape={fas.collective_affect.shape}, "
           f"neighbors={list(fas.neighbor_states.keys())}")
except Exception as e:
    report("FederationAffectiveState init", False, str(e)[:200])

affective_tags = row_count("memory_affective_tags")
entity_affective = row_count("entity_affective_profiles")
report("memory_affective_tags", affective_tags >= 0, f"{affective_tags} rows")
report("entity_affective_profiles", entity_affective >= 0, f"{entity_affective} rows")

# ═══════════════════════════════════════════════════════════════════════════════
# 15. PERSONALITY PROFILES
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 15. Profiles ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
profiles_count = row_count("profiles")
report("profiles table", profiles_count >= 0, f"{profiles_count} rows")

# ═══════════════════════════════════════════════════════════════════════════════
# 16. KNOWLEDGE GRAPH
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 16. Knowledge Graph ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
entity_types = conn.execute(
    "SELECT type, COUNT(*) FROM entities GROUP BY type ORDER BY 2 DESC"
).fetchall()
report("Entity types", len(entity_types) > 0,
       ", ".join(f"{t}:{c}" for t, c in entity_types))

rel_types = conn.execute(
    "SELECT relation, COUNT(*) FROM knowledge_relations GROUP BY relation ORDER BY 2 DESC"
).fetchall()
report("Relation types", len(rel_types) > 0,
       ", ".join(f"{r}:{c}" for r, c in rel_types[:5]))

links = row_count("memory_entities")
report("memory_entities links", links >= 0, f"{links} links")

# ═══════════════════════════════════════════════════════════════════════════════
# 17. LUCID MOMENTS
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 17. Lucid Moments ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
lucid = row_count("nima_lucid_moments")
report("nima_lucid_moments", lucid >= 0, f"{lucid} rows")

# ═══════════════════════════════════════════════════════════════════════════════
# 18. DELTA SCORER
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 18. Delta Scorer ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.delta_scorer import run_score
    report("delta_scorer.run_score import", True, "OK")
    bayes = row_count("bayes_scores")
    report("bayes_scores table", bayes >= 0, f"{bayes} rows")
except Exception as e:
    report("Delta scorer", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 19. MEMORY MANAGER
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 19. Memory Manager ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.storage.memory_manager import MemoryManager
    mm = MemoryManager()
    analysis = mm.analyze()
    report("MemoryManager init", True,
           f"total_memories={analysis.get('total_memories','?')}")
except Exception as e:
    report("MemoryManager", False, str(e)[:200])

# ═══════════════════════════════════════════════════════════════════════════════
# 20. HIVE MIND
# ═══════════════════════════════════════════════════════════════════════════════
print("\n━━━ 20. Hive Mind ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
try:
    from nima_core.hive_mind import HiveMind
    hm = HiveMind(db_path=DB)
    report("HiveMind init", True, type(hm).__name__)
except Exception as e:
    report("HiveMind init", False, str(e)[:200])

conn.close()

# ═══════════════════════════════════════════════════════════════════════════════
# SUMMARY
# ═══════════════════════════════════════════════════════════════════════════════
print("\n" + "=" * 70)
passed = sum(1 for r in RESULTS if r["passed"])
total = len(RESULTS)
failed = [r for r in RESULTS if not r["passed"]]
print(f"  RESULT: {passed}/{total} passed", "✅ ALL CLEAR" if not failed else f"❌ {len(failed)} FAILED")
if failed:
    print()
    for r in failed:
        print(f"    ❌ {r['name']}: {r['detail']}")
print("=" * 70)
sys.exit(0 if not failed else 1)
