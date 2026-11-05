"""Fine-tune a Hugging Face token classifier on the annotated query set."""
import json, random, time

import numpy as np
import torch
from torch.utils.data import DataLoader, TensorDataset
from transformers import AutoModelForTokenClassification, AutoTokenizer

from .gold import load_gold, ner_dir
from .train import cli_family, load_config


def bio_labels(labels):
    """O plus B-/I- for each attribute."""
    tags = ["O"]
    for label in labels:
        tags += ["B-" + label, "I-" + label]
    return {tag: i for i, tag in enumerate(tags)}


def encode(tokenizer, examples, tag2id, cfg):
    """Queries -> input ids plus per-token BIO tags, aligned by character offsets."""
    texts = [query for query, _ in examples]
    batch = tokenizer(texts, truncation=True, max_length=cfg["gold"]["max_query_tokens"], padding="max_length",
                      return_offsets_mapping=True, return_tensors="pt")
    offsets = batch.pop("offset_mapping")
    tags = torch.full(batch["input_ids"].shape, -100, dtype=torch.long)
    for i, (_, spans) in enumerate(examples):
        real = [(j, a, b) for j, (a, b) in enumerate(offsets[i].tolist()) if a != b]
        for j, _, _ in real:
            tags[i, j] = tag2id["O"]
        for start, end, label in spans:
            first = True
            for j, a, b in real:
                if a < end and b > start:        # any character overlap
                    tags[i, j] = tag2id[("B-" if first else "I-") + label]
                    first = False
    return batch["input_ids"], batch["attention_mask"], tags


def main(family=None):
    cfg = load_config(family)
    data, labels = load_gold(cfg)
    gold = cfg["gold"]
    torch.manual_seed(gold["seed"])
    random.seed(gold["seed"])
    np.random.seed(gold["seed"])

    tag2id = bio_labels(labels)
    train = data[gold["train_split"]]
    print("labels %d (%d BIO tags) | train queries %d | train spans %d"
          % (len(labels), len(tag2id), len(train), sum(len(s) for _, s in train)))

    tokenizer = AutoTokenizer.from_pretrained(gold["base_model"])
    model = AutoModelForTokenClassification.from_pretrained(
        gold["base_model"], num_labels=len(tag2id),
        id2label={i: t for t, i in tag2id.items()}, label2id=tag2id)

    ids, mask, tags = encode(tokenizer, train, tag2id, cfg)
    loader = DataLoader(TensorDataset(ids, mask, tags), batch_size=gold["batch_size"],
                        shuffle=True, generator=torch.Generator().manual_seed(gold["seed"]))
    optimizer = torch.optim.AdamW(model.parameters(), lr=gold["learning_rate"])
    steps = gold["epochs"] * len(loader)
    schedule = torch.optim.lr_scheduler.LinearLR(optimizer, 1.0, 0.0, steps)

    started = time.perf_counter()
    model.train()
    for epoch in range(gold["epochs"]):
        total = 0.0
        for batch_ids, batch_mask, batch_tags in loader:
            optimizer.zero_grad()
            loss = model(input_ids=batch_ids, attention_mask=batch_mask,
                         labels=batch_tags).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            schedule.step()
            total += loss.item()
        print("  epoch %d/%d  loss %.4f" % (epoch + 1, gold["epochs"], total / len(loader)))

    directory = ner_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(directory)
    tokenizer.save_pretrained(directory)
    (directory / "labels.json").write_text(json.dumps(labels, indent=2), encoding="utf-8")
    size = sum(f.stat().st_size for f in directory.rglob("*") if f.is_file())
    print("saved %s  %.0f MB  |  %.1f s" % (directory, size / 1e6, time.perf_counter() - started))


if __name__ == "__main__":
    raise SystemExit(
        "Legacy NER training cannot verify human signoff. Use:\n"
        "  python -m app.hybrid_training train --config reviewed-training.json --output NEW_RUNTIME\n"
        "The historical implementation remains available in Git for research/recovery.")
