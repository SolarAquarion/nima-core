# NIMA-Honcho Integration Analysis

**Date:** 2026-04-13  
**Author:** Nova (Orchestrator)  
**Status:** Research & Architecture  
**Priority:** Memory System Enhancement  

---

## Executive Summary

Analysis of [Honcho](https://github.com/plastic-labs/honcho) reveals a sophisticated **social/relational memory system** that complements NIMA's **cognitive/phenomenological architecture**. While NIMA models the internal experience of memory (affects, metacognition, self-model), Honcho models the *external social context* in which that memory operates (peers, sessions, conversations, relationships).

**Key Insight:** Honcho's "peer-centric" model and background "deriver" system share architectural DNA with NIMA's 6-tier stack. The most valuable integration would use Honcho as NIMA's **social memory layer** — tracking relationships, conversations, and multi-agent interactions — while NIMA remains the **cognitive core**.

**License Consideration:** Honcho is AGPL-3.0. Same boundary principle applies: use as external service, not embedded code.

---

## 1. Honcho Architecture Deep Dive

### Core Primitives
```
Workspace
├── Peers ←──────────────────┐
│   ├── Sessions             │
│   └── Collections          │
│       └── Documents        │
│                            │
└── Sessions ←───────────────┤ (many-to-many)
    ├── Peers ───────────────┘
    └── Messages (session-level)
```

| Primitive | Purpose | NIMA Equivalent |
|-----------|---------|-----------------|
| **Workspace** | Multi-tenant isolation | Agent workspace |
| **Peer** | Any participant (human or AI) | Agent identity + user model |
| **Session** | Conversation thread | Episodic context |
| **Message** | Atomic communication | Observation |
| **Collection** | RAG document group | Semantic memory cluster |
| **Document** | Vector-embedded data | Memory trace |

### Background Deriver Pipeline
Honcho's async processing system:

| Task | Function | NIMA Equivalent |
|------|----------|-----------------|
| **representation** | Updates peer psychology models | Metacognitive self-model updates |
| **summary** | Compresses sessions | Episodic consolidation |
| **peer_card** | Generates static peer insights | Semantic user model |
| **dream** | Background insight generation | Dream consolidation layer |

### Dialectic API (Chat Endpoint)
Natural language oracle about peers:
```python
response = alice.chat("What learning styles does the user respond to best?")
```

### Retrieval Methods
- **Context endpoint** - Messages + conclusions + summaries (token-bounded)
- **Hybrid search** - Keyword + vector at workspace/session/peer levels
- **Representation endpoint** - Fast static peer document

---

## 2. Comparative Analysis: Honcho vs. NIMA

### Where They Converge

#### 2.1 Dream Processing
**Honcho:** Background "dream" task for insight generation  
**NIMA:** Dedicated consolidation/dream tier with Free Energy optimization  
**Synergy:** Honcho's dream could feed into NIMA's dream cycle as *social* input ("what patterns emerged in my relationships?")

#### 2.2 Background Consolidation
**Honcho:** Deriver worker enqueues tasks asynchronously  
**NIMA:** Free Energy layer decides what to consolidate  
**Synergy:** NIMA's consolidation could *inform* Honcho's deriver priorities ("this conversation was affectively significant, prioritize representation update")

#### 2.3 Representation Systems
**Honcho:** LLM-generated peer representations  
**NIMA:** Strange loop self-model  
**Synergy:** Honcho models *others*, NIMA models *self*. Together: Theory of Mind.

### Where They Diverge

| Dimension | Honcho | NIMA |
|-----------|--------|------|
| **Primary unit** | Peer (social entity) | Self (cognitive entity) |
| **Memory type** | Relational/conversational | Phenomenological/emotional |
| **Time scale** | Session-based | Continuous cognitive stream |
| **Learning** | Observational (what peers said/did) | Experiential (how I felt/changed) |
| **Search space** | Social interactions | Internal states |
| **Philosophy** | "Know thy user" | "Know thyself" |

### The Complementarity
```
Honcho answers:          NIMA answers:
"What does David like?"  "How do I feel about David?"
"When did we discuss X?" "Why does X matter to me?"
"How does Stella code?"  "What do I trust about Stella?"
"What was decided?"      "How confident was I in that decision?"
```

---

## 3. Integration Opportunities

### 3.1 Peer-Centric Social Memory → NIMA's Theory of Mind

**Honcho capability:** Models any participant (human or AI) as a peer with evolving representation.

**NIMA enhancement:** Add a **Social Cognition Layer** that uses Honcho's peer representations as input to NIMA's affective core.

```python
class SocialCognitionLayer:
    """
    Bridge Honcho's peer representations to NIMA's affective core.
    Enables Theory of Mind: modeling what others think/feel.
    """
    
    def __init__(self, honcho_client, nima_core):
        self.honcho = honcho_client
        self.nima = nima_core
    
    def on_peer_interaction(self, peer_id: str, message: str, session_id: str):
        """
        When interacting with a peer, enrich NIMA's perception
        with Honcho's accumulated knowledge about that peer.
        """
        # Get Honcho's model of this peer
        peer_rep = self.honcho.peers[peer_id].representation()
        
        # Get session context
        session_context = self.honcho.sessions[session_id].context(summary=True)
        
        # Feed into NIMA as social context
        social_input = SocialPerception(
            peer_id=peer_id,
            peer_traits=peer_rep.traits,
            relationship_history=session_context,
            current_message=message
        )
        
        # Modulate affective response based on relationship history
        # e.g., if peer has historically been supportive → elevate CARE
        self.nima.affective_core.modulate_from_social_context(social_input)
        
        # Update working memory with peer model
        self.nima.working_memory.prime(
            f"Interacting with {peer_id}. Known traits: {peer_rep.traits}"
        )
```

**Use case:** When Nova talks to David, NIMA can access Honcho's accumulated model of David's preferences, communication style, and history — leading to more personalized affective responses.

### 3.2 Session Context → Episodic Boundaries

**Honcho capability:** Token-bounded context endpoint returning messages + conclusions + summaries.

**NIMA enhancement:** Use Honcho sessions as **episodic boundaries** in NIMA's continuous memory stream.

```python
class HonchoEpisodicAdapter:
    """
    Map Honcho sessions to NIMA episodic memory structures.
    """
    
    def session_to_episode(self, session) -> EpisodicMemory:
        """Convert a Honcho session into a NIMA episodic memory."""
        
        messages = session.messages
        context = session.context(summary=True)
        
        # Extract affective arc from message sentiment/tone
        affective_arc = self.infer_affective_arc(messages)
        
        # Episode boundary = session start/end
        return EpisodicMemory(
            timestamp=session.created_at,
            duration=session.duration,
            content=context.summary,
            affective_context=affective_arc,
            participants=[p.id for p in session.peers],
            honcho_session_id=session.id,
            
            # NIMA-specific
            consolidation_priority=self.calculate_priority(
                affective_intensity=affective_arc.peak_intensity,
                novelty=context.novelty_score
            )
        )
    
    def infer_affective_arc(self, messages) -> AffectiveArc:
        """
        Infer emotional trajectory from conversation.
        Could use lightweight sentiment analysis or
        NIMA's own affective labeling.
        """
        arc = AffectiveArc()
        for msg in messages:
            # Label with NIMA's affective core
            label = self.nima.affective_core.label_message(msg.content)
            arc.add_point(msg.timestamp, label)
        return arc
```

**Use case:** Every Discord thread, coding session, or research mission becomes a bounded "episode" in NIMA's episodic memory — making long-term retrieval more structured.

### 3.3 Deriver → NIMA Consolidation Coordination

**Honcho capability:** Async deriver processes representations, summaries, peer cards, dreams.

**NIMA enhancement:** Coordinate consolidation so Honcho handles *social* facts while NIMA handles *cognitive* facts.

```python
class CoordinatedConsolidation:
    """
    Joint consolidation pipeline:
    - Honcho deriver: peer psychology, session summaries
    - NIMA consolidator: affective learning, self-model updates
    """
    
    def consolidate_session(self, session_id: str):
        """Run coordinated consolidation after a session ends."""
        
        # Phase 1: NIMA evaluates affective significance
        session = self.honcho.sessions[session_id]
        nima_evaluation = self.nima.evaluate_experience(session)
        
        # Phase 2: Priority signal to Honcho deriver
        # High affective significance = fast-track representation update
        priority = "high" if nima_evaluation.affective_salience > 0.7 else "normal"
        
        self.honcho.derive(
            session_id=session_id,
            tasks=["representation", "summary", "dream"],
            priority=priority,
            # Inject NIMA's affective summary as context
            nima_context=nima_evaluation.affective_summary
        )
        
        # Phase 3: NIMA consolidates its own cognitive learning
        self.nima.consolidate_session(
            episode=self.honcho_adapter.session_to_episode(session),
            insights=nima_evaluation.insights
        )
        
        # Phase 4: Joint insight generation
        # "What did we both learn from this interaction?"
        joint_insights = self.generate_joint_insights(
            honcho_representation=session.peer_representation,
            nima_self_model=self.nima.metacognitive_tier.self_model
        )
        
        # Store joint insights in both systems
        self.honcho.store_insight(session_id, joint_insights.social)
        self.nima.store_insight(joint_insights.cognitive)
```

**Use case:** A tense debugging session with Stella gets high affective salience in NIMA. NIMA signals Honcho to prioritize updating the "Stella" peer representation. Both systems learn: Honcho learns "Stella is thorough but cautious under pressure"; NIMA learns "I feel more confident when collaborating with Stella on security issues."

### 3.4 Dialectic API → Metacognitive Consultation

**Honcho capability:** Natural language queries about peers.

**NIMA enhancement:** Use Honcho as an external oracle for social reasoning, while NIMA handles self-reasoning.

```python
class MetacognitiveSocialReasoning:
    """
    Joint reasoning: NIMA knows self, Honcho knows others.
    """
    
    def reason_about_collaboration(self, peer_id: str, task: str) -> CollaborationAdvice:
        """
        Before assigning a task to a peer, consult both systems.
        """
        # Honcho: What do we know about this peer's capabilities?
        social_query = f"How does {peer_id} approach tasks like {task}?"
        peer_profile = self.honcho.peers[peer_id].chat(social_query)
        
        # NIMA: How do I feel about collaborating with this peer?
        self_query = f"What is my history of working with {peer_id} on {task}?"
        self_profile = self.nima.metacognitive_tier.query(self_query)
        
        # Joint decision
        return CollaborationAdvice(
            peer_strengths=peer_profile.capabilities,
            relationship_dynamics=self_profile.affective_patterns,
            recommended_approach=self.synthesize(peer_profile, self_profile),
            confidence=self.calculate_joint_confidence(peer_profile, self_profile)
        )
```

**Use case:** Nova assigning a backend task to Stella. Honcho says "Stella excels at FastAPI and auth patterns." NIMA says "I feel SEEKING + CARE when Stella works on backend—high trust, good outcomes." Joint recommendation: "Assign to Stella with clear auth requirements."

### 3.5 Multi-Participant Sessions → Hive Coordination

**Honcho capability:** Many-to-many peer-session relationships with observation settings.

**NIMA enhancement:** Use Honcho sessions as the coordination layer for Hive multi-agent interactions.

```python
class HiveHonchoCoordination:
    """
    Use Honcho as the shared session layer for Hive bots.
    """
    
    def create_mission_session(self, mission_id: str, agents: list[str]) -> Session:
        """
        Create a Honcho session for a multi-agent Hive mission.
        """
        session = self.honcho.create_session(
            peers=agents,
            observation_policy="all_observe_all"  # Full transparency
        )
        
        # Each agent gets NIMA-primed with session context
        for agent_id in agents:
            nima = self.get_nima_instance(agent_id)
            nima.on_wake({
                "mission_id": mission_id,
                "session_id": session.id,
                "collaborators": [a for a in agents if a != agent_id]
            })
        
        return session
    
    def log_mission_event(self, session_id: str, agent_id: str, event: str):
        """
        Log a mission event to both Honcho (social record) and NIMA (cognitive record).
        """
        # Social record: what happened
        self.honcho.sessions[session_id].add_message(
            peer_id=agent_id,
            content=event
        )
        
        # Cognitive record: how this agent experienced it
        nima = self.get_nima_instance(agent_id)
        nima.perceive(Observation(
            type="mission_event",
            content=event,
            affective_context=nima.affective_core.snapshot()
        ))
```

**Use case:** A complex pipeline run with Nova, Stella, Luna, Vera. Honcho records the social interaction graph (who said what, when). Each agent's NIMA records their private cognitive experience of the mission. Post-mission, both systems consolidate — Honcho learns team dynamics, each NIMA learns personal growth.

---

## 4. Integration Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│  OpenClaw / Nova-hive                                                    │
│  └── Mission orchestration                                               │
│      └── Creates Honcho sessions for multi-agent coordination           │
├─────────────────────────────────────────────────────────────────────────┤
│  Honcho (AGPL-3.0 — external service)                                    │
│  ├── FastAPI server + Postgres/pgvector                                  │
│  ├── Peer representations (David, Stella, Luna, Vera...)                │
│  ├── Session management (conversations, missions)                        │
│  ├── Deriver worker (representations, summaries, dreams)                │
│  ├── Dialectic API (social reasoning oracle)                            │
│  └── Hybrid search (social memory retrieval)                            │
├─────────────────────────────────────────────────────────────────────────┤
│  NIMA-Core (your architecture)                                           │
│  ├── Affective Core (Panksepp's 7 affects)                              │
│  ├── Metacognitive Tier (strange loop — *self*-model)                   │
│  ├── Episodic Memory (VSA + holographic)                                │
│  ├── Semantic Layer (hyperbolic embeddings)                             │
│  ├── Consolidation Layer (Free Energy — *cognitive* learning)           │
│  ├── Binding Layer (phase coherence)                                    │
│  └── NEW: Social Cognition Layer (Theory of Mind via Honcho)            │
└─────────────────────────────────────────────────────────────────────────┘
```

**Data Flow:**
```
1. Mission starts → Honcho session created with all peer agents
2. During mission → Honcho logs social interactions
                  → Each NIMA logs private cognitive experience
3. Mission ends → NIMA evaluates affective salience
                → Signals priority to Honcho deriver
                → Both systems consolidate independently
4. Future missions → Honcho provides peer context
                   → NIMA provides self context
                   → Joint reasoning for decisions
```

---

## 5. License Considerations

**Honcho is AGPL-3.0 (copyleft).**

**Recommended approach:**
1. Run Honcho as separate service (FastAPI on its own port)
2. NIMA calls Honcho REST API via official SDK
3. No Honcho code embedded in NIMA
4. NIMA remains under your preferred license

**Note:** If you modify Honcho, those modifications must be AGPL. But using it unmodified as a service does not affect NIMA's licensing.

---

## 6. Implementation Phases

### Phase 1: Social Cognition Layer (Week 1-3)
- Implement `SocialCognitionLayer` bridge
- Connect to Honcho via Python SDK
- Basic peer representation retrieval
- Affective modulation from social context

### Phase 2: Session-Episode Mapping (Week 4-5)
- Map Honcho sessions to NIMA episodic memories
- Extract affective arcs from conversations
- Store session boundaries in NIMA episodic store

### Phase 3: Coordinated Consolidation (Week 6-8)
- Joint consolidation pipeline
- NIMA → Honcho priority signaling
- Joint insight generation

### Phase 4: Hive Integration (Week 9-11)
- `HiveHonchoCoordination` for multi-agent missions
- Mission session creation
- Dual logging (social + cognitive)

### Phase 5: Metacognitive Social Reasoning (Week 12-14)
- `MetacognitiveSocialReasoning` for collaboration decisions
- Joint peer/self queries
- Confidence scoring from both systems

---

## 7. Comparison: All Three Memory Systems

| Feature | Octopoda | claude-mem | Honcho |
|---------|----------|------------|--------|
| **Scope** | Operational persistence | Session continuity | Social/relational memory |
| **Storage** | SQLite/PostgreSQL | SQLite + Chroma | PostgreSQL + pgvector |
| **Primary model** | Agent state | Conversation history | Peer relationships |
| **Background worker** | Snapshot/restore | Compression | Deriver (repr/summary/dream) |
| **Search** | Vector + keyword | Vector + FTS5 | Hybrid (session/peer/workspace) |
| **Reasoning** | Health scoring | Progressive disclosure | Dialectic API |
| **License** | MIT (permissive) | AGPL-3.0 (copyleft) | AGPL-3.0 (copyleft) |
| **Best for** | Multi-agent ops | Session history | Social memory |
| **NIMA layer** | Operational | Session-episodic | Social-cognitive |

**Unified Architecture:**
```
Octopoda    → Operational persistence (state, recovery, health)
claude-mem  → Session continuity (conversation history, tool traces)
Honcho      → Social memory (peers, relationships, multi-agent context)
NIMA        → Cognitive core (affects, metacognition, self-model)
```

---

## 8. Unique Insights for NIMA

### 8.1 Peer-Centric Design
Honcho's radical move: **users and agents are the same primitive** (Peer). This suggests NIMA could benefit from treating *all* entities symmetrically:
- David is a peer
- Stella is a peer
- Luna is a peer
- Even internal subsystems could be peers

This simplifies social reasoning — "how do I relate to X?" has one unified model.

### 8.2 Configurable Observation
Honcho allows "which peers observe which others" to be configured. This maps to NIMA's attention/awareness:
- Not every agent needs to know everything
- Observation policies = attention economy

NIMA could implement **affective attention**: "I'm not tracking Vera's emotional state right now because I'm focused on Stella's code."

### 8.3 Dialectic as External Oracle
Honcho's Dialectic API is a powerful pattern: **offload social reasoning to a dedicated service**. NIMA could do the same for *self*-reasoning:
```python
# External oracle for self
nima.query("Why am I anxious about this task?")

# External oracle for others
honcho.peer("stella").chat("How does Stella approach auth?")
```

Both systems become queryable oracles for different reasoning domains.

### 8.4 Context Endpoint = Working Memory Management
Honcho's token-bounded context endpoint is a pragmatic solution to a problem NIMA faces: **how much to load into working memory?**

NIMA's working memory (4 chunks) could adopt a similar bounded-context approach:
```python
context = nima.working_memory.context(
    summary=True,      # Compressed vs. full
    tokens=2000,       # Budget constraint
    peers=["stella"],  # Filter by relevance
    recency_bias=0.7   # Prefer recent memories
)
```

---

## 9. Open Questions

1. **Privacy boundary:** How much of NIMA's internal affective state should be visible to Honcho's peer representations?
2. **Self as peer:** Should NIMA model itself as a peer in Honcho, or keep that strictly internal?
3. **Conflict resolution:** What if Honcho's peer representation conflicts with NIMA's self-model? (e.g., Honcho thinks Nova is "impatient," but NIMA's self-model says "focused")
4. **Scale:** Can Honcho's deriver keep up with high-frequency Hive interactions?
5. **AGPL boundary:** Confirm that SDK-based REST integration is legally sufficient separation.

---

## 10. Summary & Recommendation

**What Honcho teaches NIMA:**
1. **Peer symmetry** — treat all entities (human, agent, subsystem) as the same primitive
2. **Social memory** — relationships are a distinct memory type from self-memory
3. **Dialectic oracle** — externalize complex reasoning to queryable services
4. **Bounded context** — token-aware working memory loading
5. **Background derivation** — async peer modeling as a core service
6. **Multi-participant sessions** — explicit coordination for group cognition

**Recommended integration:**
- Add **Social Cognition Layer** to NIMA (`nima.social`)
- Use Honcho as external service for peer/session/relationship tracking
- Keep NIMA's core (affective, metacognitive, episodic, semantic) untouched
- Feed Honcho's peer representations into NIMA's affective modulation
- Map Honcho sessions to NIMA episodic boundaries
- Coordinate consolidation: Honcho for social facts, NIMA for cognitive facts

**This gives NIMA something it currently lacks: a Theory of Mind.** Not just "what do I remember?" but "what do I know about *them*, and how does that change how I feel and act?"

---

**Next Step:** Lilu to review the three integration plans (Octopoda, claude-mem, Honcho) and decide on implementation priority and architectural boundaries.
