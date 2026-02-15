/**
 * NIMA Graph Recall Hook — Session Bootstrap
 * 
 * Queries the three-layer experiential memory graph on session bootstrap
 * and injects relevant memories into agent context.
 * 
 * Uses: nima-memory/recall.js (graph-augmented, FTS5, lazy reconstruction)
 * Replaces: old lilu_core/cli/quick_recall.py based hook
 */

import { execFileSync } from "child_process";
import { existsSync, readFileSync, writeFileSync, unlinkSync, mkdtempSync } from "fs";
import { join, normalize, resolve } from "path";
import { homedir, tmpdir } from "os";

interface HookEvent {
  type: string;
  action: string;
  sessionKey: string;
  timestamp: Date;
  messages: string[];
  context: {
    workspaceDir?: string;
    sessionFile?: string;
    bootstrapFiles?: Array<{ path: string; content: string; source: string }>;
    cfg?: Record<string, unknown>;
  };
}

type HookHandler = (event: HookEvent) => Promise<void> | void;

const GRAPH_DB = join(homedir(), ".nima", "memory", "graph.sqlite");

/**
 * Validate path doesn't contain traversal attempts
 */
function isPathSafe(filePath: string, baseDir: string): boolean {
  const normalized = normalize(filePath);
  const resolved = resolve(normalized);
  const base = resolve(baseDir);
  return resolved.startsWith(base) && !normalized.includes("..") && !normalized.includes("~");
}

/**
 * Extract recent user messages from session transcript for query context
 */
function extractRecentContext(sessionFile: string): string {
  try {
    // Path safety check
    const homeDir = homedir();
    if (!isPathSafe(sessionFile, homeDir)) {
      console.error("[nima-recall] Path traversal detected in sessionFile:", sessionFile);
      return "";
    }

    const content = readFileSync(sessionFile, "utf-8");
    const lines = content.split("\n").filter(l => l.trim());
    
    // Parse JSONL — grab last few user messages
    const userMessages: string[] = [];
    for (const line of lines.slice(-20)) {
      try {
        const entry = JSON.parse(line);
        // Content type validation
        if (typeof entry !== "object" || entry === null) continue;
        if (entry.role === "user") {
          const text = typeof entry.content === "string" 
            ? entry.content 
            : Array.isArray(entry.content) 
              ? entry.content.filter((b: any) => b && typeof b === "object" && b.type === "text").map((b: any) => b.text).join(" ")
              : "";
          if (text.trim() && text.length > 5) {
            userMessages.push(text.trim());
          }
        }
      } catch { /* skip non-JSON lines */ }
    }
    
    return userMessages.slice(-3).join(" ").substring(0, 500);
  } catch (err) {
    console.error("[nima-recall] Error extracting context:", err instanceof Error ? err.message : String(err));
    return "";
  }
}

/**
 * Escape FTS5 special characters
 */
function escapeFTS5Query(query: string): string {
  // FTS5 special chars: " * AND OR NOT NEAR ( )
  // Quote the entire query to treat it as a phrase
  return `"${query.replace(/"/g, '""')}"`;
}

/**
 * Escape SQL LIKE wildcards
 */
function escapeLikeWildcards(text: string): string {
  return text.replace(/[%_]/g, '\\$&');
}

/**
 * Query graph memory via Python (uses FTS5 + graph traversal)
 */
function queryGraphMemory(query: string, limit: number, timeout: number): { formatted: string; count: number } | null {
  if (!existsSync(GRAPH_DB)) {
    return null;
  }

  // Create temp directory for secure data passing
  let tempDir: string;
  let queryFile: string;
  try {
    tempDir = mkdtempSync(join(tmpdir(), "nima-recall-"));
    queryFile = join(tempDir, "query.json");
    
    // Write query data to temp file (prevents injection)
    writeFileSync(queryFile, JSON.stringify({
      query: query,
      limit: limit,
      graphDb: GRAPH_DB
    }), "utf-8");

    const script = `
import sqlite3, json, os, sys

# Read query data from file
try:
    with open(sys.argv[1], 'r') as f:
        params = json.load(f)
except Exception as e:
    print(json.dumps({"error": f"Failed to read query file: {e}"}), file=sys.stderr)
    sys.exit(1)

# Validate input structure
if not isinstance(params, dict) or 'query' not in params or 'limit' not in params:
    print(json.dumps({"error": "Invalid query parameters"}), file=sys.stderr)
    sys.exit(1)

query = params['query']
limit = params['limit']
GRAPH_DB = params['graphDb']

if not isinstance(query, str) or not isinstance(limit, int):
    print(json.dumps({"error": "Invalid parameter types"}), file=sys.stderr)
    sys.exit(1)

MAX_VISITED = 500  # Cap on graph traversal

try:
    db = sqlite3.connect(GRAPH_DB)
    db.row_factory = sqlite3.Row
except Exception as e:
    print(json.dumps({"error": f"Database connection failed: {e}"}), file=sys.stderr)
    sys.exit(1)

# Start read transaction for consistency
db.execute("BEGIN")

# FTS5 search
try:
    fts_results = db.execute("""
        SELECT n.id, n.turn_id, n.layer, n.text, n.summary, n.who, n.timestamp, n.affect_json,
               fts.rank as score
        FROM memory_fts fts
        JOIN memory_nodes n ON fts.rowid = n.id
        WHERE memory_fts MATCH ?
        ORDER BY fts.rank
        LIMIT ?
    """, (query, limit * 5)).fetchall()
except Exception as fts_error:
    # Fallback to LIKE search with proper escaping
    words = query.split()[:5]
    clauses = " OR ".join(["text LIKE ? ESCAPE '\\\\'"] * len(words))
    # Escape LIKE wildcards
    params_list = [f"%{w.replace('%', '\\\\%').replace('_', '\\\\_')}%" for w in words]
    params_list.append(limit * 5)
    try:
        fts_results = db.execute(f"""
            SELECT id, turn_id, layer, text, summary, who, timestamp, affect_json, 0 as score
            FROM memory_nodes
            WHERE {clauses}
            ORDER BY timestamp DESC
            LIMIT ?
        """, params_list).fetchall()
    except Exception as like_error:
        db.close()
        print(json.dumps({"error": f"Search failed: {like_error}"}), file=sys.stderr)
        sys.exit(1)

if not fts_results:
    db.close()
    print(json.dumps({"memories": [], "count": 0}))
    sys.exit(0)

# Group by turn_id
turns = {}
for r in fts_results:
    tid = r["turn_id"] or r["id"]
    if tid not in turns:
        turns[tid] = {"layers": {}, "score": r["score"], "timestamp": r["timestamp"]}
    turns[tid]["layers"][r["layer"]] = {
        "text": r["text"][:500] if r["text"] else "",
        "summary": r["summary"] or "",
        "who": r["who"] or "unknown"
    }
    if r["affect_json"]:
        try:
            affect_data = json.loads(r["affect_json"])
            if isinstance(affect_data, dict):
                turns[tid]["affect"] = affect_data
        except (json.JSONDecodeError, TypeError):
            pass

# Graph expansion — find related turns with bounded traversal
visited_turns = set(turns.keys())
for tid in list(turns.keys()):
    if len(visited_turns) >= MAX_VISITED:
        break
    
    # Get nodes in this turn
    nodes = db.execute("SELECT id FROM memory_nodes WHERE turn_id = ?", (tid,)).fetchall()
    for node in nodes:
        if len(visited_turns) >= MAX_VISITED:
            break
        
        # Traverse edges
        related = db.execute("""
            SELECT DISTINCT n2.turn_id FROM memory_edges e
            JOIN memory_nodes n2 ON (e.target_id = n2.id OR e.source_id = n2.id)
            WHERE (e.source_id = ? OR e.target_id = ?)
            AND n2.turn_id != ? AND n2.turn_id IS NOT NULL
        """, (node["id"], node["id"], tid)).fetchall()
        
        for rel in related[:2]:  # max 2 related per node
            if len(visited_turns) >= MAX_VISITED:
                break
            
            rtid = rel["turn_id"]
            if rtid not in visited_turns and len(turns) < limit * 2:
                visited_turns.add(rtid)
                rnodes = db.execute(
                    "SELECT layer, summary, who, timestamp FROM memory_nodes WHERE turn_id = ? LIMIT 3",
                    (rtid,)
                ).fetchall()
                if rnodes:
                    turns[rtid] = {
                        "layers": {r["layer"]: {"summary": r["summary"] or "", "who": r["who"] or ""} for r in rnodes},
                        "score": -0.5,  # lower priority for graph-expanded
                        "timestamp": rnodes[0]["timestamp"]
                    }

# Commit read transaction
db.commit()
db.close()

# Sort by score (lower = better for FTS5 rank), take top N
sorted_turns = sorted(turns.items(), key=lambda x: x[1]["score"])[:limit]

memories = []
for tid, turn in sorted_turns:
    m = {"timestamp": turn["timestamp"], "layers": turn["layers"]}
    if "affect" in turn:
        m["affect"] = turn["affect"]
    memories.append(m)

print(json.dumps({"memories": memories, "count": len(memories), "scanned": len(visited_turns)}))
`;

    const result = execFileSync("python3", ["-c", script, queryFile], {
      timeout,
      encoding: "utf-8",
      stdio: ["pipe", "pipe", "pipe"],
    }).trim();
    
    // Clean up temp file
    try {
      unlinkSync(queryFile);
      // Try to remove temp dir (may fail if not empty, that's ok)
      try { unlinkSync(tempDir); } catch {}
    } catch {}
    
    let parsed: any;
    try {
      parsed = JSON.parse(result);
    } catch (parseErr) {
      console.error("[nima-recall] JSON parse error:", parseErr instanceof Error ? parseErr.message : String(parseErr));
      return null;
    }
    
    // Content type validation
    if (!parsed || typeof parsed !== "object") {
      console.error("[nima-recall] Invalid response structure");
      return null;
    }
    
    if (parsed.error) {
      console.error("[nima-recall] Python error:", parsed.error);
      return null;
    }
    
    if (!Array.isArray(parsed.memories)) {
      console.error("[nima-recall] Invalid memories structure");
      return null;
    }
    
    if (parsed.memories.length === 0) {
      return null;
    }
    
    return {
      formatted: formatMemories(parsed),
      count: parsed.count || 0
    };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (!msg.includes("ETIMEDOUT")) {
      console.error("[nima-recall] Graph query error:", msg);
    }
    
    // Clean up on error
    try {
      if (queryFile) unlinkSync(queryFile);
      if (tempDir) unlinkSync(tempDir);
    } catch {}
    
    return null;
  }
}

/**
 * Format memories for context injection
 */
function formatMemories(result: { memories: any[]; count: number; scanned: number }): string {
  const lines = [`# 🔮 NIMA Experiential Memory\n`];
  
  for (const memory of result.memories) {
    // Content type validation
    if (!memory || typeof memory !== "object") continue;
    
    const ts = memory.timestamp ? new Date(memory.timestamp).toISOString().split("T")[0] : "unknown";
    const affect = (memory.affect && typeof memory.affect === "object") ? memory.affect : {};
    const affectEntries = Object.entries(affect).filter(([k, v]) => typeof v === "number");
    const dominant = affectEntries.sort((a: any, b: any) => b[1] - a[1])[0] as [string, number] | undefined;
    const affectTag = dominant ? `${dominant[0]}(${dominant[1].toFixed?.(2) || dominant[1]})` : "";
    
    lines.push(`**[${ts}]** ${affectTag}`);
    
    const layers = (memory.layers && typeof memory.layers === "object") ? memory.layers : {};
    if (layers.input && typeof layers.input === "object") {
      const who = layers.input.who && layers.input.who !== "self" ? ` (${layers.input.who})` : "";
      lines.push(`👂${who}: ${layers.input.summary || layers.input.text || ""}`);
    }
    if (layers.contemplation && typeof layers.contemplation === "object") {
      lines.push(`💭: ${layers.contemplation.summary || ""}`);
    }
    if (layers.output && typeof layers.output === "object") {
      lines.push(`💬: ${layers.output.summary || layers.output.text || ""}`);
    }
    lines.push("");
  }
  
  lines.push(`*${result.count} experiences recalled, ${result.scanned || 0} turns scanned*`);
  return lines.join("\n");
}

/**
 * Also query old NIMA VSA system as fallback
 */
function queryOldNima(workspaceDir: string, query: string, limit: number, timeout: number): string | null {
  // Path safety check
  if (!isPathSafe(workspaceDir, homedir())) {
    console.error("[nima-recall] Path traversal detected in workspaceDir:", workspaceDir);
    return null;
  }

  const scriptPath = join(workspaceDir, "lilu_core", "cli", "quick_recall.py");
  if (!existsSync(scriptPath)) return null;
  
  try {
    const result = execFileSync("python3", ["-I", scriptPath, query, "--top", String(limit), "--compact"], {
      cwd: workspaceDir,
      timeout,
      encoding: "utf-8",
      stdio: ["pipe", "pipe", "pipe"],
    }).trim();
    
    if (result.toLowerCase().includes("no relevant") || result.toLowerCase().includes("no matches")) return null;
    return result || null;
  } catch (err) {
    console.error("[nima-recall] VSA query error:", err instanceof Error ? err.message : String(err));
    return null;
  }
}

const handler: HookHandler = async (event) => {
  if (event.type !== "agent" || event.action !== "bootstrap") return;
  if (event.sessionKey?.includes(":subagent:")) return;
  if (event.sessionKey?.includes("heartbeat")) return;

  const workspaceDir = event.context.workspaceDir;
  if (!workspaceDir) return;

  const hookConfig = (event.context.cfg as any)?.hooks?.internal?.entries?.["nima-recall"] || {};
  if (hookConfig.enabled === false) return;
  const limit = hookConfig.limit ?? 3;
  const timeout = hookConfig.timeout ?? 15000;

  try {
    // Extract recent context
    let queryContext = "";
    if (event.context.sessionFile && existsSync(event.context.sessionFile)) {
      queryContext = extractRecentContext(event.context.sessionFile);
    }
    if (queryContext.length < 10) return;

    // Sanitize FTS5 query
    const sanitizedQuery = escapeFTS5Query(queryContext);

    // Try graph memory first
    const graphResult = queryGraphMemory(sanitizedQuery, limit, timeout);
    
    let memoryBlock = graphResult?.formatted || null;
    const graphCount = graphResult?.count || 0;
    
    // Only run old NIMA VSA if graph returned fewer results than requested
    if (graphCount < limit) {
      const oldResults = queryOldNima(workspaceDir, queryContext, 2, timeout);
      if (oldResults) {
        if (memoryBlock) {
          memoryBlock += `\n\n## NIMA VSA Memories\n${oldResults}`;
        } else {
          memoryBlock = `# 🔮 NIMA Memory\n\n${oldResults}`;
        }
      }
    }

    if (!memoryBlock) return;

    if (!event.context.bootstrapFiles) event.context.bootstrapFiles = [];
    event.context.bootstrapFiles.push({
      path: "NIMA_RECALL.md",
      content: memoryBlock,
      source: "nima-recall",
    });

    console.log(`[nima-recall] ✓ Injected graph + VSA memories (${graphCount} graph results)`);
  } catch (err) {
    console.error("[nima-recall] Handler error:", err instanceof Error ? err.message : String(err));
  }
};

export default handler;
