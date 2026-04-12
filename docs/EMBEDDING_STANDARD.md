# NIMA Embedding Standard

**Status:** ✅ NIMA 2.0 Unified — 768D nomic-embed-text standard active

**Model:** nomic-embed-text (Ollama)  
**Dimensions:** 768  
**Provider:** http://localhost:11434  
**Module:** `nima_core.embeddings`

## Rules

All bots and modules MUST import from `nima_core.embeddings`.  
Do NOT call Voyage AI, OpenAI, or any external API directly.  
Do NOT use sqlite-lembed unless approved for a specific offline use case.

## Usage

```python
from nima_core.embeddings import embed, embed_batch, embed_to_bytes, bytes_to_embedding

# Single text → 768D float list
vec = embed("some text here")

# Batch → list of 768D float lists
vecs = embed_batch(["text one", "text two"])

# For SQLite BLOB storage
blob = embed_to_bytes("some text here")
vec  = bytes_to_embedding(blob)
```

## sqlite-rembed (SQL-layer embedding)

For SQL-triggered embedding (e.g. inside triggers or migrations), use `sqlite-rembed`
with the `nomic` provider registered against Ollama:

```python
import sqlite_rembed

def _register_embeddings(conn):
    sqlite_rembed.load(conn)
    conn.execute("""
        INSERT OR IGNORE INTO temp.rembed_clients(name, url, model)
        VALUES ('nomic', 'http://localhost:11434/api/embed', 'nomic-embed-text')
    """)
```

## Migration from Voyage AI (512D → 768D)

✅ **Migration Complete:** All embeddings now use the 768D standard.

Storage is split into two layers:
- `memory_nodes.embedding` — canonical float32 embedding blob stored with each memory
- `memories_vec` — sqlite-vec virtual table used as the fast ANN index

Current schema:

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[768]);
```

Notes:
- the real table name is **`memories_vec`** (plural)
- `memory_id` maps back to `memory_nodes(id)`
- `RRFRetriever` queries `memories_vec` first, then falls back to numpy cosine over `memory_nodes.embedding` if sqlite-vec is unavailable
- graph recall is layered on top of these vector seeds, not separate from them

Old embeddings were re-embedded via `scripts/backfill_embeddings.py`. The unified
DB schema stores dimension metadata — no manual checking needed.

## Available local models

| Model | Dims | Status |
|-------|------|--------|
| `nomic-embed-text` | 768 | **Primary — use this** |
| `mxbai-embed-large` | 1024 | Available as upgrade |
| `bge-m3` | varies | Backup |
