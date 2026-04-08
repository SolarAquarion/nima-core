# Session Role System for OpenClaw Gateway

**Status:** Design sketch (not yet implemented)
**Date:** 2026-04-08
**Context:** Infinite dispatch cascade caused by heartbeat session re-dispatching on subagent completion announcements

---

## Problem

The gateway treats all sessions identically. When a subagent completes, `subagent-announce.ts` delivers the completion message back to the `requesterSessionKey` (e.g., `agent:main:main`). If that session is a heartbeat/health-check session, the LLM interprets the completion as actionable work and re-dispatches — creating an infinite loop.

### The feedback loop

```
heartbeat session receives completion announce
  -> LLM sees "agent X completed" in conversation context
    -> LLM spawns new subagents / re-triggers pipeline
      -> those agents complete
        -> gateway delivers completion to heartbeat
          -> LOOP
```

### Root cause

There is no mechanism to restrict what a session can *do* based on its purpose. The heartbeat session has orchestrator-level capabilities (including `sessions_spawn`) and no prompt constraint limiting its behavior.

### Immediate hotfix applied

Removed `sessions_spawn` from `gateway.tools.allow` in `openclaw.json`. This is a global restriction — the proper fix is per-session role gating.

---

## Design

Three changes across two repos (OpenClaw gateway + OMC plugin).

### 1. Session roles in `openclaw.json`

```json
"gateway": {
  "sessionRoles": {
    "healthcheck": {
      "tools": { "allow": ["sessions_send"], "deny": ["sessions_spawn"] },
      "announcePolicy": "suppress",
      "systemPromptAppend": "You are a health-check probe. ONLY verify service liveness and report status. Never spawn agents or act on completion events."
    },
    "orchestrator": {
      "tools": { "allow": ["sessions_spawn", "sessions_send"] },
      "announcePolicy": "deliver"
    }
  },
  "sessionRoleBindings": [
    { "pattern": "agent:*:heartbeat:*", "role": "healthcheck" },
    { "pattern": "agent:*:main",        "role": "healthcheck" },
    { "pattern": "agent:*:telegram:*",  "role": "orchestrator" },
    { "pattern": "agent:*:discord:*",   "role": "orchestrator" }
  ]
}
```

**Key fields:**

| Field | Values | Purpose |
|-------|--------|---------|
| `tools.allow / tools.deny` | tool name strings | Gateway-enforced tool ACL per role (hard block, not LLM-advisory) |
| `announcePolicy` | `"deliver"`, `"suppress"`, `"queue"` | Controls whether completion announcements are delivered to the session |
| `systemPromptAppend` | string | Injected into the session's system prompt at spawn time |

**Resolution order:** First matching pattern in `sessionRoleBindings` wins. No match = default (current behavior: all tools allowed, announce=deliver).

### 2. Gateway enforcement (OpenClaw `src/agents/`)

#### 2a. Session role resolver

New utility module `src/agents/session-role.ts` (~40 lines):

```typescript
import { loadConfig } from "../config/config.js";

export interface SessionRole {
  name: string;
  tools?: { allow?: string[]; deny?: string[] };
  announcePolicy?: "deliver" | "suppress" | "queue";
  systemPromptAppend?: string;
}

export function resolveSessionRole(sessionKey: string): SessionRole | null {
  const cfg = loadConfig();
  const bindings = cfg.gateway?.sessionRoleBindings ?? [];
  const roles = cfg.gateway?.sessionRoles ?? {};

  for (const binding of bindings) {
    if (matchSessionKeyPattern(binding.pattern, sessionKey)) {
      const role = roles[binding.role];
      return role ? { name: binding.role, ...role } : null;
    }
  }
  return null;
}

function matchSessionKeyPattern(pattern: string, key: string): boolean {
  const regex = new RegExp(
    "^" + pattern.replace(/\*/g, "[^:]*") + "$"
  );
  return regex.test(key);
}
```

#### 2b. Tool gating in `sessions-spawn-tool.ts`

Before executing, check the caller's role:

```typescript
// sessions-spawn-tool.ts execute()
const callerRole = resolveSessionRole(ctx.agentSessionKey);
if (callerRole?.tools?.deny?.includes("sessions_spawn")) {
  return jsonResult({
    status: "denied",
    reason: `Session role "${callerRole.name}" does not allow sessions_spawn`,
  });
}
```

#### 2c. Announce filtering in `subagent-announce.ts`

Before delivering a completion to the requester, check announce policy:

```typescript
const requesterRole = resolveSessionRole(run.requesterSessionKey);
if (requesterRole?.announcePolicy === "suppress") {
  log.info(
    `Suppressing completion announce to ${run.requesterSessionKey} ` +
    `(role: ${requesterRole.name})`
  );
  // Still mark the run as ended, just don't deliver the message
  return { delivered: false, path: "none", reason: "role-suppressed" };
}
```

#### 2d. System prompt injection in `system-prompt.ts`

When building a session's system prompt, append the role constraint:

```typescript
const role = resolveSessionRole(sessionKey);
if (role?.systemPromptAppend) {
  systemPromptParts.push(role.systemPromptAppend);
}
```

This is defense-in-depth. Even if a completion leaks through, the LLM has explicit instructions not to act on it.

### 3. OMC bridge hook guard

In `src/hooks/bridge.ts`, the post-tool-use path unconditionally injects the agent dashboard after delegation tool completion. Add a role guard:

```typescript
// bridge.ts — post-tool-use, around line 1960
if (isDelegationToolName(input.toolName)) {
  const sessionRole = resolveSessionRoleFromEnv();
  if (sessionRole !== "healthcheck") {
    const dashboard = getAgentDashboard(directory);
    if (dashboard) {
      messages.push(dashboard);
    }
  }
}
```

Same guard applies at line 1756 for pre-tool-use Task calls.

### 4. Session key convention

Rename `agent:main:main` to `agent:main:heartbeat:gateway` so pattern matching is clean and self-documenting. One-line change at the heartbeat spawn site.

---

## File changes summary

| File | Repo | Change |
|------|------|--------|
| `openclaw.json` | config | Add `sessionRoles` + `sessionRoleBindings` |
| `src/config/config.ts` | openclaw | Parse new config fields |
| `src/agents/session-role.ts` | openclaw | New ~40-line utility: `resolveSessionRole()` |
| `src/agents/tools/sessions-spawn-tool.ts` | openclaw | Tool gate check before execute |
| `src/agents/subagent-announce.ts` | openclaw | Announce policy check before delivery |
| `src/agents/system-prompt.ts` | openclaw | Append role constraint to system prompt |
| `src/hooks/bridge.ts` | omc plugin | Guard dashboard injection by session role |
| Heartbeat spawn site | openclaw | Rename session key to include `:heartbeat:` |

---

## Migration

- **Zero breaking changes** — no role bindings = current behavior (default role allows everything)
- Existing sessions keep working until config is updated
- Can be rolled out incrementally: config first, then gateway enforcement, then OMC guard

## Defense layers

| Layer | What it prevents | Failure mode if missing |
|-------|-----------------|----------------------|
| `tools.deny` | Heartbeat from calling `sessions_spawn` | LLM can still spawn agents |
| `announcePolicy: suppress` | Completion messages reaching heartbeat context | LLM sees completions and may act on them |
| `systemPromptAppend` | LLM deciding to dispatch even if data leaks | No behavioral constraint on the LLM |
| OMC bridge guard | Dashboard injection into heartbeat session | Agent status info adds noise to healthcheck context |

All four layers should be applied. Each catches a different failure mode.
