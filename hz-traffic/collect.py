#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
杭州滨江双圆实时路况采集（高德交通态势 · 圆形区域）

仅使用 Python 标准库。正式运行时分别使用 AMAP_KEY1、AMAP_KEY2 查询两个圆，
按北京时间整刻写入 data/滨江_YYYY-MM-DD.csv。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


URL_CIRCLE = "https://restapi.amap.com/v3/traffic/status/circle"
LEVEL = 4
TZ = timezone(timedelta(hours=8))

# GitHub cron 为 7,22,37,52 分触发，比目标整刻提前约 8 分钟。
# 加上这段提前量后向下取整，可把正常执行及 14 分钟内的延迟归回预定整刻。
INTERVAL_MINUTES = 15
SCHEDULE_LEAD_MINUTES = 8
TARGET_WINDOW_START_MINUTES = 0
TARGET_WINDOW_END_MINUTES = 23 * 60 + 45

MAX_CALLS_PER_KEY_PER_DAY = 100
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT_SECONDS = 15

# 请在启用正式采集前填写两个圆。location 为“经度,纬度”，radius 单位为米。
# 明文 Key 调试（--key）只使用第一项，因此不会要求第二项已经填写。
CIRCLES = [
    {
        "label": "第一个圆",
        "location": "120.170729,30.274322",
        "radius": "4999",
        "key_env": "AMAP_KEY1",
    },
    {
        "label": "第二个圆",
        "location": "120.188361,30.172986",
        "radius": "4999",
        "key_env": "AMAP_KEY2",
    },
]

EXPECTED_HEADER = [
    "time",
    "direction",
    "name",
    "status_code",
    "status_text",
    "angle",
    "speed",
]
STATUS_MAP = {
    "0": "未知",
    "1": "畅通",
    "2": "缓行",
    "3": "拥堵",
    "4": "严重拥堵",
}
NON_RETRYABLE_INFOCODES = {"10001", "10002", "10003", "10007", "10009", "10044"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATE_PATH = os.path.join(DATA_DIR, "_state.json")
STATE_VERSION = 2


class ConfigError(ValueError):
    """本地配置或状态文件不可用。"""


def corrected_target(now: datetime) -> datetime:
    """把实际执行时刻纠偏为北京时间的目标 15 分钟整刻。"""
    local_now = now.astimezone(TZ) if now.tzinfo else now.replace(tzinfo=TZ)
    shifted = local_now + timedelta(minutes=SCHEDULE_LEAD_MINUTES)
    floored = shifted.replace(second=0, microsecond=0)
    return floored - timedelta(minutes=floored.minute % INTERVAL_MINUTES)


def in_daily_window(target: datetime) -> bool:
    """当天接受 00:00 到 23:45（含）之间的目标整刻。"""
    minute_of_day = target.hour * 60 + target.minute
    return TARGET_WINDOW_START_MINUTES <= minute_of_day <= TARGET_WINDOW_END_MINUTES


def to_text(value: Any) -> str:
    return "" if value is None else str(value)


def redact(value: str, secrets: list[str]) -> str:
    result = value
    for secret in secrets:
        if secret:
            result = result.replace(secret, "***")
    return result


def redact_payload(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redact_payload(item, secrets) for item in value]
    if isinstance(value, dict):
        return {
            redact(to_text(key), secrets): redact_payload(item, secrets)
            for key, item in value.items()
        }
    return value


def validate_circle(circle: dict[str, Any]) -> tuple[str, int]:
    label = to_text(circle.get("label")) or "圆形区域"
    location = to_text(circle.get("location")).strip()
    radius_text = to_text(circle.get("radius")).strip()

    if not location:
        raise ConfigError(f"{label}的 location 尚未填写")
    if not radius_text:
        raise ConfigError(f"{label}的 radius 尚未填写")

    parts = [part.strip() for part in location.split(",")]
    if len(parts) != 2:
        raise ConfigError(f"{label}的 location 必须是“经度,纬度”")
    try:
        longitude, latitude = float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise ConfigError(f"{label}的 location 包含非数字坐标") from exc
    if not (-180.0 <= longitude <= 180.0 and -90.0 <= latitude <= 90.0):
        raise ConfigError(f"{label}的经纬度超出有效范围")

    try:
        radius = int(radius_text)
    except ValueError as exc:
        raise ConfigError(f"{label}的 radius 必须是整数米") from exc
    if not 1 <= radius <= 4999:
        raise ConfigError(f"{label}的 radius 必须在 1 到 4999 米之间")

    return location, radius


def build_params(location: str, radius: int, key: str) -> dict[str, str]:
    return {
        "key": key,
        "level": str(LEVEL),
        "location": location,
        "radius": str(radius),
        "extensions": "all",
        "output": "json",
    }


def request_circle_once(
    location: str,
    radius: int,
    key: str,
) -> tuple[bool, dict[str, Any] | None, str]:
    """发起一次真实请求；不返回或打印包含 Key 的请求地址。"""
    params = build_params(location, radius, key)
    url = URL_CIRCLE + "?" + urllib.parse.urlencode(params, safe=",")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "hz-traffic-research/2.0"},
    )

    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        message = f"HTTP {exc.code}: {detail or exc.reason}"
        return False, None, redact(message, [key])
    except Exception as exc:
        message = f"请求异常 {type(exc).__name__}: {exc}"
        return False, None, redact(message, [key])

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return False, None, redact(f"响应不是有效 JSON: {raw}", [key])

    if not isinstance(payload, dict):
        return False, None, "响应 JSON 顶层不是对象"

    if str(payload.get("status")) == "1":
        info = payload.get("trafficinfo")
        if not isinstance(info, dict):
            info = {}
        return True, info, ""

    infocode = to_text(payload.get("infocode"))
    info_text = to_text(payload.get("info")) or "未知错误"
    return False, payload, redact(f"API 错误 info={info_text}, infocode={infocode}", [key])


def log_error(message: str) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, "errors.log")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{datetime.now(TZ):%Y-%m-%d %H:%M:%S}\t{message}\n")


def new_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "usage": {},
        "completed": {},
    }


def load_state() -> dict[str, Any]:
    if not os.path.exists(STATE_PATH):
        return new_state()
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    except Exception as exc:
        raise ConfigError(f"无法读取状态文件 {STATE_PATH}: {exc}") from exc

    # 旧版采集器的状态只含切片时间，直接按全新状态开始，不复用旧计数。
    if not isinstance(loaded, dict) or loaded.get("version") != STATE_VERSION:
        return new_state()
    if not isinstance(loaded.get("usage"), dict) or not isinstance(loaded.get("completed"), dict):
        raise ConfigError(f"状态文件 {STATE_PATH} 格式错误")
    return loaded


def save_state(state: dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    temp_path = STATE_PATH + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temp_path, STATE_PATH)


def consume_call_budget(
    state: dict[str, Any],
    quota_day: str,
    key_label: str,
) -> bool:
    day_usage = state["usage"].setdefault(quota_day, {})
    used = int(day_usage.get(key_label, 0))
    if used >= MAX_CALLS_PER_KEY_PER_DAY:
        return False
    day_usage[key_label] = used + 1
    # 先记账，再发请求，进程中途退出时也不会漏掉已经消耗的配额。
    save_state(state)
    return True


def fetch_with_retry(
    circle: dict[str, Any],
    location: str,
    radius: int,
    key: str,
    state: dict[str, Any],
    quota_day: str,
    before_attempt: Callable[[], bool],
) -> tuple[dict[str, Any] | None, str]:
    key_label = to_text(circle.get("key_env"))
    label = to_text(circle.get("label"))
    last_error = "未知错误"

    for attempt in range(1, MAX_ATTEMPTS + 1):
        if not before_attempt():
            return None, f"{label}调用额度已用尽（每 Key 每日最多 {MAX_CALLS_PER_KEY_PER_DAY} 次）"

        success, payload, error = request_circle_once(location, radius, key)
        if success:
            return payload, ""
        last_error = error
        infocode = ""
        if isinstance(payload, dict):
            infocode = to_text(payload.get("infocode"))
        if infocode in NON_RETRYABLE_INFOCODES or attempt == MAX_ATTEMPTS:
            break
        time.sleep(attempt)

    return None, f"{label}请求失败（{key_label}）：{last_error}"


def csv_path_for(target: datetime) -> str:
    return os.path.join(DATA_DIR, f"滨江_{target:%Y-%m-%d}.csv")


def validate_csv_header(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
    if header != EXPECTED_HEADER:
        raise ConfigError(f"已有文件表头不符合要求，拒绝追加: {path}")


def csv_contains_target(path: str, target_text: str) -> bool:
    if not os.path.exists(path):
        return False
    validate_csv_header(path)
    with open(path, "r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        next(reader, None)
        for row in reader:
            if row and row[0] == target_text:
                return True
    return False


def write_csv(path: str, rows: list[list[str]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    exists = os.path.exists(path)
    if exists:
        validate_csv_header(path)
    else:
        mode = "w"
        encoding = "utf-8-sig"
        with open(path, mode, newline="", encoding=encoding) as handle:
            writer = csv.writer(handle)
            writer.writerow(EXPECTED_HEADER)
            if rows:
                writer.writerows(rows)
        return

    if not rows:
        return
    # 追加时使用普通 UTF-8，避免在文件中间重复写入 BOM。
    with open(path, "a", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(rows)


def normalized_rows(
    infos: list[dict[str, Any]],
    target_text: str,
) -> list[list[str]]:
    rows: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    for info in infos:
        roads = info.get("roads") or []
        if not isinstance(roads, list):
            continue
        for road in roads:
            if not isinstance(road, dict):
                continue

            direction = to_text(road.get("direction"))
            name = to_text(road.get("name"))
            status_code = to_text(road.get("status"))
            if status_code == "0":
                continue
            status_text = STATUS_MAP.get(status_code, "")
            angle = to_text(road.get("angle"))
            speed = to_text(road.get("speed"))
            lcodes = to_text(road.get("lcodes"))

            if lcodes:
                identity = ("lcodes", lcodes, direction)
            else:
                identity = ("fields", name, direction, status_code, angle)
            if identity in seen:
                continue
            seen.add(identity)

            rows.append([
                target_text,
                direction,
                name,
                status_code,
                status_text,
                angle,
                speed,
            ])

    return rows


def validate_formal_environment(
    circles: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], str, int, str]], dict[str, str]]:
    validated: list[tuple[dict[str, Any], str, int, str]] = []
    keys: dict[str, str] = {}
    for circle in circles:
        location, radius = validate_circle(circle)
        key_label = to_text(circle.get("key_env"))
        key = os.environ.get(key_label, "").strip()
        if not key:
            raise ConfigError(f"未设置环境变量 {key_label}")
        validated.append((circle, location, radius, key))
        keys[key_label] = key
    return validated, keys


def run_formal_collection() -> int:
    now = datetime.now(TZ)
    target = corrected_target(now)
    target_text = target.strftime("%Y-%m-%d %H:%M")

    if not in_daily_window(target):
        print(f"[{now:%Y-%m-%d %H:%M:%S}] 目标整刻 {target_text} 不在 00:00-23:45 内，跳过")
        return 0

    state = load_state()
    if state["completed"].get(target_text):
        print(f"目标整刻 {target_text} 已采集，跳过")
        return 0

    path = csv_path_for(target)
    if csv_contains_target(path, target_text):
        state["completed"][target_text] = True
        save_state(state)
        print(f"目标整刻 {target_text} 已存在于 {path}，仅补齐状态")
        return 0

    try:
        validated_circles, _ = validate_formal_environment(CIRCLES)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    quota_day = now.strftime("%Y-%m-%d")
    infos: list[dict[str, Any]] = []
    errors: list[str] = []

    for circle, location, radius, key in validated_circles:
        key_label = to_text(circle.get("key_env"))
        info, error = fetch_with_retry(
            circle=circle,
            location=location,
            radius=radius,
            key=key,
            state=state,
            quota_day=quota_day,
            before_attempt=lambda label=key_label: consume_call_budget(
                state, quota_day, label
            ),
        )
        if error:
            errors.append(error)
        elif info is not None:
            infos.append(info)

    if errors:
        message = f"{target_text} 本轮未写入：" + "；".join(errors)
        log_error(message)
        print(message, file=sys.stderr)
        return 1

    try:
        rows = normalized_rows(infos, target_text)
        write_csv(path, rows)
        state["completed"][target_text] = True
        save_state(state)
    except Exception as exc:
        message = f"{target_text} 写入失败：{exc}"
        log_error(message)
        print(message, file=sys.stderr)
        return 1

    print(f"{target_text} 采集完成：{len(rows)} 行，写入 {path}")
    return 0


def run_debug(circle: dict[str, Any], key: str) -> int:
    """只查询第一个圆，不读写正式状态、CSV 或错误日志。"""
    try:
        location, radius = validate_circle(circle)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    success, payload, error = request_circle_once(location, radius, key)
    clean_payload = redact_payload(payload, [key]) if payload is not None else None

    if clean_payload is not None:
        print(json.dumps(clean_payload, ensure_ascii=False, indent=2))

    if success:
        print("调试请求成功")
        return 0

    print(redact(error, [key]), file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="杭州滨江双圆路况采集")
    parser.add_argument(
        "--once",
        action="store_true",
        help="执行一次采集",
    )
    parser.add_argument(
        "--key",
        metavar="APIKEY",
        help="调试模式：使用该明文 Key 只查询第一个圆，不写正式数据",
    )
    args = parser.parse_args(argv)

    if not args.once:
        parser.error("当前只支持 --once 模式")

    if args.key is not None:
        key = args.key.strip()
        if not key:
            parser.error("--key 不能为空")
        return run_debug(CIRCLES[0], key)

    return run_formal_collection()


if __name__ == "__main__":
    raise SystemExit(main())
