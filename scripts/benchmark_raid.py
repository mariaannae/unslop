"""
RAID benchmark for the game's judges (spec B.61). RAID (Dugan et al., ACL 2024) is
the shared benchmark for AI-text detectors: human texts and 11 generators across 8
domains. This script draws a fixed sample from its labeled train split, scores it
with Desklib's open detector, and evaluates every detector's predictions with
RAID's own code: per domain, a threshold that wrongly flags 5% of human texts,
then the share of AI texts caught at it, and AUROC. `pnpm raid` scores the same
sample with the game's judges.

Runs in the `unslop-raid` conda environment (see DEVELOPMENT.md):

    conda run -n unslop-raid python scripts/benchmark_raid.py sample      # once
    pnpm raid                                                    # the judges
    conda run -n unslop-raid python scripts/benchmark_benchmark_raid.py desklib
    conda run -n unslop-raid python scripts/benchmark_benchmark_raid.py evaluate

Everything lives in scripts/.cache/raid/ (git-ignored): RAID's human texts include
NYT articles and IMDb reviews, so none of it belongs in the repository.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

CACHE = Path(__file__).resolve().parent / ".cache" / "raid"
TRAIN = CACHE / "train_none.csv"
SAMPLE = CACHE / "sample.json"

HUMAN_PER_DOMAIN = 200
PER_MODEL_PER_DOMAIN = 20
MAX_WORDS = 150
MIN_WORDS = 50
SEED = 20261020

# Published accuracy at FPR 5% on RAID's unattacked outputs, all models pooled
# (RAID paper, Table 6 "None" column, matching Table 15's totals). Full-length
# texts, RAID's test split, queried January 2024.
PUBLISHED = {"Originality": 0.850, "Binoculars": 0.796, "GPTZero": 0.665}

WORD = re.compile(r"\S+")
SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s|$)")


def truncate(text: str) -> str | None:
    """
    The text up to the last sentence end within MAX_WORDS words, keeping its line
    breaks; cut at MAX_WORDS words when no sentence ends between MIN_WORDS and
    MAX_WORDS. None for a text shorter than MIN_WORDS.
    """
    words = list(WORD.finditer(text))
    if len(words) < MIN_WORDS:
        return None
    if len(words) <= MAX_WORDS:
        return text.strip()
    limit = words[MAX_WORDS - 1].end()
    ends = [m.end() for m in SENTENCE_END.finditer(text, 0, limit + 1) if m.end() <= limit]
    cut = ends[-1] if ends else limit
    if len(WORD.findall(text[:cut])) < MIN_WORDS:
        cut = limit
    return text[:cut].strip()


def sample() -> None:
    import pandas as pd

    df = pd.read_csv(TRAIN)
    rows = []
    for (domain, model), group in df.groupby(["domain", "model"]):
        want = HUMAN_PER_DOMAIN if model == "human" else PER_MODEL_PER_DOMAIN
        taken = 0
        for _, row in group.sample(frac=1, random_state=SEED).iterrows():
            text = truncate(str(row["generation"]))
            if text is None:
                continue
            rows.append(
                {
                    "id": row["id"],
                    "domain": domain,
                    "model": model,
                    "decoding": None if pd.isna(row["decoding"]) else row["decoding"],
                    "repetition_penalty": None
                    if pd.isna(row["repetition_penalty"])
                    else row["repetition_penalty"],
                    "attack": row["attack"],
                    "text": text,
                }
            )
            taken += 1
            if taken == want:
                break
    SAMPLE.write_text(json.dumps(rows, indent=1))
    counts = pd.DataFrame(rows).groupby(["domain", "model"]).size().unstack(fill_value=0)
    print(f"{len(rows)} texts written to {SAMPLE}")
    print(counts.to_string())


def desklib(input_file: Path, out: Path) -> None:
    """Desklib's AI-text detector (desklib/ai-text-detector-v1.01): AI probability per text."""
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    import torch
    import torch.nn as nn
    from transformers import AutoConfig, AutoModel, AutoTokenizer, PreTrainedModel

    # The model card's class: DeBERTa-v3-large, mean pooling, one logit.
    class DesklibAIDetectionModel(PreTrainedModel):
        config_class = AutoConfig

        def __init__(self, config):
            super().__init__(config)
            self.model = AutoModel.from_config(config)
            self.classifier = nn.Linear(config.hidden_size, 1)
            self.post_init()

        def forward(self, input_ids, attention_mask):
            hidden = self.model(input_ids, attention_mask=attention_mask)[0]
            mask = attention_mask.unsqueeze(-1).expand(hidden.size()).float()
            pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
            return self.classifier(pooled)

    name = "desklib/ai-text-detector-v1.01"
    device = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    tokenizer = AutoTokenizer.from_pretrained(name)
    model = DesklibAIDetectionModel.from_pretrained(name).to(device).eval()

    items = json.loads(input_file.read_text())
    results = []
    batch = 16
    with torch.no_grad():
        for start in range(0, len(items), batch):
            chunk = items[start : start + batch]
            encoded = tokenizer(
                [item["text"] for item in chunk],
                padding=True,
                truncation=True,
                max_length=768,
                return_tensors="pt",
            ).to(device)
            probabilities = torch.sigmoid(model(encoded["input_ids"], encoded["attention_mask"]))
            for item, p in zip(chunk, probabilities.view(-1).tolist()):
                results.append({"id": item["id"], "score": p})
            print(f"\r{len(results)}/{len(items)}", end="", file=sys.stderr)
    print(file=sys.stderr)
    out.write_text(json.dumps(results))
    print(f"{len(results)} scores written to {out}")


def evaluate() -> None:
    import pandas as pd
    from raid import run_evaluation

    df = pd.DataFrame(json.loads(SAMPLE.read_text()))
    detectors = {}
    for path in sorted(CACHE.glob("predictions-*.json")):
        detectors[path.stem.removeprefix("predictions-")] = {
            r["id"]: r["score"] for r in json.loads(path.read_text())
        }
    if not detectors:
        sys.exit(f"No predictions-*.json in {CACHE}. Run pnpm raid and/or the desklib step.")

    # Every detector is judged on the same texts: those all of them scored.
    common = set(df["id"])
    for scores in detectors.values():
        common &= {i for i, s in scores.items() if s is not None}
    left_out = len(df) - len(common)
    df = df[df["id"].isin(common)].reset_index(drop=True)
    print(f"{len(df)} texts ({(df.model == 'human').sum()} human), {left_out} left out because a detector failed on them")
    print("Desklib was trained on RAID, so its numbers here are inflated.\n")

    def pick(scores, **want):
        for record in scores:
            if all(record[k] == want.get(k, "all") for k in ("domain", "model", "decoding", "repetition_penalty", "attack")):
                tpr = record["accuracy"].get("0.05")
                return (None if tpr is None else tpr["accuracy"]), record["auroc"]
        return None, None

    results = {}
    for name, scores in detectors.items():
        predictions = [{"id": i, "score": scores[i]} for i in df["id"]]
        results[name] = run_evaluation(predictions, df, target_fpr=0.05)

    names = list(results)
    fmt = lambda x: "  –  " if x is None else f"{100 * x:5.1f}"
    head = f"{'':28}" + "".join(f"{n:>20}" for n in names)

    print("Share of AI texts caught at 5% of human texts flagged (AUROC in brackets)")
    print(head)
    rows = [("all", {})]
    rows += [(f"  {d}", {"domain": d}) for d in sorted(df.domain.unique())]
    rows += [(f"  {m}", {"model": m}) for m in sorted(df[df.model != "human"].model.unique())]
    for label, want in rows:
        cells = []
        for n in names:
            tpr, auroc = pick(results[n]["scores"], **want)
            cells.append(f"{fmt(tpr)} ({fmt(auroc)})")
        print(f"{label:28}" + "".join(f"{c:>20}" for c in cells))

    print("\nHuman texts actually flagged at each domain's threshold (target 5%)")
    for n in names:
        fprs = results[n]["fpr"]["0.05"]
        print(f"  {n:18}" + "  ".join(f"{d} {100 * f:.1f}" for d, f in sorted(fprs.items())))

    print("\nPublished, RAID paper (full-length texts, all models pooled, no attacks):")
    print("  " + ", ".join(f"{k} {100 * v:.1f}" for k, v in PUBLISHED.items()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sample", help="draw the fixed sample from train_none.csv")
    d = sub.add_parser("desklib", help="score texts with Desklib's detector")
    d.add_argument("--input", type=Path, default=SAMPLE, help="JSON list of {id, text}")
    d.add_argument("--out", type=Path, default=CACHE / "predictions-desklib.json")
    sub.add_parser("evaluate", help="RAID's evaluation of every predictions-*.json")
    args = parser.parse_args()
    if args.command == "sample":
        sample()
    elif args.command == "desklib":
        desklib(args.input, args.out)
    else:
        evaluate()


if __name__ == "__main__":
    main()
