/**
 * Scores the RAID sample (spec B.61) with the game's judges, each text alone, as
 * the game scores (spec B.51). Writes one predictions file per judge in RAID's
 * format, `[{ id, score }]`, for `scripts/benchmark_benchmark_raid.py evaluate`. Scores are divided by
 * 10 because RAID's threshold search expects 0–1; that keeps their order, so every
 * figure is the same. A text a judge cannot score after three tries gets a null
 * score, and the evaluation leaves it out for every detector.
 *
 *   conda run -n unslop-raid python scripts/benchmark_raid.py sample    # first, once
 *   pnpm raid [--scorers jev,haiku] [--concurrency 8]
 *
 * Every judge but the offline one (scorers.mock, which is no detector) runs unless
 * `--scorers` names others. Results are cached under scripts/.cache/results like
 * the harness's, so a rerun makes no new calls.
 */
import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { gameConfig } from "../web/src/config";
import type { ScorerOption } from "../web/src/game";
import * as scorers from "../web/src/scorers";
import {
  cacheDir,
  createDiskCache,
  createScriptProvider,
  intArg,
  mapWithConcurrency,
  readArgs,
  runScorersLocally,
} from "./common";

const args = readArgs({
  scorers: { type: "string" },
  concurrency: { type: "string" },
});
const concurrency = intArg(args.concurrency, 8);
const raidDir = path.join(cacheDir, "raid");

function pickJudges(): ScorerOption[] {
  if (args.scorers === undefined)
    return gameConfig.scorers.filter((s) => s.scorer !== scorers.mock);
  return args.scorers.split(",").map((id) => {
    const option = gameConfig.scorers.find((s) => s.id === id.trim());
    if (!option) {
      const known = gameConfig.scorers.map((s) => s.id).join(", ");
      throw new Error(`Unknown scorer "${id}". Known: ${known}`);
    }
    return option;
  });
}

type RaidText = { id: string; domain: string; model: string; text: string };
const sample = JSON.parse(
  await readFile(path.join(raidDir, "sample.json"), "utf8").catch(() => {
    throw new Error(
      `No RAID sample in ${raidDir}. Run: conda run -n unslop-raid python scripts/benchmark_raid.py sample`,
    );
  }),
) as RaidText[];

runScorersLocally({
  provider: createScriptProvider(),
  typesafeApiKey: process.env.TYPESAFE_API_KEY,
  cache: createDiskCache(path.join(cacheDir, "results")),
});

for (const { id, label, scorer } of pickJudges()) {
  let done = 0;
  const failures: string[] = [];
  const predictions = await mapWithConcurrency(sample, concurrency, async (item) => {
    let score: number | null = null;
    for (let attempt = 1; score === null && attempt <= 3; attempt++) {
      try {
        // The judges read only `current` (spec B.51).
        score = (await scorer.score({ original: item.text, current: item.text })).score / 10;
      } catch (error) {
        if (attempt === 3)
          failures.push(`${item.id}: ${error instanceof Error ? error.message : error}`);
      }
    }
    if (++done % 200 === 0) process.stderr.write(`\r${label}: ${done}/${sample.length}`);
    return { id: item.id, score };
  });
  const out = path.join(raidDir, `predictions-${id}.json`);
  await writeFile(out, JSON.stringify(predictions));
  process.stderr.write("\n");
  console.log(
    `${label}: ${predictions.length} scores written to ${out}, ${failures.length} failed`,
  );
  for (const failure of failures.slice(0, 5)) console.log(`  ${failure.slice(0, 160)}`);
}
