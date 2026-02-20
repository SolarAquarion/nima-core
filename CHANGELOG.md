# Changelog

All notable changes to NIMA Core will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.1.0] - 2026-02-17

### Added
- **VADER Affect Analyzer** — Contextual sentiment analysis replacing lexicon-based emotion detection
  - Contextual analysis: caps boost (1.5x), punctuation emphasis (`!!!`), negation handling, degree modifiers
  - 30+ idiom recognition for phrases like "not bad", "kind of", "sort of"
  - Panksepp 7-affect mapping: VADER sentiment → SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY
  - Guardian archetype transformation: user anger → agent concern/care response modulation
- **4-Phase Noise Remediation** for memory capture:
  1. Empty validation — filters null/empty messages
  2. Heartbeat filters — excludes system noise (`HEARTBEAT_OK`, polling messages)
  3. Deduplication — removes duplicate content within sessions
  4. Metrics collection — tracks capture quality and filter effectiveness

### Changed
- **Increased recall token budget** from 500 to 3000 tokens for better context injection
- **Improved connection pooling** for LadybugDB backend with persistent connections and better resource cleanup

### Fixed
- **LadybugDB circular import** issue resolved in backend module

## [2.0.3] - 2026-02-15

### Security
- Fixed path traversal vulnerability in affect_history.py (CRITICAL)
- Fixed temp file resource leaks in 3 files (HIGH)

### Fixed
- Corrected non-existent `json.JSONEncodeError` → `TypeError`/`ValueError`
- Improved exception handling — replaced 5 generic catches with specific types

### Improved
- Better error visibility and debugging throughout

## [2.0.1] - 2026-02-14

### Fixed
- Thread-safe singleton with double-checked locking

### Security
- Clarified metadata requirements (Node.js, env vars)
- Added security disclosure for API key usage

## [2.0.0] - 2026-02-13

### Added
- **LadybugDB backend** with HNSW vector search (18ms query time)
- **Native graph traversal** with Cypher queries
- **nima-query CLI** for unified database queries
- SQL/FTS5 injection prevention
- Path traversal protection
- Temp file cleanup
- API timeouts (Voyage 30s, LadybugDB 10s)
- 348 unit tests with full coverage

### Performance
- 3.4x faster text search (9ms vs 31ms)
- 44% smaller database (50MB vs 91MB)
- 6x smaller context tokens (~30 vs ~180)

### Fixed
- Thread-safe singleton initialization

## [1.2.1] - 2026-02-10

### Added
- 8 consciousness systems (Φ, Global Workspace, self-awareness)
- Sparse Block VSA memory
- ConsciousnessCore unified interface

## [1.2.0] - 2026-02-08

### Added
- 4 Layer-2 composite affect engines
- Async affective processing
- Voyage AI embedding support

## [1.1.9] - 2026-02-05

### Fixed
- nima-recall hook spawning new Python process every bootstrap
- Performance: ~50-250x faster hook recall

---

## Release Notes Format

Each release includes:
- **Added** — New features
- **Changed** — Changes to existing functionality
- **Deprecated** — Soon-to-be removed features
- **Removed** — Removed features
- **Fixed** — Bug fixes
- **Security** — Security improvements
