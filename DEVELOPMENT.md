# Development notes

## Layout

One pnpm package, TypeScript everywhere, no build step for shared code. Tests sit next to the file they test.

| Folder     | Role                                                                                                                                                                                                                                                                  |
| ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `web/`     | Vite + React + Tailwind v4 game client. `src/config.ts` lists the scorers the player can pick from, each with its win line, the default one, and the guardrails (and the model `pnpm generate` uses), `src/game.ts` is the engine (check sequence and game state), `src/scorers.ts` holds the scorers and the one function that calls the Worker, `src/App.tsx` only renders state.                                                         |
| `worker/`  | Cloudflare Worker: `POST /api/task`, KV cache, per-IP rate limit, CORS. All of it is in `index.ts`: entry and router, then the task handler, then the KV cache and rate limiter. The only code that holds an API key.                                                                                              |
| `shared/`  | The `score-v1` task definition (`scoreV1.ts`: prompt, model, schema, parser), the `score-jev` task (`scoreJev.ts`: the jevslop port, its tells, weights and Jev call), the task, provider and `/api/task` wire types (`types.ts`), the task runner and cache key (`runTask.ts`), and the Anthropic adapter (`anthropic.ts`). The web app imports only types from here.        |
| `scripts/` | Node scripts run with tsx: eval harness, bank generator (with its `generate-v1` task in `generateV1.ts`), human-corpus builder, Pangram comparison, and the RAID benchmark (`raid.ts` for the judges, `benchmark_raid.py` for the Python side). They call the provider directly with `ANTHROPIC_API_KEY` (and `OPENAI_API_KEY` when generating with a GPT model) from the environment and never go through the Worker. Helpers, including the OpenAI adapter, are in `common.ts`.                                           |
| `data/`    | `passages.json` (the bank the game draws from), `human_corpus.json` (the harness's human baseline), `human_originals.json` (an AI rewrite of each, which the harness no longer uses since the judges score each text alone, spec B.51), `ai_eval.json` (three generated banks, for tuning a scorer), `ai_test.json` with `test_topics.json` (passages from four models on 100 other topics, only for testing a finished scorer), and `pangram_spot_checks.json` (Pangram verdicts checked by hand on its website, next to both judges' scores).                                                                                                                                                              |

Hosting: GitHub Pages at unslop.app for the app, Cloudflare for the Worker (spec Appendix B.8).

Design decisions and their reasons are logged in `spec.md`, Appendix B. Add an entry there whenever you settle an open question.

## Run

```bash
pnpm install
pnpm dev:web        # http://localhost:5173, proxies /api to the worker
pnpm dev:worker     # http://localhost:8787, needs worker/.dev.vars
```

The game scores through the Worker by default, so run both commands. The default judge, Claude Haiku (`scorers.llmBasic`), calls `score-v1`, and the meaning and grammar guardrails call Jev's `judge-jev` under any judge, so `worker/.dev.vars` needs `ANTHROPIC_API_KEY` as well as `TYPESAFE_API_KEY`. To play with no server, pick Offline in the app's Judge menu (`scorers.mock`); the Jev guardrails skip themselves after it.

## Verify

```bash
pnpm lint
pnpm typecheck    # shared/ + worker/, then web/, then scripts/
pnpm test         # every folder in one Vitest run
pnpm build        # web app into web/dist
```

## Scripts

`pnpm generate` and `pnpm harness` read `ANTHROPIC_API_KEY` (plus `TYPESAFE_API_KEY` for the Jev judge and, in `pnpm generate`, for the Jev guardrails, and `OPENAI_API_KEY` for `pnpm generate` with a GPT model and for `pnpm originals`) from `worker/.dev.vars`, the same git-ignored file the local Worker uses, so there is nothing to export. A key exported in your shell takes precedence.

```bash
pnpm corpus                                   # rebuild data/human_corpus.json (network only, no model calls)
pnpm originals                                # AI rewrites of new or changed human texts (unused since spec B.51)
pnpm generate --out data/passages.new.json    # generate a bank (default 60 passages) into a new file
pnpm harness --bank data/passages.new.json    # separation report for it; add --strict to fail on a miss
mv data/passages.new.json data/passages.json  # when both targets PASS, the game uses it
```

To measure a scorer's accuracy, run it over the generated banks in `data/ai_eval.json` on the tuning split. The report ends with the AUC against the modern human sources, the AUC against all of them (Gutenberg included), and both by generator and by human source. Every text is scored on its own, the way the judges always score: both send only the current text, never the original (spec B.51). Use `--split holdout` only to confirm a finished change (spec B.24).

```bash
pnpm harness --scorer jev --bank data/ai_eval.json --split tune
```

`generate` writes with `generationModel` from `web/src/config.ts` (gpt-4o at present; the options, Claude and GPT, are listed there), or with `--model <id>` for one run. `--topics <file>` takes the topics from a JSON array instead of the built-in 60. Every model gets the same prompt. Each candidate then goes through the game's own Check, with the default scorer (`defaultScorer` in `web/src/config.ts`), its win line and the guardrails, so changing the default there changes it here too (spec B.29). `--scorer <id>` picks another of the configured scorers for one run. A candidate is kept only if it passes every guardrail and scores above the win line: one the game would count as won before any edit is no puzzle. Each bank entry records its model in `generatedWith.model` and the tasks that scored it in `generatedWith.scoredWith`.

`pnpm harness` also scores with the default scorer, on that scorer's display scale, unless `--scorer` picks another or `--task` names one task. A task reports its own scale: `--task score-jev` gives Jev's composite without the display scale `scorers.jev` applies (spec B.30).

`pnpm pangram` compares the judges with Pangram, a commercial AI detector (spec B.50). It needs `PANGRAM_API_KEY` in `worker/.dev.vars`, plus the judges' keys. It scores the harness's texts with each judge (all but Offline, or `--scorers jev,haiku`) and with Pangram (`--model pangram-4.1` by default). For each one it reports how many texts pass as human, the AUC, agreement with Pangram's verdict, and the rank correlation with Pangram's score. `--show-disagreements` lists the texts where a judge and Pangram disagree. Pangram charges per started 100 words, about $21.55 for the default sets. It never pays twice for a text: results are cached under `scripts/.cache/pangram/<model>`. It calls nothing when the uncached texts would cost more than `--max-units` (default 500).

```bash
pnpm pangram --max-units 0                    # cost estimate only, no calls
pnpm pangram --limit 5                        # a cheap first run
pnpm pangram --show-disagreements             # the default sets, about $21.55 the first time
```

`generate` writes its output file even when it keeps fewer passages than requested, so write to a new file and replace `data/passages.json` only after the harness passes. The harness makes no model calls for passages the generator already scored.

Model results are cached under `scripts/.cache/results`, except generations, which are cached per model under `scripts/.cache/generations/<model>` so switching models never returns another model's passages. Bump a task's `version` in `shared/scoreV1.ts` or `scripts/generateV1.ts` after changing its prompt; that invalidates both the Worker's KV cache and the scripts' disk cache.

### RAID benchmark

RAID is the shared public benchmark for AI-text detectors (spec B.61). `scripts/benchmark_raid.py` draws a fixed sample of 3,360 texts from its labeled train split: for each of 8 domains, 200 human texts and 20 from each of 11 generators, every text cut to its first ~150 words at a sentence end. The game's judges score it with `pnpm raid`, Desklib's open detector with `benchmark_raid.py desklib`, and `benchmark_raid.py evaluate` scores every detector with RAID's own code. For each domain it sets the threshold that flags 5% of human texts, then reports the share of AI texts caught at that threshold, plus AUROC, by domain and by generator, next to the paper's published figures. All data and results stay in `scripts/.cache/raid/`, which git ignores: RAID's human texts include NYT articles and IMDb reviews.

The Python side runs in its own conda environment, once per machine:

```bash
conda create -n unslop-raid python=3.11 -y
conda run -n unslop-raid python -m pip install raid-bench pandas torch transformers sentencepiece protobuf
curl -L -o scripts/.cache/raid/train_none.csv https://dataset.raid-bench.xyz/train_none.csv   # 802 MB
```

Then:

```bash
conda run -n unslop-raid python scripts/benchmark_raid.py sample      # the fixed sample (seeded)
pnpm raid                                                    # Haiku and Jev, about 3,360 calls each, cached
conda run -n unslop-raid python scripts/benchmark_benchmark_raid.py desklib     # downloads the 1.7 GB model the first time
conda run -n unslop-raid python scripts/benchmark_benchmark_raid.py evaluate
```

Desklib was trained on RAID, so its RAID numbers are inflated. The published figures used full-length texts, so they are not an exact match for our 150-word cut.

## Judge accuracy

How well the two judges tell AI text from human text, as of 2026-10-20. Both score each text on its own, with no original passage (spec B.51). The details and every decision behind these numbers are in spec B.50 (Pangram), B.51 (text-only judges) and B.61 (RAID).

Four measures are used:

- **AUC:** the chance that a random AI text scores higher than a random human text. It needs no win line.
- **AI caught at 5% (or 1%) of human texts flagged:** the standard measure for commercial detectors, and the one RAID ranks them by.
- **Human texts that win:** human texts at or below the judge's win line, so a player who wrote like a person would win.
- **AI passages won before any edit:** AI passages at or below the line, puzzles that would need no work.

**Our own data.** The 580 AI passages in `data/ai_eval.json` and `data/ai_test.json` come from gpt-4o, gpt-4, gpt-3.5-turbo and Claude Haiku 4.5. They are scored against the 198 human texts in `data/human_corpus.json`: Project Gutenberg, Wikipedia revisions from before ChatGPT, Stack Exchange and Wikivoyage. Desklib is an open detector that has never seen these texts.

| | AUC | AI caught at 5% / 1% flagged | Human texts that win | AI won before any edit |
| --- | --- | --- | --- | --- |
| Haiku, line 5 | 0.998 | 98.8% / 97.9% | 180 (91%) | 2 of 580 |
| Jev, line 3 | 0.994 | 97.2% / 75.5% | 185 (93%) | 4 of 580 |
| Desklib, cutoff 0.5 | 1.000 | 100% / 99.8% | 173 (87%) | 0 of 580 |

**RAID**, the public benchmark: 3,360 texts from 11 models and 8 kinds of writing, cut to 150 words. The figure is the share of AI texts caught at 5% of human texts flagged.

| | All 11 models | 6 chat models | 5 base models | ChatGPT / GPT-4 |
| --- | --- | --- | --- | --- |
| Haiku | 63% | 86% | 36% | 94% / 89% |
| Jev | 53% | 72% | 30% | 92% / 81% |

Published figures on full-length RAID texts are Originality.ai 85%, Binoculars 80% and GPTZero 66.5%. Desklib scores 91%, but RAID is its training data, so that number is inflated.

**Pangram,** the leading commercial detector, has not been run in bulk: the API needs paid credits (`pnpm pangram` is ready for them). Twelve texts were checked by hand on its website and recorded in `data/pangram_spot_checks.json`. Pangram got all 12 right; Haiku got 5 and Jev 7. Most were picked because the judges found them hard, so this shows Pangram is stronger on our judges' worst cases, not how often each is right.

**Known weak spots:**

- **Human texts wrongly called AI:** promotional travel writing (9 of 41 Wikivoyage texts under Haiku) and polished explanatory prose.
- **AI text that slips through:** first-person complaint reviews. All four laptop complaints are among Haiku's nine lowest-scoring AI passages, and the two it lets win are both laptop complaints. Pangram called all three it checked AI.
- **Raw base-model text:** neither judge catches most of it on RAID. They look for assistant-style writing, which the game's passages always have.
- **Edited or disguised AI text** is not measured yet. It is the closest test to a player's edits; RAID's attacked texts are the next step.

**To rerun:**

- `pnpm harness --scorer haiku` (or `jev`) gives AUC and wins on our data;
- `pnpm raid`, then the `benchmark_raid.py` steps above, gives the RAID figures.

The "AI caught at 5% / 1%" columns and Desklib on our data came from one-off scripts. They are not yet part of the harness.

## Deploy

`.github/workflows/deploy.yml` runs on every push to `main`: verify (lint, typecheck, test, build, and a Worker bundle dry-run), then deploy the app to GitHub Pages at unslop.app and the Worker to Cloudflare. One-time setup:

1. GitHub: Settings → Pages → Source "GitHub Actions". Add repository variable `VITE_API_BASE_URL` (the Worker origin, no path; the client appends `/api/task`) and secrets `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`.
2. Cloudflare: `pnpm exec wrangler kv namespace create TASK_CACHE` and `... RATE_LIMIT`, paste the ids into `worker/wrangler.toml`, then `pnpm exec wrangler secret put ANTHROPIC_API_KEY --config worker/wrangler.toml` and the same for `TYPESAFE_API_KEY`. After the first deploy, add the Worker's origin to `ALLOWED_ORIGINS` only if it differs from the defaults.
3. DNS: point `unslop.app` at GitHub Pages, then in Settings → Pages set the custom domain to `unslop.app` and enable HTTPS. The repo has no CNAME file: a workflow deploy ignores one and uses this setting.

To deploy the Worker by hand: `pnpm deploy:worker`.

Note: `.gitignore` ignores `*.md`, so a new Markdown file is not tracked until you `git add -f` it. Existing docs are tracked normally.
