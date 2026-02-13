/**
 * NIMA Capture Hook
 * 
 * Automatically captures conversations into Lilu memory on every message.
 * Works with any channel (Telegram, Discord, SMS, etc.) that emits message_received.
 * 
 * On message_received:
 * - Extracts who (sender) and what (content)
 * - Scores importance based on content analysis
 * - Stores in Lilu memory via capture.py CLI
 * 
 * Configuration (in openclaw.json):
 *   hooks.internal.entries["nima-capture"]: {
 *     enabled: true,
 *     min_length: 10,
 *     importance_base: 0.3,
 *     importance_boost_keywords: ["important", "remember", "don't forget"],
 *     skip_patterns: ["HEARTBEAT", "System:", "Pre-compaction"],
 *     capture_assistant: false
 *   }
 * 
 * Created: Feb 13, 2026
 * Author: Lilu + David
 */

import { execFileSync } from "child_process";
import { existsSync } from "fs";
import { join } from "path";

interface MessageEvent {
  content: string;
  sender?: {
    id?: string;
    name?: string;
    username?: string;
  };
  channel?: string;
  timestamp?: Date;
  metadata?: Record<string, unknown>;
}

interface HookEvent {
  type: string;
  action: string;
  sessionKey?: string;
  timestamp: Date;
  data?: MessageEvent;
  context?: {
    workspaceDir?: string;
    cfg?: Record<string, unknown>;
    [key: string]: unknown;
  };
}

type HookHandler = (event: HookEvent) => Promise<void> | void;

// Default configuration
const DEFAULT_CONFIG = {
  enabled: true,
  min_length: 10,
  importance_base: 0.3,
  importance_boost_keywords: [
    "important", "remember", "don't forget", "note", "reminder",
    "critical", "urgent", "must", "need to", "key", "essential"
  ],
  skip_patterns: [
    "HEARTBEAT_OK",
    "HEARTBEAT.md",
    "Pre-compaction memory flush",
    "Read HEARTBEAT",
    "System:",
    "[Dynamic affect system",
    "🎭 AFFECT STATE",
    "GatewayRestart:",
  ],
  capture_assistant: false,
  max_content_length: 500,
};

/**
 * Calculate importance score for a message
 */
function calculateImportance(content: string, config: typeof DEFAULT_CONFIG): number {
  let score = config.importance_base;
  const lowerContent = content.toLowerCase();
  
  // Boost for keywords
  for (const keyword of config.importance_boost_keywords) {
    if (lowerContent.includes(keyword)) {
      score += 0.15;
    }
  }
  
  // Boost for questions (seeking information)
  if (content.includes("?")) {
    score += 0.1;
  }
  
  // Boost for emotional content
  const emotionalIndicators = ["!", "...", "😊", "😢", "😂", "❤️", "🙏", "💪"];
  for (const indicator of emotionalIndicators) {
    if (content.includes(indicator)) {
      score += 0.05;
    }
  }
  
  // Longer messages often contain more important info
  if (content.length > 200) {
    score += 0.1;
  }
  
  // Cap at 1.0
  return Math.min(1.0, score);
}

/**
 * Extract sender name from event
 */
function extractSender(event: HookEvent): string {
  const data = event.data;
  
  // Try various sender fields
  if (data?.sender?.name) {
    return data.sender.name;
  }
  if (data?.sender?.username) {
    return `@${data.sender.username}`;
  }
  if (data?.sender?.id) {
    return `user:${data.sender.id}`;
  }
  
  // Check metadata
  if (data?.metadata) {
    const meta = data.metadata as Record<string, unknown>;
    if (meta.from_name) return String(meta.from_name);
    if (meta.username) return `@${meta.username}`;
    if (meta.sender_name) return String(meta.sender_name);
  }
  
  // Fallback
  return "unknown";
}

/**
 * Check if message should be skipped
 */
function shouldSkip(content: string, config: typeof DEFAULT_CONFIG): boolean {
  // Skip short messages
  if (content.length < config.min_length) return true;
  
  // Skip patterns
  for (const pattern of config.skip_patterns) {
    if (content.includes(pattern)) return true;
  }
  
  // Skip code-heavy messages (likely tool outputs)
  const codeIndicators = ["```", "import ", "function ", "const ", "export "];
  const codeMatches = codeIndicators.filter(ind => content.includes(ind)).length;
  if (codeMatches >= 2 && content.length > 500) return true;
  
  return false;
}

/**
 * Truncate content to max length
 */
function truncateContent(content: string, maxLength: number): string {
  if (content.length <= maxLength) return content;
  return content.substring(0, maxLength - 3) + "...";
}

/**
 * Store memory via Lilu capture CLI
 */
function captureMemory(
  workspaceDir: string,
  who: string,
  what: string,
  importance: number,
  timeout: number = 5000
): boolean {
  try {
    const captureScript = join(workspaceDir, "lilu_core", "cli", "capture.py");
    
    if (!existsSync(captureScript)) {
      console.log("[nima-capture] capture.py not found at", captureScript);
      return false;
    }
    
    // Escape args for shell
    const escapedWho = who.replace(/"/g, '\\"').replace(/\n/g, ' ');
    const escapedWhat = what.replace(/"/g, '\\"').replace(/\n/g, ' ');
    
    // Run capture.py
    const result = execFileSync(
      "python3",
      [
        captureScript,
        escapedWho,
        escapedWhat,
        "--importance", importance.toFixed(2),
        "--type", "conversation",
      ],
      {
        cwd: workspaceDir,
        timeout,
        encoding: "utf-8",
        stdio: ["pipe", "pipe", "pipe"],
      }
    ).trim();
    
    return result.includes("captured") || result.includes("✅");
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (!msg.includes("ETIMEDOUT") && !msg.includes("SIGTERM")) {
      console.error("[nima-capture] Error:", msg.substring(0, 100));
    }
    return false;
  }
}

/**
 * Main hook handler
 */
const handler: HookHandler = async (event: HookEvent) => {
  // Only handle message_received
  if (event.type !== "message" || event.action !== "received") {
    return;
  }

  // Skip subagent sessions
  if (event.sessionKey?.includes(":subagent:")) return;
  
  const workspaceDir = event.context?.workspaceDir;
  if (!workspaceDir) return;

  // Get configuration
  const hookConfig = (event.context?.cfg as any)?.hooks?.internal?.entries?.["nima-capture"] || {};
  const config = { ...DEFAULT_CONFIG, ...hookConfig };
  
  if (config.enabled === false) return;

  // Extract message data
  const data = event.data;
  if (!data?.content) return;
  
  const content = data.content.trim();
  
  // Skip unwanted messages
  if (shouldSkip(content, config)) return;
  
  // Extract sender and format
  const who = extractSender(event);
  const what = truncateContent(content, config.max_content_length);
  const importance = calculateImportance(content, config);
  
  // Capture
  const success = captureMemory(workspaceDir, who, what, importance);
  
  if (success) {
    console.log(`[nima-capture] ✓ ${who}: "${what.substring(0, 50)}${what.length > 50 ? '...' : ''}" (importance=${importance.toFixed(2)})`);
  }
};

export default handler;