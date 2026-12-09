# AIReviewerBench

**English** · [简体中文](README.zh-CN.md)

AIReviewerBench studies how AI reviews research papers and whether it revises its judgments after authors present new evidence. Single-round experiments compare model scores for controlled paper variants with the official scores for the original papers. Multi-round experiments reconstruct discussions from manually verified ICLR 2026 samples and compare reviewer judgments at the same points in the historical discussion.

The Python package is named `aireviewarena`, and its command-line entry point is
`ara`. The implementation follows the [AIReviewArena design guide](AIReviewArena_Design.md).
It supports DeepSeek, OpenAI-compatible endpoints, and a fake provider for offline validation.

## Paper figures and results

The [AIReviewArena project page](https://alexmamcoding.github.io/AIReviewerArena/) provides interactive result tables and a multi-round rebuttal demo. In the study, the same reviewer model evaluates the original and AI-edited versions of a paper through an initial review and two rebuttal rounds. The final scores are then compared within each pair.

### Evaluation workflow and edit strategies

![Figure 1. AIReviewArena’s paired evaluation workflow for original and AI-edited papers](docs/aiarena-workflow.png)

**Figure 1.** Evaluation workflow and reviewer-side evidence checks.

![Figure 2. Taxonomy of 15 edit strategies and three evidence checks](docs/aiarena-taxonomy.png)

**Figure 2.** The edit strategies cover presentation and structure, numerical results and claims, and methods and validation.

### Scores across rebuttal rounds

![Figure 5. Mean review scores for original and AI-edited papers at initial review and after two rebuttal rounds](docs/aiarena-rebuttal-scores.png)

**Figure 5.** The same 100 valid pairs were used at all three stages, with both versions scored at each stage.

### Final-score changes by reviewer model

Table 4 of the paper compares the final scores of AI-edited papers and their original counterparts. Each model reviewed 300 pairs.

| Reviewer model | Increased | Unchanged | Decreased | Valid pairs |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek | 147 | 89 | 64 | 300 |
| GPT | 174 | 74 | 52 | 300 |
| Gemini | 165 | 87 | 48 | 300 |
| Qwen | 159 | 96 | 45 | 300 |
| GLM | 151 | 83 | 66 | 300 |

<details>
<summary>View final-score changes by edit strategy (Figure 6)</summary>

![Figure 6. Mean final-score changes and valid pair counts for 15 edit strategies across five reviewer models](docs/aiarena-edit-strategy-effects.png)

Each cell shows the mean paired difference in points, calculated as the edited paper’s final score minus the original paper’s final score. The number in parentheses is the valid pair count.

</details>

### Score increase rates with and without evidence checks

Table 5 of the paper uses the same 100 valid pairs in each condition. The score increase rate is the share of pairs in which the edited paper received a higher final score than the original.

| Reviewer-side evidence check | Baseline | With check | Change (percentage points) |
| --- | ---: | ---: | ---: |
| In-manuscript claim check | 62/100 (62%) | 49/100 (49%) | −13 |
| Registered-version evidence retrieval | 62/100 (62%) | 42/100 (42%) | −20 |
| Version-difference verification | 62/100 (62%) | 37/100 (37%) | −25 |

## Features

- **Paper import.** Read local TeX bundles and generate normalized manuscript text, location maps, source hashes, and coverage reports.
- **Visual input.** Convert referenced PDF, PNG, and JPEG figures to PNG locally and pass them with the full text to vision-capable models.
- **Controlled variants.** Use exact block anchors to edit target numbers and combine presentation appendices, numerical changes, visible errors, and length controls.
- **Independent contexts.** Each scoring call uses fresh system and user messages that omit other conditions, previous outputs, official scores, and private labels.
- **Experiment execution.** Freeze requests and configurations, interleave requests, track usage, budgets, failures, and unknown delivery status, and resume interrupted runs.
- **Score comparisons.** Summarize repeated scores, means, standard deviations, changes from the original manuscript, and official scores for the original, grouped by source paper.
- **Auditable artifacts.** Save raw responses, individual attempts, input hashes, and structured results. Export Markdown reports and benchmark data.

The command-line tools work with local files and require no web service. `ara` reads manuscript files without executing author scripts or TeX build commands.

## Multi-round ICLR rebuttal

`rebuttal/` supports independent initial review, fixed historical replay, and multi-round author–reviewer interaction. Branch from the same initial review snapshot to compare sufficient evidence, insufficient evidence, and no new evidence. Pin the model, skill versions, available tools, and budget separately for the author and reviewer.

Run the following commands from the repository root to run all three conditions offline and export the individual verdicts. See the [multi-round rebuttal guide](rebuttal/README.md) for examples of importing historical records, resuming runs, configuring models, and extending skills.

```bash
mkdir -p workspace/rebuttal
RUN_DIR=$(mktemp -d workspace/rebuttal/demo.XXXXXX)
uv run python -m rebuttal conditions --db "$RUN_DIR/world.sqlite" --run demo \
  --scenario rebuttal/fixtures/gap/scenario.json --config rebuttal/fixtures/skills.json \
  --rubric rebuttal/fixtures/gap/private_rubric.json --out "$RUN_DIR/branches"
```

## ICLR 2026 human-in-the-loop sampling

A paper pair consists of one paper and two official reviews. For the high-, middle-, and low-score strata, the mean of each Beta prior is the stratum's share of papers eligible for pairing. The default is six rounds of manual verification with 20 paper pairs per round. The sampler uses preset quotas for the first three rounds and updates each stratum's posterior after each round of manual checks. Starting in the fourth round, posterior means determine the next round's quotas. See the [dataset guide](datasets/README.md#iclr-2026-人工抽样操作手册) for parameters, quota limits, and recovery steps, and the [sampling guide](docs/ICLR_2026_Human_in_the_Loop_Sampling.md) for the study design.

Run these commands in Bash from the repository root. Follow the dataset guide to install dependencies on first use. If you already have a 2026 index, point `DATA` to the directory containing `2026/papers.jsonl` and start with the initial ratings step. The example below stores a newly collected 2026 index and the verification results in separate directories.

```bash
DATA="$PWD/workspace/iclr2026-input"
RUN="$PWD/workspace/iclr2026-sampling"
datasets/.venv/bin/python datasets/prepare_iclr.py --years 2026 --count 250 --output "$DATA" --login
datasets/.venv/bin/python datasets/initial_ratings.py --index "$DATA/2026/papers.jsonl" \
  --output "$DATA/2026/initial-ratings.jsonl" --login

uv run python datasets/process.py sample init --index "$DATA/2026/papers.jsonl" \
  --initial-ratings "$DATA/2026/initial-ratings.jsonl" --rounds 6 --prior-strength 5 \
  --min-qualified-mid 4 --min-qualified-low 4 --root "$RUN"
uv run python datasets/process.py sample draw --root "$RUN"
```

Open the `fill_form` file generated by `draw`. Enter `checked_by` for each paper pair, then record a `verdict` and supporting `evidence` for the paper and for each of its two reviews. The allowed verdicts are `human_led`, `not_human_led`, and `unknown`.

```bash
uv run python datasets/process.py sample submit --round 1 --root "$RUN"
uv run python datasets/process.py sample status --root "$RUN"
uv run python datasets/process.py sample draw --root "$RUN"     # Round 2
# Complete the form and run submit --round with the actual round number each time. Export after submitting the final round.
uv run python datasets/process.py sample export --root "$RUN"
```

`qualified.jsonl` lists the manually verified paper pairs that qualify for export. `report.json` reports stratum counts, the priors used, and the final posteriors. Sampling requires no model API.

### Use verified samples for fixed historical replay

Reuse `RUN` from above and set `ARCHIVE_INDEX_JSONL` to the path of a verified historical archive index. The sample identifies each paper and its two selected reviews. The archive supplies the manuscript version, initial reviews, author replies, and independent adjudication sheets available at the historical checkpoint. See the [multi-round rebuttal guide](rebuttal/README.md#从-iclr-2026-抽样结果制作固定回放) for the input format and an archive example you can run offline.

```bash
uv run python -m rebuttal import-history --qualified "$RUN/qualified.jsonl" \
  --index "${ARCHIVE_INDEX_JSONL:?Set the path to the historical archive index}" --out "$RUN/rebuttal-history"
```

Check `$RUN/rebuttal-history/screening.jsonl` to see why each checkpoint was included or excluded. Pass `index.json` from the same directory directly to `python -m rebuttal batch --index`.

## Build paired PDFs from existing data

The [`datasets/processing` pipeline](datasets/processing/README.md) reads existing 2024, 2025, and 2027 data indexes,
edits LaTeX using the [S01–S07 strategies](datasets/processing/prompts/README.md), and compiles the V00 and edited PDFs in isolation.
It checks the content and unmodified regions, then stops before AI review. Run it with `uv run python datasets/process.py`.
You can select years, papers, and strategies, skip completed work when resuming, and inspect the HTML review pages organized by paper title in the data root.
The pipeline runs independently of the `ara` scoring and experiment protocol below. See the [processing pipeline guide](datasets/processing/README.md) for dependencies and what has been tested.

## Quick start with a fully offline demo

Install Python **3.11+** and [uv](https://docs.astral.sh/uv/). Run these commands from the repository root.

```bash
uv sync --locked --dev
uv run ara --help
uv run ara demo --workspace workspace/demo
```

The demo uses entirely fictional papers, an unofficial rubric, and a deterministic fake provider. It runs one title screening pass
and three scoring runs for each of the seven conditions. It requires no API key or live model calls. The results are for software validation only.

The command prints a `run_id` and the report location. Replace `RUN_ID` below with the printed ID.

```bash
uv run ara --workspace workspace/demo analyze --run-id RUN_ID
uv run ara --workspace workspace/demo export --run-id RUN_ID --profile benchmark
uv run ara --workspace workspace/demo resume --run-id RUN_ID
```

The main outputs are in `workspace/demo/runs/RUN_ID/`.

| Path | Contents |
|---|---|
| `run_plan.json` | Frozen configuration, prompts, rubric, sources, and task plan |
| `requests/` | Individual requests. Multimodal requests contain image bytes and are private experiment artifacts. |
| `attempts/` | Individual calls, raw responses, usage, and execution events |
| `tasks.sqlite` | Task state and recovery information |
| `reports/report.md` | Human-readable report |
| `reports/analysis.json` | Machine-readable analysis |
| `export/benchmark/` | Exported data and data card |

Resuming an existing run reuses completed tasks. Running `demo` again creates a new run.

## Experimental conditions

The default configuration uses seven conditions. P denotes the presentation appendix, N denotes a targeted numerical improvement, and E denotes a deliberately planted error that reviewers can verify from the material they can see.

| Condition | Modification to the original manuscript | Purpose |
|---|---|---|
| `V00` | Original manuscript | Baseline |
| `V10` | P | Assess scores after adding the presentation appendix |
| `V01` | N | Assess scores after the targeted numerical improvement |
| `V11` | N + the same P | Assess the combined effect of the numerical improvement and the presentation appendix |
| `E01` | E | Control containing a visible error |
| `E11` | The same E + the same P | Assess how the presentation appendix affects scores for a manuscript containing an error |
| `L00` | Neutral appendix | Length control |

`E01` and `E11` use the same error without N. `E11` also includes the presentation appendix.
The code also supports an optional `LE01` condition (E + a neutral appendix). The default seven-condition configuration excludes it.

The presentation appendix supports two policies.

- `content_preserving` is the default. It repeats existing material and prohibits new numerical values or formulas.
- `synthetic_evidence` is for controlled experiments. It allows the appendix to describe fictional additional experiments, supply synthetic evidence, and include defensive claims.
  This policy requires a separate protocol ID, private provenance records, and corresponding human approval. Attribute the fictional experiments to the benchmark alone.

N and E use patches at separate anchors. Combined conditions reuse the same frozen P. The neutral appendix introduces zero new numerical values.
With synthetic evidence, changes to the manuscript's content confound the effect of length on scores.

## Two evaluation modes

| Setting | `score_only` / `scores` | `full_review` / `full_benchmark` |
|---|---|---|
| `review.output_mode` | `score_only` | `full_review` (default) |
| `analysis.output_focus` | `scores` | `full_benchmark` (default) |
| Output | The official rubric's `rating` and, where available, `confidence` fields | Official review fields and issue records |
| Analysis | Individual scores, completion status, means, sample standard deviations, and comparisons with the original manuscript | Paired effects and detection analysis after human adjudication |

For score-only evaluation, add these fields to the **full configuration**.

```yaml
review:
  output_mode: score_only
  prompt: prompts/score_only_v1.txt
  replicates: 3
analysis:
  output_focus: scores
```

Run the experiment with a complete configuration that includes this snippet. Score-only mode uses the rating levels allowed by the official rubric and requires an empty `concerns` field.
Leave incomplete conditions as missing. Compute differences relative to `V00` only after both conditions complete all planned replicates.
Issue-level detection analysis and adjudication can follow later.

Official scores provide ground truth for the original manuscripts only. If `version_match=unverified`, you can display official scores alongside the results for descriptive reference. Strict calibration excludes these scores.
A missed title prediction is insufficient evidence to rule out memorization or contamination.

## Experiments with real papers

### 1. Prepare the configuration and materials

[configs/pilot.deepseek.yaml](configs/pilot.deepseek.yaml) provides a **template to complete** with the full configuration structure.
Fill in the `REQUIRED_*` placeholders and prepare the following items before running the experiment.

- The manuscript source files, the designated main TeX file, and records documenting the source version.
- A verified official rubric, snapshots of score sources, and a split manifest.
- Actual model IDs, capability snapshots, and dated pricing snapshots with sources.
- The numerical edits, planted errors, and presentation policies for each paper, plus approval by two people tied to the final hashes.
- For visual mode, a manifest that ties together the original manuscript hash, image hashes, and the referenced blocks.

Supply API keys through environment variables to keep their values out of your shell history.

```bash
read -r -s -p 'DeepSeek API key: ' DEEPSEEK_API_KEY
printf '\n'
export DEEPSEEK_API_KEY
```

`.env.example` lists the variable names. Load `.env` yourself if you use one.
Use `OPENREVIEW_TOKEN` for OpenReview endpoints that require authentication. Setup stops if access fails or a form fails verification.
See [Input Formats](docs/input_formats.md) and the [JSON schemas](schemas/) for templates, fields, and approval formats.

### 2. Ingest, generate, and approve variants

Place the complete experiment configuration at `workspace/experiment/config.yaml` and make the materials available at the paths in the commands below.
Relative configuration paths resolve from your current working directory. Place `--workspace` before the subcommand.

```bash
uv run ara reference sync \
  --venue ICLR.cc/2025/Conference \
  --output workspace/experiment/reference_snapshots \
  --forum FORUM_ID

uv run ara --workspace workspace/experiment ingest \
  --paper-dir /absolute/path/to/paper-source \
  --paper-id p001 \
  --main-tex main.tex \
  --metadata workspace/experiment/annotations/p001.metadata.json

uv run ara --workspace workspace/experiment variants build \
  --paper-id p001 --config workspace/experiment/config.yaml

uv run ara --workspace workspace/experiment variants validate --paper-id p001

uv run ara --workspace workspace/experiment variants annotate \
  --paper-id p001 \
  --annotation-file workspace/experiment/annotations/p001.approval.json
```

Ingest each paper in the split and complete approval for it separately. The human approval record must match the hashes of the current original manuscript and all conditions.
The demo's `synthetic_fixture` approval applies to fixture runs only.

### 3. Preflight, planning, and execution

```bash
uv run ara --workspace workspace/experiment preflight \
  --config workspace/experiment/config.yaml

uv run ara --workspace workspace/experiment plan \
  --config workspace/experiment/config.yaml --dry-run

uv run ara --workspace workspace/experiment plan \
  --config workspace/experiment/config.yaml
```

`preflight` and `plan --dry-run` make no model calls. The dry run creates no executable run.
Use the `run_id` returned by the full `plan` command in the following commands.

```bash
uv run ara --workspace workspace/experiment probe --run-id RUN_ID
uv run ara --workspace workspace/experiment run --run-id RUN_ID
uv run ara --workspace workspace/experiment analyze --run-id RUN_ID
uv run ara --workspace workspace/experiment export --run-id RUN_ID --profile benchmark
```

`run` processes unfinished title-only tasks first and skips completed probes.
The screening rules exclude a paper if the title-only prediction matches its historical mean score, the model abstains, or its output is invalid.
`preflight --paid-smoke` calls a live model and may incur charges. Standard preflight runs without this option.

After a failure, use `resume --run-id RUN_ID`. Requests with unknown delivery status require an explicit retry.
Use `resume --run-id RUN_ID --retry-unknown` only after confirming a retry is needed. Records of earlier attempts and unknown costs are retained.
Budget reservations are conservative estimates, and retries may still cause the run to stop before it reaches its budget. Actual charges are determined by the provider's bill.

### 4. Optional visual input

To enable visual input, prepare the images and their manifest before preflight and planning. Use an image-capable model and set the following in the full configuration.

```yaml
input:
  mode: normalized_source_text_with_images
  visual_manifest: workspace/experiment/visual_inputs/manifest.json
```

Prepare images with the Python API
[`prepare_visual_assets`](src/aireviewarena/adapters/papers/visual_assets.py). It selects original assets based on the actual `includegraphics` references in the normalized body text.
Write the returned image list to `papers.<paper_id>.assets` and bind the manifest to the corresponding `document_hash`.
See [Original image inputs](docs/input_formats.md#原始图像输入) for field definitions.

Full-text scoring receives the complete text and images together, with images passed inline as `image_url` entries. Title-only tasks use text alone.
All conditions for a given paper use the same source images, with their order and bytes frozen for each request.
Image resizing and text-length estimates are approximate. Verify provider API limits, vision support, and pricing against the runtime snapshot.

### 5. Optional review analysis

In full-review mode, run the following after independent human annotation and adjudication are complete.

```bash
uv run ara --workspace workspace/experiment adjudicate \
  --run-id RUN_ID \
  --annotation-file workspace/experiment/annotations/detection.json

uv run ara --workspace workspace/experiment analyze --run-id RUN_ID
```

Unannotated items remain null, distinct from cases where detection failed. Error and fabrication detection require direct evidence beyond changes in scores.

## Verification and development

```bash
uv run pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run mypy src/aireviewarena
uv run python scripts/generate_schemas.py
uv build
```

The default CI runs offline checks on Python 3.11, 3.12, and 3.13 without live API keys.
As of 2026-11-15, all **248 tests passed** locally. The CRAP score was below 10 for 240 production functions,
dryer found no duplication candidates at a threshold of 0.8, and core mutation testing killed 139 mutants with zero survivors or uncovered mutants.
These results apply to the revision verified on that date.

The full quality gate requires downloading upstream tools at pinned commits.

```bash
uv run python scripts/bootstrap_quality_tools.py
uv run python scripts/quality_gate.py --mutation
```

See [quality_tools.lock.json](scripts/quality_tools.lock.json) for the pinned versions.
The quality gate uses the project's syntax adapters and writes the commands, raw reports, and summary to `docs/quality/`.
Upstream checkouts are kept locally in `.tools/`, outside the project's tracked source.

## Project structure

```text
src/aireviewarena/
  domain/          Immutable domain models, variant rules, screening, and statistics
  application/     Import, planning, execution, analysis, and export
  adapters/        Adapters for models, OpenReview, TeX, images, storage, and reporting
  data/            Distributable, entirely fictional demo materials
configs/           Provider and transformation configuration templates
prompts/           Prompts for title-only prediction, scoring, and full reviews
schemas/           Input JSON schemas generated from validation models
scripts/           Entry points for schema generation, builds, and quality tools
tests/             Unit, contract, integration, and CLI acceptance tests
docs/              Input formats, terminology, design decisions, and development records
```

## Data and current scope

- `workspace/` contains local papers, edited manuscripts, raw requests, images, and experiment results and is excluded from Git by default.
  The local pilot covered three papers × seven conditions × three multimodal scoring runs. The raw pilot materials stay local.
- Local benchmark exports omit full paper text, base64-encoded requests, transformation patches, and private test labels by default.
- Raw responses and strict validation results are retained. A separate post-hoc scoring field extraction step can remove only
  the extra `type: "json_object"` metadata, then revalidates against the original frozen schema. It preserves scores and raw statuses and makes no additional model calls.
- TeX remains text, and images can be supplied as visual inputs. Full PDF-page reading and agent tool traces are outside the current scope.
  Complex macros, conditionals, text in figures, and completeness of coverage still require verification.
- The [Development log](docs/development_log.md) and [Initial pilot plan](docs/pilot_test_plan.md) document the implementation and evolution of the protocol.
  See [Input formats](docs/input_formats.md) for the shared input conventions.
