"""运行 data_process.py 后执行本脚本。依赖 pandas 和 mlxtend 0.23.4。"""
import pandas as pd
from mlxtend.frequent_patterns import apriori, association_rules

if __package__:
    from .data_process import OUTPUT_DIR, ROOT, STEP, TIME_INTERVAL
else:
    from data_process import OUTPUT_DIR, ROOT, STEP, TIME_INTERVAL

RESULT_DIR = ROOT / "result"
CURRENT_MIN_SUPPORT = 0.05
CURRENT_MIN_CONFIDENCE = 0.5
TEMPORAL_MIN_COUNT = 2
TEMPORAL_MIN_CONFIDENCE = 0.6
MIN_VALID_COUNT = 5
MAX_LEN = 2


def load_table(name):
    return pd.read_csv(OUTPUT_DIR / f"{name}.csv", index_col="time",
                       parse_dates=["time"], encoding="utf-8-sig")


def run_apriori(basket, min_support, min_confidence):
    # 保留空事务作为支持度分母。先按单项支持度剪枝，减少候选列。
    basket = basket.astype(bool)
    basket = basket.loc[:, basket.mean() >= min_support]
    if basket.empty or min_support > 1:
        items = pd.DataFrame(columns=["support", "itemsets"])
    else:
        items = apriori(basket, min_support=min_support, use_colnames=True, max_len=MAX_LEN)

    if items.empty:
        rules = pd.DataFrame(columns=[
            "antecedents", "consequents", "antecedent support", "consequent support",
            "support", "confidence", "lift", "representativity", "leverage",
            "conviction", "zhangs_metric", "jaccard", "certainty", "kulczynski",
        ])
    else:
        rules = association_rules(items, metric="confidence", min_threshold=min_confidence)
    for col in ["antecedents", "consequents"]:
        rules[col] = rules[col].map(lambda roads: next(iter(roads)))
    items["itemsets"] = items["itemsets"].map(lambda roads: " + ".join(sorted(roads)))
    return items.sort_values("support", ascending=False), rules


def mine_current_rules(current):
    items, rules = run_apriori(current, CURRENT_MIN_SUPPORT, CURRENT_MIN_CONFIDENCE)
    return items, rules.sort_values(["lift", "confidence", "support"], ascending=False)


def calculate_temporal_metrics(rules, status, temporal):
    """仅在 A 可判断起始、B 有机会且可观测转堵的窗口中计算条件概率。"""
    metrics, details = [], []
    times = temporal.index
    for source, target in zip(rules.source_road, rules.target_road):
        a, b = status[source], status[target]
        # 在完整时间轴取相邻观测，不能在过滤后的事务表上再次移位。
        eligible = (
            a.reindex(times - STEP).eq(1).fillna(False).to_numpy(dtype=bool)
            & a.loc[times].notna().to_numpy()
            & b.loc[times].eq(1).fillna(False).to_numpy(dtype=bool)
            & b.reindex(times + STEP).notna().to_numpy()
        )
        valid = eligible & temporal["T0_" + source].to_numpy()
        new_b = temporal["T1_" + target].to_numpy()
        hits = times[valid & new_b]
        count = int(valid.sum())
        confidence = len(hits) / count if count else float("nan")
        baseline = new_b[eligible].mean() if eligible.any() else float("nan")
        metrics.append([
            len(hits), count, confidence, baseline,
            confidence / baseline if baseline > 0 else float("nan"),
            hits.normalize().nunique(), TIME_INTERVAL,
        ])
        details.extend((source, target, t, t + STEP) for t in hits)

    scores = pd.DataFrame(metrics, columns=[
        "match_count", "valid_count", "temporal_confidence", "baseline_probability",
        "temporal_lift", "active_days", "time_lag",
    ])
    details = pd.DataFrame(details, columns=[
        "source_road", "target_road", "source_time", "target_time",
    ])
    return pd.concat([rules.reset_index(drop=True), scores], axis=1), details


def mine_temporal_rules(temporal, status):
    temporal = temporal.astype(bool)
    # 原生 confidence 的分母包含 B 已堵或缺报的时刻，暂不按它过滤。
    min_support = TEMPORAL_MIN_COUNT / max(len(temporal), 1)
    items, rules = run_apriori(temporal, min_support, 0.0)
    forward = rules.antecedents.map(lambda x: x.startswith("T0_")) & (
        rules.consequents.map(lambda x: x.startswith("T1_"))
    )
    rules = rules.loc[forward].copy()
    rules["source_road"] = rules.antecedents.map(lambda x: x[3:])
    rules["target_road"] = rules.consequents.map(lambda x: x[3:])
    rules = rules.loc[rules.source_road != rules.target_road]
    candidates, details = calculate_temporal_metrics(rules, status, temporal)
    candidates = candidates.sort_values(
        ["temporal_confidence", "match_count", "temporal_lift"], ascending=False
    )
    selected = candidates.loc[
        (candidates.match_count >= TEMPORAL_MIN_COUNT)
        & (candidates.valid_count >= MIN_VALID_COUNT)
        & (candidates.temporal_confidence >= TEMPORAL_MIN_CONFIDENCE)
    ]
    return items, candidates, selected, details.sort_values("source_time")


def main():
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    current_items, current_rules = mine_current_rules(load_table("同时拥堵事务表"))
    items, candidates, selected, details = mine_temporal_rules(
        load_table("前后拥堵事务表"), load_table("道路状态表")
    )
    for name, frame in [
        ("同时拥堵频繁项集", current_items),
        ("同时拥堵关联规则", current_rules),
        ("前后拥堵频繁项集", items),
        ("前后拥堵候选规则", candidates),
        ("前后拥堵筛选规则", selected),
        ("前后拥堵命中明细", details),
    ]:
        frame.to_csv(RESULT_DIR / f"{name}.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
