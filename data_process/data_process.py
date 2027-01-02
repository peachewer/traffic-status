"""将路况记录转换为同时拥堵事务和相邻两刻的新增拥堵事务。"""
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = ROOT / "hz-traffic"
OUTPUT_DIR = ROOT / "output"
TIME_INTERVAL = 15
STEP = pd.Timedelta(minutes=TIME_INTERVAL)
COLUMNS = ["time", "direction", "name", "status_code"]


def load_data():
    paths = sorted(INPUT_DIR.rglob("*.csv"))
    if not paths:
        raise FileNotFoundError(f"{INPUT_DIR} 中没有 CSV 文件")
    return pd.concat(
        [pd.read_csv(path, usecols=COLUMNS, dtype=str, encoding="utf-8-sig",
                     keep_default_na=False) for path in paths],
        ignore_index=True,
    )


def build_status_table(data):
    """保留原始状态码。缺失采样、未知状态、同刻冲突记录均视作未知。"""
    data = data[COLUMNS].copy()
    for col in COLUMNS:
        data[col] = data[col].str.strip()
    data = data.loc[data.direction.ne("") & data.name.ne("")].copy()
    if data.empty:
        raise ValueError("没有有效路段")
    data["time"] = pd.to_datetime(data["time"], errors="raise")
    if not data.time.eq(data.time.dt.floor(STEP)).all():
        raise ValueError("存在空时间或未对齐采样刻度的时间")
    data["road"] = data.direction + "｜" + data.name
    codes = data.status_code
    data["status_code"] = codes.where(codes.isin(["1", "2", "3", "4"])).astype("Int8")
    grouped = data.groupby(["time", "road"])["status_code"]
    status = grouped.first().where(grouped.nunique(dropna=False).eq(1)).unstack()
    return status.sort_index().asfreq(STEP)


def build_current_transactions(status):
    # 仅保留实际采样时刻，包括没有任何拥堵的时刻。
    observed = status.loc[status.notna().any(axis=1)]
    return observed.ge(2).fillna(False).astype(bool)


def build_temporal_transactions(status):
    free = status.eq(1).fillna(False).astype(bool)
    congested = status.ge(2).fillna(False).astype(bool)
    onset = free.shift(1, fill_value=False) & congested

    # 只在完整的 t-1、t、t+1 上配对，先移位再过滤，避免越过中断。
    observed = status.notna().any(axis=1)
    complete = observed.shift(1, fill_value=False) & observed & observed.shift(-1, fill_value=False)
    temporal = pd.concat([
        onset.add_prefix("T0_"),
        onset.shift(-1, fill_value=False).add_prefix("T1_"),
    ], axis=1)
    return onset, temporal.loc[complete]


def main():
    status = build_status_table(load_data())
    current = build_current_transactions(status)
    onset, temporal = build_temporal_transactions(status)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    status.to_csv(OUTPUT_DIR / "道路状态表.csv", encoding="utf-8-sig")
    for name, table in [
        ("同时拥堵事务表", current),
        ("拥堵起始事件表", onset),
        ("前后拥堵事务表", temporal),
    ]:
        table.astype("uint8").to_csv(OUTPUT_DIR / f"{name}.csv", encoding="utf-8-sig")


if __name__ == "__main__":
    main()
