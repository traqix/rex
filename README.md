# REX

### A deterministic software-engineering harness for AI agents.

**Let the model decide. Let the harness do the work.**

REX is an evolving software-engineering runtime designed to make AI coding agents more capable, efficient, and predictable by moving as much work as possible out of the model's context window and into deterministic systems.

Instead of asking an LLM to repeatedly discover project structure, locate code, inspect dependencies, fetch and clean web pages, manage tool output, and keep track of its own budget, REX performs that work through a dedicated engineering harness. The model can then focus on reasoning, choosing actions, and solving the parts of a task that genuinely require intelligence.

REX is not intended to be just another chat interface with access to a terminal. It is being built as an engineering runtime in which deterministic code intelligence, context management, execution policies, and model reasoning work together.

---

## The central idea

> The harness should do the expensive work of discovering and organizing information. The model should spend its effort deciding what to do with it.

A typical REX turn follows this direction:

```text
User request
    |
    v
Deterministic anticipation
    |-- inspect the project index
    |-- locate relevant symbols and references
    |-- prepare file or web context
    |-- estimate impact and context cost
    |-- identify likely actions and verification steps
    |
    v
Model reasoning
    |-- interpret the prepared context
    |-- choose the next action
    |-- request tools when necessary
    |
    v
Policy-controlled tool execution
    |-- read / search / batch
    |-- write / edit
    |-- shell / web fetch
    |
    v
Budget, coverage, compaction, and metrics
    |
    +------> next model turn, or a controlled stop
```

The goal is not to eliminate model reasoning. It is to stop spending model calls and tokens on work that software can perform more reliably and cheaply.

## Design principles

- **Deterministic work before model calls.** Indexing, locating, filtering, deduplication, coverage checks, and budget accounting should not require an LLM when they can be performed locally.
- **Context is an engineered resource.** The model should receive relevant, traceable context rather than an uncontrolled dump of files and tool output.
- **Actions must be bounded and observable.** Tool execution, turn limits, compaction, failures, and token usage should have explicit behavior and measurable outcomes.
- **Prefer evidence over assumptions.** Structural analysis should expose uncertainty instead of presenting approximate relationships as proven facts.
- **Keep the core testable.** External services, shells, and model providers should sit behind replaceable interfaces wherever practical.
- **Optimize with measurements.** Every performance improvement should be evaluated using real metrics, not intuition alone.

## What exists today

The Rust implementation under [`REX/`](REX/) is the current product direction. Its implemented foundation includes:

- A modular Rust workspace with separate crates for core contracts, budgeting, read-state, indexing, web processing, tools, agent execution, model access, and service orchestration.
- Project indexing, symbol outlines, lexical search, reference discovery, and context planning.
- Incremental index reuse and file-system watching.
- Read-coverage tracking to prevent unnecessary repeated reads of content that is still available to the model.
- Turn budgets, stop conditions, history compaction, and deterministic summaries of compacted tool output.
- A tool registry with file, search, shell, web-fetch, and batch operations.
- Dependency-aware batches with bounded parallel execution for operations that are safe to run concurrently.
- Web-fetch safeguards, including URL validation and protection against requests to private or local network addresses by default.
- Turn metrics and an offline test path using scripted or fake dependencies.
- A CLI and a service layer, with a Tauri desktop shell under active development.

The current Rust symbol index has a real AST extractor for Rust and lexical fallbacks for other languages. Language coverage and semantic resolution remain active areas of development.

## Project lineage

REX is the latest stage of an ongoing evolution:

```text
mini_code.py  ->  SKYNET  ->  REX
   prototype       builder     evolving core product
```

- **`mini_code.py`** was the original single-file experiment. It established the first ideas and mechanisms.
- **SKYNET** grew from that prototype into a larger Python-based harness, adding a more complete runtime, tools, services, workers, sessions, and multi-agent capabilities. It is currently being used to build and evolve REX.
- **REX** is the next architectural step: a dedicated Rust implementation intended to become the primary engineering runtime.

SKYNET is not being discarded. The intended long-term operating model is for SKYNET to remain independent of REX and take on a sentinel role once REX reaches a stable operational state. In that role, SKYNET would monitor REX, detect failures, and help restore a known-good version when REX cannot recover by itself.

The sentinel and recovery capabilities are an architectural direction, not a claim that a complete production recovery system is already implemented.

## Long-term direction

The long-term goal is a system that can improve its own engineering capabilities through a controlled cycle:

1. Inspect its own architecture and behavior.
2. Identify measurable weaknesses or opportunities.
3. Plan a change and evaluate its impact.
4. Implement the change in an isolated workspace or branch.
5. Run relevant tests, broader validation, and benchmarks.
6. Compare the result with the previous known-good version.
7. Promote the change only when the required checks pass.
8. Monitor the new version and preserve a recoverable baseline.

This is **controlled self-improvement**, not unrestricted self-modification. REX must not be able to silently remove the safeguards, recovery boundaries, or independent mechanisms that keep it recoverable. SKYNET is intended to provide an external recovery boundary rather than becoming a dependency inside REX itself.

These capabilities are part of the product's direction and should be treated as planned until their implementation and operational tests are present in the repository.

## Repository layout

```text
.
├── README.md                 # Project overview and development lineage
├── mini_code.py              # Historical single-file prototype
├── harness/                  # SKYNET: Python-based development harness
├── tools/                    # Repository maintenance and refactoring tools
├── REX/                      # Current Rust implementation
│   ├── crates/                # Modular Rust workspace
│   ├── apps/                  # Desktop application and UI
│   ├── README.md
│   ├── ARCHITECTURE.md
│   ├── DECISIONS.md
│   └── PLAN.md
└── docs/
    ├── EVOLUTION_AND_RECOVERY.md
    └── GITHUB_COPY.md
```

## Getting started

The Rust implementation has its own build, test, and usage instructions. Start with [`REX/README.md`](REX/README.md).

For architectural details, see:

- [`REX/ARCHITECTURE.md`](REX/ARCHITECTURE.md) — runtime flow, invariants, boundaries, and extension points.
- [`REX/DECISIONS.md`](REX/DECISIONS.md) — architectural decision records and the reasoning behind them.
- [`REX/PLAN.md`](REX/PLAN.md) — implementation status and remaining work.
- [`docs/EVOLUTION_AND_RECOVERY.md`](docs/EVOLUTION_AND_RECOVERY.md) — the relationship between `mini_code.py`, SKYNET, and REX, including the intended sentinel model.

## Project status

REX is under active development. The deterministic harness foundation is being implemented and expanded; the project should not yet be described as a fully autonomous, self-improving, self-healing software system.

Feature descriptions in this repository should distinguish between:

- **Implemented:** present in the code and covered by tests or other explicit verification.
- **In progress:** partially implemented or undergoing integration.
- **Planned:** part of the intended architecture but not yet delivered.

That distinction is important to the project. REX is intended to be an engineering system whose claims can be checked against its implementation.

---

*REX is an evolving engineering system. Its architecture, implementation, and operational model are expected to improve together.*
