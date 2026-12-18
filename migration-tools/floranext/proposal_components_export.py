"""Combine verified, privately captured Flowers/Supplies panels into a POS catalog."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import proposal_components as pc


def assemble(folder, shop):
    def read(path):
        return json.loads((folder / path).read_text(encoding="utf-8"))

    entries = []
    for kind in ("Floral", "Supply"):
        index = pc.rows(read(kind + ".json"), 10000, 0)
        paths = {f"{kind}{i}.json" for i in range(len(index))}
        if paths != {p.name for p in folder.glob(kind + "[0-9]*.json")}:
            raise ValueError(f"Missing or extra {kind} detail files.")
        for i, summary in enumerate(index):
            raw = read(f"{kind}{i}.json")
            entry = pc.component(raw)
            if "cost_for_all" not in raw or any("description" not in v for v in raw["variations"]):
                raise ValueError(f"Missing fields in {kind} row {i+1}.")
            labels = [v["label"].split() for v in entry["variations"]]
            expected = [pc.text(v, 240).split() for v in summary["labels"]]
            if (entry["type"] != kind or entry["name"].strip() != summary["name"].strip()
                    or labels != expected):
                raise ValueError(f"Check {kind} row {i+1} against the unfiltered list.")
            entries.append(entry)
    package = {"format": pc.FORMAT, "shop": shop, "components": entries}
    pc.merge_preview({"components": []}, package)
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--shop", required=True)
    args = parser.parse_args()
    if any(path.resolve().is_relative_to(ROOT) for path in (args.folder, args.output)):
        parser.error("Use private source and output paths outside this repository.")
    package = assemble(args.folder, args.shop)
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as target:
        json.dump(package, target, indent=2, ensure_ascii=False)
    if json.loads(args.output.read_text(encoding="utf-8")) != package:
        raise ValueError("Readback failed.")
    print(len(package["components"]), "components,", sum(len(c["variations"]) for c in package["components"]), "varieties")


if __name__ == "__main__":
    main()
