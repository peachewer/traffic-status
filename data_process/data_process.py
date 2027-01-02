# -*- coding: utf-8 -*-
from collections import defaultdict
from pathlib import Path
import csv

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = ROOT / "hz-traffic"
OUTPUT_DIR = ROOT / "output"
COLUMNS = ["time", "direction", "name", "status_code"]
STATUS_GROUPS = {
    "拥堵事务表.csv": { "2","3", "4"},
    "畅通事务表.csv": {"1"},
}


def load_data():
    frames = [
        pd.read_csv(
            path,
            usecols=COLUMNS,
            dtype=str,
            encoding="utf-8-sig",
            keep_default_na=False,
        )
        for path in sorted(INPUT_DIR.rglob("*.csv"))
    ]
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    return pd.concat(frames, ignore_index=True)


def write_transactions(data, filename, status_codes):
    grouped = defaultdict(list)
    for time, direction, name, status in data.itertuples(index=False, name=None):
        direction = direction.strip()
        name = name.strip()
        if status.strip() not in status_codes or not direction or not name:
            continue
        grouped[time.strip()].append(f"{direction}｜{name}")

    rows = [
        (time, list(dict.fromkeys(features)))
        for time, features in sorted(grouped.items())
    ]
    width = max((len(features) for _, features in rows), default=0)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUTPUT_DIR / filename).open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        for time, features in rows:
            writer.writerow([time, *features, *([""] * (width - len(features)))])


def main():
    data = load_data()
    for filename, status_codes in STATUS_GROUPS.items():
        write_transactions(data, filename, status_codes)


if __name__ == "__main__":
    main()
