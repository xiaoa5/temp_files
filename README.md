# BeliefFlow

A multi-agent FSM harness on top of the
[Theory-of-Space (ToS)](https://github.com/Zhi2025/Theory-of-Space) benchmark
that gives a small LLM **explicit, incrementally-built structured memory**
(room graph, uncrossed-gates frontier) instead of relying on the model's
context window alone.

> **Status.** Research artifact. Not actively maintained. Forks welcome.
> See [What this shows](#what-this-shows) below for the headline result
> and the known caveats.

## What this shows

The ToS paper's headline finding is that *active exploration is the
primary bottleneck* for foundation models on spatial-belief tasks:
rule-based scripted proxies reach target coverage in ~9 steps while SOTA
models need ≥14 and still underperform.

On one specific failure seed (4 rooms, 20 objects, 3 gates, 50-step
budget, `seed=101`) we observed the same pathology — the LLM planner
locked into a 3-cell limit cycle, used 44 of 50 steps on three
positions, and never discovered one of the four rooms.

After a ~30-line state patch in the FSM controller that exposes two
structured fields to the planner prompt:

- `known_uncrossed_gates` = (gates observed) − (gates crossed), i.e. a
  frontier of guaranteed entry points to unexplored regions
- `gates_seen_per_room` = a minimal room graph built incrementally from
  observations (no oracle access to the ground-truth adjacency)

…the same model on the same seed reached **100% node coverage in 31
steps and self-terminated**, beating the rule baseline (78%).

| Variant | Memory surfaced to planner | seed=101 node cov |
|---|---|---|
| v0 baseline | none | 61% |
| v1 hard blacklist | `gates_already_crossed` as ban-list | 52% (room-trap) |
| v2 soft TTL=∞ | `last_gate_crossed`, cleared only on new obj | 70% (rotate-forever) |
| v3 TTL=1 | `last_gate_crossed`, cleared every step | 70% (favorite-path lock-in) |
| **v4 room-graph** | `known_uncrossed_gates` + `gates_seen_per_room` + TTL=1 | **100% / 31 steps** |

The lesson is that **blacklisting is strictly worse than frontier
exposure**: v1 removed options and got stuck worse, v4 added a ranked
target list and solved the seed. Each intermediate variant failed at a
different failure mode, which doubles as a small map of what a planner
prompt *cannot* substitute for structured state.

**Why it matters.** The ToS paper compares two extremes — (a) foundation
models with no scaffolding and (b) scripted oracle proxies with a
complete ground-truth room graph. The middle position — *LLM planner +
non-oracle structured memory built incrementally from observations* —
is not in the paper's Table 1. This repo is a single data point in that
gap, suggesting a meaningful fraction of the "active exploration
bottleneck" is a working-memory externalisation problem rather than a
reasoning problem.

### Caveats (important)

- **Single seed.** The 61% → 100% result is on `seed=101` only. Other
  large-preset seeds have not been re-run under v4 yet. Do not read this
  as a general claim about the U-curve.
- **Metric.** `node_coverage` here counts the BeliefFlow `observed` flag
  on `state.objects`; it is not identical to the paper's AC-3
  information-gain metric $\mathcal{E}$. Direct comparison to the paper's
  Table requires implementing $\mathcal{E}$ or running through
  `tos_base`'s own scorer.
- **Prompt sensitivity.** The phrase *"KNOWN UNCROSSED GATE — HIGHEST
  PRIORITY"* is load-bearing. Gemma 4 31B followed it; weaker backbones
  may not.
- **Text world only.** Vision world and the False Belief revision
  protocol are out of scope for this repo.

## Architecture

```
      ┌──────────────────┐
      │  ToS environment │  (textual, partial observability)
      └────────┬─────────┘
               │ observation
               ▼
      ┌──────────────────┐   structured belief diff
      │   ParserAgent    │──────────────────────────┐
      └──────────────────┘                          │
               │                                    ▼
               │                          ┌─────────────────┐
               │                          │   SharedState   │
               │                          │  (room graph,   │
               │                          │   uncrossed     │
               │                          │    gates, …)    │
               │                          └────────┬────────┘
               ▼                                   │
      ┌──────────────────┐    PlannerInput         │
      │  PlannerAgent    │◄────────────────────────┘
      └────────┬─────────┘
               │ action
               ▼
      ┌──────────────────┐
      │  CriticAgent     │  (optional sanity check)
      └────────┬─────────┘
               │
               ▼  FSMController loops back to env
```

All three agents use JSON-schema guided decoding against an
OpenAI-compatible backbone. The state-patch described above lives in
`src/beliefflow/fsm/controller.py` and
`src/beliefflow/core/schemas.py::PlannerInput`.

## Hardware and backbone

BeliefFlow is **backbone-agnostic**. Anything exposing an
OpenAI-compatible `/v1/chat/completions` endpoint with JSON-schema
guided decoding works — hosted APIs or a local vLLM server.

The headline result above was produced with **Gemma 4 31B IT** on an
RTX PRO 6000 (96 GB) via vLLM. That is not a requirement — it was a
cost-control choice so we could run hundreds of bench episodes cheaply.
For a one-off reproduction, any capable model will do.

Minimum tested configuration: Gemma-class instruct model, ≥4B params,
supports JSON-schema response format, temperature 0.0, ~2K output tokens.

## Quickstart

### 1. Install

```bash
conda create -n beliefflow python=3.11 -y
conda activate beliefflow
pip install -e .
```

### 2. Clone the ToS environment

The ToS repo is not vendored here. BeliefFlow now supports either:

- a sibling checkout: `../Theory-of-Space`
- an in-repo checkout: `./Theory-of-Space`

The sibling layout is the recommended one.

```bash
cd ..
git clone https://github.com/Zhi2025/Theory-of-Space.git
cd Theory-of-Space
pip install -e .
cd ../beliefflow
```

### 2.5. `PYTHONPATH` notes

The current scripts auto-detect both supported ToS layouts. On Windows,
setting `PYTHONPATH` can still help if you want to run modules manually.

`cmd.exe`:

```bat
set PYTHONPATH=C:/project/my_data/Theory-of-Space;C:/project/my_data/Theory-of-Space/vagen/env/spatial/Base;C:/project/my_data/beliefflow/src
```

PowerShell:

```powershell
$env:PYTHONPATH="C:/project/my_data/Theory-of-Space;C:/project/my_data/Theory-of-Space/vagen/env/spatial/Base;C:/project/my_data/beliefflow/src"
```

Adjust the paths if your checkout lives somewhere else.

### 3. Configure a backbone

Edit `config/models.yaml`. The default points at `http://localhost:8000/v1`
expecting a local vLLM server. Replace `base_url` / `model_name` /
`api_key` with whatever endpoint you want to use.

```yaml
default: gemma4-31b

backbones:
  gemma4-31b:
    provider: vllm
    base_url: "http://localhost:8000/v1"
    model_name: "your-model-name"
    api_key: "EMPTY"
    ...
```

An official OpenAI option is also preconfigured now:

```yaml
  gpt-5.4-nano:
    provider: openai
    base_url: "https://api.openai.com/v1"
    model_name: "gpt-5.4-nano"
    api_key: "PASTE_OPENAI_API_KEY_HERE"
```

So if you want to bypass the ngrok / vLLM tunnel, just fill the API key
in `config/models.yaml` and select:

```bash
python demo_fsm.py --agents llm --planner-mode split --backbone gpt-5.4-nano --seed 42
```

### 4. Run a single demo episode

```bash
python demo_fsm.py --seed 42
```

This runs one episode on the small preset and prints the per-step trace.

### 5. Run the Phase 2 benchmark

```bash
python scripts/bench_phase2.py \
    --modes rule llm \
    --sizes small medium \
    --seeds 42 7 13 101
```

Outputs go to `benchmarks/phase2_<timestamp>.{json,md}` and per-episode
traces to `traces/`.

Example used during local runs on Windows:

```bat
set PYTHONPATH=C:/project/my_data/Theory-of-Space;C:/project/my_data/Theory-of-Space/vagen/env/spatial/Base;C:/project/my_data/beliefflow/src
python scripts/bench_phase2.py --modes rule llm --sizes medium --seeds 42 7 13 101
```

To reproduce the v4 headline result:

```bash
python scripts/bench_phase2.py --modes llm --sizes large --seeds 101
```

Expected: `steps=31 node=100% term=coverage` on a capable backbone.

## Usage

This repo has three practical entrypoints:

- `demo_fsm.py`: run a single episode end to end
- `scripts/bench_phase2.py`: run batched benchmark episodes
- `FSMController`: use the exploration loop programmatically from Python

### Common commands

Run a single rule-based episode:

```bash
python demo_fsm.py --agents rule --seed 42
```

Run a single LLM-backed episode with the default backbone from
`config/models.yaml`:

```bash
python demo_fsm.py --agents llm --seed 42
```

Run the split waypoint/action planner path:

```bash
python demo_fsm.py --agents llm --planner-mode split --seed 42
```

Run the same path against the official OpenAI endpoint:

```bash
python demo_fsm.py --agents llm --planner-mode split --backbone gpt-5.4-nano --seed 42
```

Run an ensemble planner episode:

```bash
python demo_fsm.py --agents ensemble --ensemble-n 3 --seed 42
```

`ensemble` currently supports `--planner-mode legacy` only.

Override the backbone configured in `config/models.yaml`:

```bash
python demo_fsm.py --agents llm --backbone gemma4-31b --seed 42
```

Suppress per-step logs:

```bash
python demo_fsm.py --agents rule --seed 42 --quiet
```

### What the demo writes

- Console: per-step FSM trace and final metrics
- `traces/`: JSON step traces via `EpisodeTrace`
- Final printed metrics:
  - steps used
  - node coverage
  - edge coverage
  - average position error
  - facing accuracy

### Run offline tests

These tests use the mock LLM client and do not require a live model
endpoint.

Run all tests:

```bash
pytest -q
```

Run only offline tests:

```bash
pytest tests -q
```

Run a single agent test:

```bash
pytest tests/test_planner_agent_offline.py -q
```

### Programmatic usage

If you want to embed BeliefFlow in another script, the minimal pattern is:

```python
from beliefflow.env.adapter import TextWorldEnv
from beliefflow.fsm.controller import FSMController
from beliefflow.logging.trace import EpisodeTrace
from beliefflow.rules.parser import RuleParser
from beliefflow.rules.map_updater import RuleMapUpdater
from beliefflow.rules.conflict_detector import RuleConflictChecker
from beliefflow.rules.planner import RulePlanner
from beliefflow.rules.reviser import RuleReviser
from demo_fsm import ExecutorAdapter

env = TextWorldEnv(n_rooms=2, n_objects=4, room_size=8, seed=42, max_steps=20)
state = env.reset()

controller = FSMController(
    planner=RulePlanner(),
    executor=ExecutorAdapter(env),
    parser=RuleParser(),
    updater=RuleMapUpdater(),
    checker=RuleConflictChecker(),
    reviser=RuleReviser(),
    trace=EpisodeTrace(root="traces", tag="example"),
    verbose=True,
)

final_state = controller.run(state)
print(final_state.node_coverage, final_state.edge_coverage)
```

The controller itself lives in
`src/beliefflow/fsm/controller.py` and only orchestrates the loop:
plan -> execute -> parse -> update -> check -> revise.

### Benchmark usage

Dry-run the benchmark matrix:

```bash
python scripts/bench_phase2.py --dry-run
```

Run only rule baselines:

```bash
python scripts/bench_phase2.py --rule-only --sizes small medium --seeds 42 7 13
```

Run only LLM episodes on one preset:

```bash
python scripts/bench_phase2.py --llm-only --sizes large --seeds 101
```

Benchmark outputs:

- `benchmarks/phase2_<timestamp>.json`
- `benchmarks/phase2_<timestamp>.md`
- `traces/bench_*`

### Troubleshooting

- `ModuleNotFoundError` for ToS imports:
  `PYTHONPATH` is not set correctly or the sibling `Theory-of-Space`
  checkout is missing.
- LLM mode fails immediately:
  check `config/models.yaml` and make sure the configured endpoint
  supports OpenAI-compatible chat completions with JSON-schema output.
- Windows path issues:
  prefer the PowerShell `PYTHONPATH` example above and keep both repos as
  sibling directories.

## Repo layout

```
src/beliefflow/
    core/           SharedState, PlannerInput, other schemas
    engine/         OpenAI-compatible client, mock client, primitives
    env/            ToS adapter
    fsm/            FSMController — state tracking lives here
    agents/         ParserAgent, PlannerAgent, CriticAgent, ensemble
    rules/          rule-baseline planner, parser, conflict detector
    logging/        EpisodeTrace
scripts/
    bench_phase2.py
tests/
    *_offline.py    offline tests (mock client, no LLM required)
config/
    models.yaml
demo_fsm.py         single-episode runner with live printing
```

## What is NOT in this repo

- The ToS environment itself (clone separately — see step 2)
- Vision world / multimodal pipeline
- False Belief revision benchmark
- `EnsemblePlannerAgent` live benchmarks (the class exists but has
  offline tests only)
- `large` preset results on seeds other than `seed=101`
- Anything resembling production hardening

## License

MIT. See `LICENSE`.

The ToS environment (cloned separately) has its own license — check
`Theory-of-Space/LICENSE` before redistributing.

## Acknowledgements

Built on top of [Theory-of-Space](https://github.com/Zhi2025/Theory-of-Space).
The scripted `AgentProxy` / `OracleAgentProxy` in that repo was the
reference point for designing the minimal non-oracle state that
BeliefFlow's v4 patch exposes to the planner.
