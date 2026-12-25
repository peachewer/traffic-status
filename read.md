# 杭州路况数据采集 · 实现说明

> 范围：`hz-traffic` 仓库的数据采集链路全解析 —— 采集方式、调用的接口、现行逻辑、可扩展接口与已知风险。
> 依据：`hz-traffic/collect.py`、`hz-traffic/.github/workflows/collect.yml`、`hz-traffic/data/` 实测产物、`hz-traffic/logs/errors.log`，以及高德开放平台 Web 服务 API 官方文档。

---

## 一、一句话总览

GitHub Actions 每 15 分钟触发一次 → 运行 `python collect.py --once` → 用 **高德「交通态势查询」3 个接口**（矩形 / 圆形 / 指定线路）拉取杭州 4 个切片的路况 → 落盘为「区域级 + 路段级」两份按天 CSV → 自动 `git commit` 回仓库。

---

## 二、目录与产物

| 路径 | 作用 |
|---|---|
| `hz-traffic/collect.py` | 唯一采集脚本，仅用标准库（urllib + csv + json），无需 pip |
| `hz-traffic/.github/workflows/collect.yml` | 定时触发 + 提交数据 |
| `hz-traffic/data/tiles_YYYY-MM-DD.csv` | **区域级**：一行 = 一次区域查询的整体评价 |
| `hz-traffic/data/roads_YYYY-MM-DD.csv` | **路段级**：一行 = 一段路的一次观测 |
| `hz-traffic/data/_state.json` | 每个切片上次采集时间（用于间隔门控） |
| `hz-traffic/data/_usage_YYYY-MM-DD_{rect,circle,road}.txt` | 各接口当日累计调用数（配额护栏） |
| `hz-traffic/logs/errors.log` | 失败与超限记录 |

---

## 三、采集链路时序

```
GitHub Actions (cron: 7,22,37,52 * * * *)
        │  UTC 触发 → 北京时间 :15/:30/:45/:00 左右（含 3~15 分钟漂移）
        ▼
python collect.py --once
        │
        ├─ 读 AMAP_KEY（来自仓库 Secret，注入为环境变量）
        ├─ 读 data/_state.json  → 逐切片判断「距上次采集的分钟数」
        ├─ 读 data/_usage_今日_{kind}.txt → 当日配额护栏（>98 跳过）
        │
        ├─ GET restapi.amap.com/v3/traffic/status/{rectangle|circle|road}
        │     extensions=all、level=4、output=json，timeout=15s，失败重试 2 次（2s/4s 退避）
        │
        ├─ 解析 trafficinfo.evaluation（整体评价）+ trafficinfo.roads[]（路段明细）
        ├─ 跨切片按 lcodes 去重 → 组装 tile_rows / road_rows
        ├─ 追加写 tiles_今日.csv / roads_今日.csv（utf-8-sig，文件不存在才写表头）
        ├─ 累加 _usage_今日_*.txt、回写 _state.json
        ▼
git add -A data logs → 有变更则 commit（机器人身份）+ pull --rebase --autostash + push
```

---

## 四、调用的 API 接口（3 个，同属「交通态势查询」高级服务）

> 三者**独立计费、互不占用**，这是本方案能在一套 Key 下同时跑三路数据的根本原因。

### 1. 矩形区域交通态势

- URL：`https://restapi.amap.com/v3/traffic/status/rectangle`
- 关键参数：`key`、`level=4`、`rectangle=左下经,纬;右上经,纬`、`extensions=all`、`output=json`
- 约束：矩形对角线 ≤ 10 km
- 本仓库用法：`C01_城西`、`C02_中心` 两片，各 30 分钟一次

### 2. 圆形区域交通态势

- URL：`https://restapi.amap.com/v3/traffic/status/circle`
- 关键参数：`key`、`level=4`、`location=经,纬`、`radius=米`（≤5000）、`extensions=all`
- 本仓库用法：`C03_滨江`，中心 `120.19,30.21`、半径 4500 m，30 分钟一次

### 3. 指定线路交通态势

- URL：`https://restapi.amap.com/v3/traffic/status/road`
- 关键参数：`key`、`name=道路名`、`adcode=330100`（建议用 adcode 而非 city）、`level`、`extensions=all`
- 本仓库用法：`R01_天目山路`，15 分钟一次（粒度最细）

### `level` 道路等级（包含关系，值越大覆盖越广）

`1` 高速 / `2` 快速路·国道 / `3` 高速辅路 / `4` 主要道路 / `5` 一般道路 / `6` 无名道路

本仓库取 `4`：只保留主要及以上道路，避免无名小路淹没数据。

### 返回结构与字段映射

| 返回字段 | 落盘位置 | 含义 |
|---|---|---|
| `trafficinfo.evaluation.status` | `tiles.eval_status` | 区域整体等级 1畅通/2缓行/3拥堵/0未知 |
| `evaluation.description` | `tiles.eval_desc` | 文字描述，如「轻度拥堵」 |
| `evaluation.expedite/congested/blocked/unknown` | `tiles.*_pct` | 各状态路段占比（带 `%` 的字符串） |
| `trafficinfo.roads[]` 条数 | `tiles.n_roads` | 本次返回路段数 |
| `roads[].lcodes` | `roads.lcodes` | **路段主键**，带正负号，负值=反向 |
| `roads[].direction` | `roads.direction` | 「东向西」/「从 A 到 B」 |
| `roads[].name` | `roads.name` | 路名 |
| `roads[].status` | `roads.status_code/status_text` | 0未知 1畅通 2缓行 3拥堵 |
| `roads[].speed` | `roads.speed_kmh` | 当前速度 km/h |
| `roads[].angle` | `roads.angle` | 走向角度 |

> 实测样本（`data/roads_2026-11-26.csv`）：滨江圆形片区单次返回 131 段路，天目山路单次仅 2 段（线路接口只返回该路本身）。

---

## 五、现行逻辑逐条拆解

### 1. 切片配置（`collect.py` 中的 `TILES`）

| 切片 | 类型 | 范围 | 频率 |
|---|---|---|---|
| C01_城西 | rect | `120.10,30.24;120.15,30.28` | 30 min |
| C02_中心 | rect | `120.15,30.24;120.20,30.28` | 30 min |
| C03_滨江 | circle | `120.19,30.21` r=4500 | 30 min |
| R01_天目山路 | road | 天目山路 @330100 | 15 min |

### 2. 间隔门控（漂移容忍）

不用「当前分钟是否为整刻」判断，而是 `now - state[tile_id] < every * 0.6` 则跳过。

- 30 min 切片 → 阈值 18 min；15 min 切片 → 阈值 9 min。
- 目的：Actions 定时普遍延迟 3~15 分钟，按整刻判断会整轮空跑。

### 3. 配额护栏（双保险）

- **接口级日账本**：`_usage_{day}_{kind}.txt` 记录当日真实调用次数，`used + 1 > 98` 即跳过（留 2 次余量）。
- **超限熔断**：返回 `infocode=10044` 或 `info` 含 `OVER_LIMIT` 时，把该 `kind` 加入进程内 `EXHAUSTED`，本轮不再重试该接口。
  - `logs/errors.log` 中 `USER_DAILY_QUERY_OVER_LIMIT code=10044` 就是这条路径的实测证据。

### 4. 每日配额账本

| 接口 | 每日轮次 | 日调用 | 上限 | 余量 |
|---|---|---|---|---|
| rectangle | 2 片 × 48 | 96 | 100 | 4 |
| circle | 1 片 × 48 | 48 | 100 | 52 |
| road | 1 条 × 96 | 96 | 100 | 4 |
| **合计** | — | **240** | 300 | — |

### 5. 请求与容错

- `urllib.request` + `User-Agent: hz-traffic-research/1.0`，`timeout=15s`。
- 失败重试 2 次，退避 `2s / 4s`；`status != "1"` 记日志后按重试策略处理。
- 每次 `fetch` 成功后 `time.sleep(0.4)` 控速，规避 QPS 限制（`10004/10021` 类错误）。

### 6. 去重与落盘

- **跨切片去重**：以 `lcodes` 为键，`seen` 集合全局去重，**先到先得**；`lcodes` 为空的路段直接丢弃。
- CSV 追加写，`utf-8-sig`（Excel 友好），文件首次创建才写表头。
- 时间戳统一 `UTC+8` 硬编码，与 runner 时区无关。

### 7. 提交

- `concurrency.group=hz-traffic-collect` + `cancel-in-progress=false`：上一轮没跑完就排队，避免并发抢配额。
- `if: always()` 提交，`git diff --staged --quiet` 无变更则跳过提交。
- `timeout-minutes: 10`，`permissions: contents: write`。

---

## 六、还有哪些可调用的接口

### A. 同族「交通态势」——已用尽 3 个，另有 1 个可补

| 接口 | 说明 | 对本项目的价值 |
|---|---|---|
| 交通事件查询 | 返回事故 / 施工 / 管制等事件（高级服务，路径以官方「交通事件」文档为准） | **高**：可与拥堵数据做因果关联，是当前数据最大缺口 |

### B. 基础服务（个人认证约 5000 次/日，与交通态势分开计费）

| 接口 | URL | 用途 | 价值 |
|---|---|---|---|
| 驾车路径规划 2.0 | `/v5/direction/driving` | 起终点路径 + 耗时 + 路况分段 | 高：可算「两点间实际通行时间」 |
| 未来路径规划 | 路径规划系列（传入出发时刻） | 指定出发时刻的预测路况 | 高：给预测模型做基线 / 标签 |
| 距离测量 | `/v3/distance` | 批量直线距离 | 中：辅助清洗 |
| 地理编码 / 逆地理 | `/v3/geocode/geo`、`/v3/geocode/regeo` | 地址↔坐标，附带周边 POI/AOI | 中：给 `lcodes` 补行政区 / 商圈标签 |
| 行政区域查询 | `/v3/config/district` | 行政区划与边界 | 中：切片边界 / 聚合口径 |
| 天气查询 | `/v3/weather/weatherInfo` | 实况 + 预报 | **高**：路况的强解释变量 |
| 静态地图 | `/v3/staticmap` | 出图 | 低：可视化 |
| IP 定位 | `/v3/ip` | IP → 城市 | 低 |
| 坐标转换 | `/v3/assistant/coordinate/convert` | GPS / 百度 → 高德 | 中：接入外部轨迹时必需 |
| 轨迹纠偏 | `/v4/grasp` | 轨迹吸附到路网 | 中：有 GPS 数据时用 |
| 输入提示 | `/v3/assistant/inputtips` | 关键词联想 | 低 |
| POI 搜索 | `/v3/place/text`、`/v5/place/text` | 关键字 / 周边 / 多边形检索 | 中（**个人认证仅 100 次/日**，慎用） |

### C. 关键限制

- 交通态势**只支持指定城市**（杭州在支持列表内），换城市前必须先查支持列表。
- 交通态势属**高级服务**，需在控制台开通 / 商务申请，配额按接口单独计。
- 错误码速查：`10003` 日配额超限、`10004` 分钟级过频、`10009` Key 平台不匹配（用 JS Key 调 Web 服务）、`10044` 高级服务日配额超限。

---

## 七、已知问题与风险（建议优先处理）

1. **配额计数失真**：`fetch` 内部重试会发出多次真实 HTTP 请求，但 `stats[kind] += 1` 只记 1 次 → 账本低估消耗。`errors.log` 里已出现 `10044`，说明护栏并非绝对安全。建议把计数下沉到每次真实请求。
2. **跨切片去重导致归属漂移**：`lcodes` 全局去重、先到先得，同一路段在不同轮次可能被归到不同 `tile_id`，按切片聚合分析会失真。建议主键改为 `(ts, tile_id, lcodes)`，或额外保留 `tile_id` 多值列。
3. **无原始响应留存**：只落盘了挑选出的字段，`trafficinfo` 里其余内容不可回溯。建议按轮次存原始 JSON（gzip），便于二次挖掘。
4. **落盘不幂等**：同日重跑会追加重复行，无去重 / 覆盖机制。
5. **状态码映射不全**：`STATUS_MAP` 只覆盖 0~3；若上游返回 4（严重拥堵）会落成空字符串，建议补齐并核对文档。
6. **Actions 空转**：cron 固定 4 次/小时，但 30 min 切片有近一半轮次会被门控跳过，仍消耗 Actions 运行时长。可改为「cron 每 30 分钟 + 脚本内 15 分钟自旋」或拆成两个 workflow。
7. **`--loop` 模式未被使用**：`main()` 的常驻循环按 epoch 15 分钟对齐，逻辑可用但与 Actions 方案重复，属于冗余代码。
8. **城市 / 配额前置校验缺失**：没有对 `adcode`、城市支持范围、Key 类型做启动自检，错误只能等接口返回。

---

## 八、快速自查

```powershell
# 本地跑一轮（Windows PowerShell）
$env:AMAP_KEY="你的Key"; python collect.py --once

# 看当天采集量与配额消耗
type data\tiles_2026-11-26.csv
type data\_usage_2026-11-26_rect.txt

# 看失败 / 超限记录
type logs\errors.log

# 手工触发一次 Actions
# 仓库 → Actions → 杭州路况采集 → Run workflow
```
