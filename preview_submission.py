"""Render the 30 canonical challenge cases without starting the web server.

Run from the project folder:
    .\\.venv\\Scripts\\python.exe preview_submission.py

Writes the required submission.jsonl artifact. The deployed API remains the
actual judge interface described by challenge-testing-brief.md.
"""

from __future__ import annotations

import json
from pathlib import Path

from bot import compose

ROOT = Path(__file__).parent
DATASET = ROOT / "expanded"


def load_records(folder: Path, key: str) -> dict[str, dict]:
    return {
        record[key]: record
        for path in folder.glob("*.json")
        for record in [json.loads(path.read_text(encoding="utf-8"))]
    }


def main() -> None:
    categories = load_records(DATASET / "categories", "slug")
    merchants = load_records(DATASET / "merchants", "merchant_id")
    customers = load_records(DATASET / "customers", "customer_id")
    triggers = load_records(DATASET / "triggers", "id")
    pairs = json.loads((DATASET / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]

    messages: list[dict] = []
    for pair in pairs:
        merchant = merchants[pair["merchant_id"]]
        customer = customers.get(pair.get("customer_id"))
        message = compose(
            categories[merchant["category_slug"]],
            merchant,
            triggers[pair["trigger_id"]],
            customer,
        )
        messages.append({"test_id": pair["test_id"], **message})

    output = ROOT / "submission.jsonl"
    output.write_text(
        "\n".join(json.dumps(message, ensure_ascii=False) for message in messages) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(messages)} messages to {output.name}")


if __name__ == "__main__":
    main()
