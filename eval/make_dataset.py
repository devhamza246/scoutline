"""Regenerate eval/dataset.jsonl from the sample leads: python -m eval.make_dataset"""
import json
from pathlib import Path

from app import sample_world

rows = [{"id": l["external_id"], "input": l, "tags": [l["industry"]]} for l in sample_world.leads()]
out = Path(__file__).with_name("dataset.jsonl")
out.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
print(f"wrote {len(rows)} cases to {out}")
