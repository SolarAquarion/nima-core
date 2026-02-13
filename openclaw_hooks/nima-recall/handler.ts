/**
 * NIMA Recall Hook
 * 
 * Queries memory on session bootstrap and injects relevant memories.
 * Works with lilu_core memory system.
 * 
 * Requirements:
 * - lilu_core with cli/recall.py or cli/quick_recall.py in workspace
 * 
 * Configuration (in openclaw.json):
 *   hooks.internal.entries["nima-recall"]: {
 *     enabled: true,
 *     limit: 3,
 *     timeout: 15000
 *   }
 */

import { execFileSync } from "child_process";
import { existsSync, readFileSync } from "fs";
import { join } from "path";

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

/**
 * Extract recent conversation text from session transcript
 */
function extractRecentContext(sessionFile: string, maxLines: number = 100): string {
  try {
    const content = readFileSync(sessionFile, "utf-8");
    const lines = content.split("\n").slice(-maxLines);
    
    const messages: string[] = [];
    let currentRole = "";
    let currentText = "";

    for (const line of lines) {
      if (line.startsWith("## User") || line.startsWith("## Assistant")) {
        if (currentText && currentRole) {
          messages.push(`${currentRole}: ${currentText.trim()}`);
        }
        currentRole = line.startsWith("## User") ? "User" : "Assistant";
        currentText = "";
      } else if (currentRole && line.trim() && !line.startsWith("---")) {
        currentText += line + " ";
      }
    }

    if (currentText && currentRole) {
      messages.push(`${currentRole}: ${currentText.trim()}`);
    }

    return messages.slice(-5).join("\n\n") || "";
  } catch (err) {
    return "";
  }
}

/**
 * Find recall script
 */
function findRecallScript(workspaceDir: string): string | null {
  const paths = [
    join(workspaceDir, "lilu_core", "cli", "quick_recall.py"),
    join(workspaceDir, "lilu_core", "cli", "recall.py"),
  ];
  
  for (const p of paths) {
    if (existsSync(p)) return p;
  }
  return null;
}

/**
 * Query memory for relevant context
 */
function queryMemory(workspaceDir: string, query: string, limit: number, timeout: number): string | null {
  try {
    const scriptPath = findRecallScript(workspaceDir);
    
    if (!scriptPath) {
      console.log("[nima-recall] recall script not found");
      return null;
    }
    
    // execFileSync with array args is safe - no shell interpolation
    // Using -I flag for Python isolated mode to prevent path hijacking
    const result = execFileSync("python3", ["-I", scriptPath, query, "--top", String(limit), "--compact"], {
      cwd: workspaceDir,
      timeout,
      encoding: "utf-8",
      stdio: ["pipe", "pipe", "pipe"],
    }).trim();

    // Check for no results
    if (result.toLowerCase().includes("no relevant memories") || 
        result.toLowerCase().includes("no matches")) {
      return null;
    }

    return result || null;
  } catch (err) {
    const isTimeout = err && typeof err === "object" && 
      ("killed" in err || (err as NodeJS.ErrnoException).code === "ETIMEDOUT");
    if (!isTimeout) {
      const msg = err instanceof Error ? err.message : String(err);
      console.error("[nima-recall] Query error:", msg.substring(0, 100));
    }
    return null;
  }
}

/**
 * Format results as markdown
 */
function formatResults(raw: string, querySnippet: string): { md: string; count: number } {
  const lines = raw.split("\n").filter((l) => l.trim());
  if (lines.length === 0) return { md: "", count: 0 };

  let md = `# 🔮 NIMA Recall\n\n`;
  md += `**Context:** ${querySnippet.substring(0, 100)}${querySnippet.length > 100 ? "..." : ""}\n\n`;
  
  let count = 0;
  for (const line of lines) {
    // Skip header lines
    if (line.startsWith("🧠") || line.startsWith("=") || line.startsWith("-")) continue;
    
    count++;
    md += `**[${count}]** ${line}\n\n`;
  }

  md += `---\n*${count} memories retrieved from conversation history*\n`;
  return { md, count };
}

const handler: HookHandler = async (event) => {
  // Only handle bootstrap
  if (event.type !== "agent" || event.action !== "bootstrap") return;

  // Skip non-conversational sessions
  if (event.sessionKey?.includes(":subagent:")) return;
  if (event.sessionKey?.includes("heartbeat")) return;

  const workspaceDir = event.context.workspaceDir;
  if (!workspaceDir) return;

  // Config
  const hookConfig = (event.context.cfg as any)?.hooks?.internal?.entries?.["nima-recall"] || {};
  if (hookConfig.enabled === false) return;
  const limit = hookConfig.limit ?? 3;
  const timeout = hookConfig.timeout ?? 15000;

  try {
    // Extract conversation context
    let queryContext = "";
    if (event.context.sessionFile && existsSync(event.context.sessionFile)) {
      queryContext = extractRecentContext(event.context.sessionFile);
    }

    // Need meaningful context to query
    if (queryContext.length < 10) {
      return;
    }

    // Query memory
    const results = queryMemory(workspaceDir, queryContext, limit, timeout);
    if (!results) return;

    // Format and inject
    const { md, count } = formatResults(results, queryContext);
    if (!md || count === 0) return;

    if (!event.context.bootstrapFiles) event.context.bootstrapFiles = [];
    event.context.bootstrapFiles.push({
      path: "NIMA_RECALL.md",
      content: md,
      source: "nima-recall",
    });

    console.log(`[nima-recall] ✓ Injected ${count} memories`);
  } catch (err) {
    // Silent fail - don't block agent startup, but log for debugging
    if (process.env.DEBUG) {
      console.debug("[nima-recall] Bootstrap error:", err instanceof Error ? err.message : err);
    }
  }
};

export default handler;