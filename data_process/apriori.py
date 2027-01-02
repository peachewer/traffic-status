# -*- coding: utf-8 -*-
from pathlib import Path

import pandas as pd
from mlxtend.frequent_patterns import apriori, association_rules

MIN_SUPPORT = 0.05
MIN_CONFIDENCE = 0.5
MAX_LEN = 2

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "output"
RESULT_DIR = ROOT / "result"


def load_basket(path):
    """Read each CSV row as one transaction and convert it to a boolean table."""
    frame = pd.read_csv(
        path,
        header=None,
        dtype=str,
        encoding="utf-8",
        keep_default_na=False,
    )
    transactions = [
        {item.strip() for item in row if item.strip()}
        for row in frame.iloc[:, 1:].to_numpy()
    ]
    items = sorted(set().union(*transactions)) if transactions else []

    basket = pd.DataFrame(False, index=range(len(transactions)), columns=items)
    for row_number, transaction in enumerate(transactions):
        if transaction:
            basket.loc[row_number, list(transaction)] = True
    return basket.astype(bool)


def itemset_to_text(itemset):
    return " + ".join(sorted(itemset))


def main():
    files = sorted(OUTPUT_DIR.glob("*.csv"))
    if not files:
        print("output 中没有 CSV 文件")
        return

    RESULT_DIR.mkdir(parents=True, exist_ok=True)

    for path in files:
        basket = load_basket(path)
        if basket.empty or not len(basket.columns):
            continue

        frequent_itemsets = apriori(
            basket,
            min_support=MIN_SUPPORT,
            use_colnames=True,
            max_len=MAX_LEN,
        )
        if frequent_itemsets.empty:
            continue

        # 不筛选或删除 association_rules 返回的指标列，完整写入结果文件。
        rules = association_rules(
            frequent_itemsets,
            metric="confidence",
            min_threshold=MIN_CONFIDENCE,
        )
        if not rules.empty:
            rules = rules.sort_values(
                ["lift", "confidence", "support"],
                ascending=False,
            )

        frequent_output = frequent_itemsets.sort_values(
            "support", ascending=False
        ).copy()
        frequent_output["itemsets"] = frequent_output["itemsets"].map(
            itemset_to_text
        )
        frequent_output.to_csv(
            RESULT_DIR / f"{path.stem}_频繁项集.csv",
            index=False,
            encoding="utf-8-sig",
        )

        rules_output = rules.copy()
        if not rules_output.empty:
            rules_output["antecedents"] = rules_output["antecedents"].map(
                itemset_to_text
            )
            rules_output["consequents"] = rules_output["consequents"].map(
                itemset_to_text
            )
        rules_output.to_csv(
            RESULT_DIR / f"{path.stem}_关联规则.csv",
            index=False,
            encoding="utf-8-sig",
        )


if __name__ == "__main__":
    main()
