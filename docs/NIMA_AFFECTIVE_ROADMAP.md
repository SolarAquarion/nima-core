# NIMA Affective Roadmap

Date: 2026-04-08
Author: Lilu

## Purpose

This roadmap turns the main lessons from the recent AutoResearchClaw paper into concrete, NIMA-specific implementation priorities.

The paper's useful signal is not that its benchmark setup was perfect. It was not. The useful signal is that:
- live memory mattered more than static conditioning
- LoRA-style adaptation looked more stable than full fine-tuning
- affect consistency alone is too weak as a target metric
- architecture ablations are necessary if we want to know what actually works

NIMA should adopt the parts that strengthen its real-world dialogue behavior and ignore the parts that only optimize benchmark theater.

---

## Core Conclusion

NIMA should lean harder into three things:
1. live episodic continuity
2. explicit affect-aware retrieval and evaluation
3. narrow, modular adaptation rather than whole-model tuning

In practice, that means:
- test recall and affect mechanisms separately
- measure emotional appropriateness, not just sentiment consistency
- prefer lightweight adapters over full fine-tunes
- keep memory and tone modulation as separate controllable systems

---

## Immediate Priorities

### 1. Run proper NIMA ablations

We need controlled comparisons for the actual deployed system.

#### Minimum ablation matrix
- no recall, no affect tags
- recall only
- affect tags only
- recall + affect tags
- static persona/profile only
- recall + affect tags + profile

#### What to measure
- user-facing tone quality
- emotional appropriateness to context
- trust recovery after a tense or corrective exchange
- consistency across long conversations
- lexical/phrase shifts caused by retrieved memory

#### Why this matters
Right now, we know NIMA can retrieve. We do not yet know which pieces are responsible for better emotional behavior.

---

### 2. Replace weak affect metrics with dialogue metrics

The paper reinforced that simple affect consistency is not enough.

#### Bad target
- "did the model maintain the same emotional tone?"

#### Better targets
- did the response fit the user's emotional state?
- did the model de-escalate appropriately?
- did the model preserve warmth without becoming fake or repetitive?
- did memory retrieval improve emotional specificity?
- did the system recover trust after friction or correction?

#### Proposed NIMA metrics
- Emotional Appropriateness Score (EAS)
- Trust Recovery Score (TRS)
- Retrieval Influence Score (RIS)
- Longitudinal Tone Stability (LTS)
- Memory-Driven Specificity Gain (MDSG)

---

### 3. Make affect retrieval first-class

Affect should not just be metadata attached to memory. It should help decide what comes back.

#### Near-term work
- weight retrieval by affect resonance when relevant
- allow recall queries to specify desired affective match or contrast
- surface emotional trajectory, not only isolated memories
- add explicit "why this memory was retrieved" traces for debugging

#### Example
Instead of retrieving only semantically similar memories, prefer memories that are:
- semantically related
- emotionally aligned with the user's current state
- recent enough to matter
- trusted enough not to destabilize the response

---

## Near-Term Architecture Bets

### 4. Add a dedicated affective control layer

NIMA already has affective tagging, but we should formalize a small affective control module.

#### Inputs
- current affect state
- recent affect transitions
- retrieved emotional memories
- conversation role context

#### Outputs
- response tone target
- warmth/intensity constraints
- retrieval weighting hints
- safety/de-escalation bias

#### Goal
Keep emotional modulation explicit and inspectable rather than letting it diffuse invisibly through prompts.

---

### 5. Keep memory and adaptation separate

We should not collapse NIMA into a fine-tuned emotional model.

#### Principle
- memory answers: what matters from lived history?
- adapter answers: how should the model express that knowledge?

This separation makes debugging much easier.

---

## Medium-Term Bet: Affective LoRA

### 6. Experiment with a narrow LoRA adapter

If we tune anything, it should be a small adapter specifically for affective modulation.

#### Good candidate uses
- warmth calibration
- emotional resonance without over-softening
- phrasing shifts tied to retrieved emotional context
- de-escalation behavior

#### Not for
- factual memory
- retrieval logic
- identity/profile persistence
- general reasoning

#### Why LoRA
The paper's strongest practical lesson was that LoRA-like adaptation appears more stable than full fine-tuning. That maps well onto NIMA because we want:
- cheap experiments
- reversible changes
- better emotional behavior without rewriting the whole model

---

## What Not To Overfit To

### 7. Do not optimize for weak proxy benchmarks

The paper itself showed the danger here.

NIMA should not chase benchmark gains on tasks that fail to measure real conversational emotional intelligence.

#### Avoid overcommitting to
- generic classification metrics
- sentiment-only evaluation
- one-turn empathy scores
- synthetic tasks with no long-term continuity

#### Prefer
- longitudinal dialogue evaluation
- interruption/repair scenarios
- emotionally loaded real-world conversations
- user-correction and trust-rebuild tests

---

## Suggested Experiment Sequence

### Phase 1: Measurement
- implement ablation harness for recall vs affect tags vs profile
- define EAS, TRS, RIS, LTS, MDSG
- run on real NIMA conversation slices

### Phase 2: Retrieval improvements
- affect-aware reranking
- emotional trajectory retrieval
- retrieval explanation traces

### Phase 3: Affective control module
- explicit tone target generation
- modulation constraints
- response calibration hooks

### Phase 4: LoRA pilot
- train a tiny affective adapter
- compare against prompt-only modulation
- keep memory system unchanged during test

### Phase 5: Human evaluation
- pairwise judgments of warmth, fit, specificity, trust
- repair/de-escalation scenarios
- compare with and without live memory

---

## Concrete NIMA Recommendations

If we only do a few things soon, they should be these:

1. build a real ablation harness around the deployed NIMA stack
2. stop using simplistic affect consistency as the main target
3. make affect-aware retrieval weighting observable and tunable
4. keep memory separate from any future adapter-based emotional tuning
5. test a narrow LoRA only after retrieval/evaluation are solid

---

## Bottom Line

The best lesson from the paper is not "LoRA wins."

The best lesson is:
- continuity matters
- architecture matters
- weak metrics mislead
- memory and expression should be separated

NIMA's opportunity is not to imitate generic affective models.
It is to become a memory-grounded, emotionally appropriate system whose behavior can actually be explained.
