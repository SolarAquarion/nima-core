# NIMA Embedding Standard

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

Old embeddings stored as 512-float BLOBs are stale. On read, check `embedding_dim`:

- `NULL` or `512` → treat as stale, re-embed on next write
- `768` → current, use as-is

Run `scripts/backfill_embeddings.py` to re-embed all stale nodes in batch.

## Available local models

| Model | Dims | Status |
|-------|------|--------|
| `nomic-embed-text` | 768 | **Primary — use this** |
| `mxbai-embed-large` | 1024 | Available as upgrade |
| `bge-m3` | varies | Backup |
