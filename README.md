# Block Fixing API — 交割定盘价服务

单标的、离线运行的 FastAPI 服务：登记三路（A/B/C）整数报价，按合成区块确定
预言机定盘价，并给交割员返回可复核的回执。

## 语义

**报价有效期**：每条报价从 `start_block` 生效，在「自身 `end_block`」或「同源下一次
报价的 `start_block`」二者中先到者停止。区间均为左闭右开 `[start, end)`。

**定盘窗口**：`[start_block, end_block)`，含起块、不含止块。定盘区间内逐块取
**有效报价的中位价**：三路取中位，两路取平均，少于两路即断档。

**精确均价**：按块等权，结果以精确有理数计算：

- `arithmetic_mean`：可终止小数直接输出（如 `"150.5"`），否则输出 `"分子/分母"`；
- `mean_numerator` / `mean_denominator`：均价的精确分数，始终给出；
- `total_numerator` / `total_denominator`：窗口内逐块中位价之和的精确分数。

**幂等**：同一器械同一窗口重送定盘请求，返回原 `fix_id` / `receipt_id`，
`idempotent_replay=true`，不新增记录。

**更正 / 补报**（`POST /v1/fix/{instrument}/quotes`，按 `(source, start_block)` 覆盖写）：

- 若会改变任一已定盘窗口内任一块的中位价，或使该窗口出现断档 → 整笔拒绝，
  `status=rejected`，`first_rejected_block` 为首个受影响块，存储的报价保持不变；
- 否则整笔接受。

**定盘请求内联报价**：`POST /v1/fix` 可携带报价，报价 upsert 与定盘在同一事务中；
任一校验失败（断档或冲击既有定盘）则整笔回滚，本请求的报价不会落库。
定盘因断档被拒时返回 `first_gap_block`；因冲击既有定盘被拒时返回
`first_rejected_block`。两种拒绝都不落库本请求的报价。

**并发**：两类写操作都先 `BEGIN IMMEDIATE` 取得 SQLite 写锁再读状态，因此并发
定盘与报价更新被串行化，结果等价于某个依次执行顺序。

**大区间**：全部计算基于「有效报价分段」，段数只随报价条数增长，与区块跨度无关。
十亿级甚至更大区间（上限为 SQLite 64 位整数 9223372036854775807）与单块区间耗时相同。

## 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查 |
| POST | `/v1/fix` | 定盘（可内联报价），或重送取原回执 |
| GET | `/v1/fix/receipt/{fix_id}` | 按定盘号取回执 |
| POST | `/v1/fix/{instrument}/quotes` | 补报 / 更正报价（按 source+起始块覆盖） |
| GET | `/v1/fix/{instrument}/quotes` | 查看已存报价 |

交互式文档：<http://localhost:8000/docs>

## 启动

```bash
docker compose up --build -d
curl -sS http://localhost:8000/healthz
bash demo/demo.sh          # 可直接发送的演示请求
```

数据保存在 Compose 命名卷 `fixing-data` 内的 SQLite（`/data/fixing.db`）。

## 本地开发 / 测试

```bash
python3 -m pip install -r requirements.txt pytest httpx
python3 -m pytest -q
FIXING_DB_PATH=/tmp/fixing.db uvicorn app.main:app --port 8000
```

## 请求示例

定盘（两路，块 100..200，A=10、B=20）：

```bash
curl -sS -X POST http://localhost:8000/v1/fix \
  -H 'Content-Type: application/json' -d '{
    "instrument": "ES-FUT",
    "start_block": 100,
    "end_block": 200,
    "quotes": [
      {"source": "A", "price": 10, "start_block": 100, "end_block": 200},
      {"source": "B", "price": 20, "start_block": 100, "end_block": 200}
    ]
  }'
```

更正（同源同起始块，覆盖原价）：

```bash
curl -sS -X POST http://localhost:8000/v1/fix/ES-FUT/quotes \
  -H 'Content-Type: application/json' -d '{
    "instrument": "ES-FUT",
    "quotes": [
      {"source": "B", "price": 25, "start_block": 100, "end_block": 200}
    ]
  }'
```

## 设计取舍

- 「首段无两路即断档」：定盘窗口内只要存在少于两路有效报价的块即拒绝，返回该段起点。
- 更正校验以「定盘时价格快照」为基准逐段重算，只比较中位价与断档，不回落价本身；
  例如延长某路报价有效期、或调整不影响中位价的三路之一，都会被接受。
- 校验以「该窗口定盘时点」的存量为基准：只要改动不波及任何已定盘窗口，报价可随时
  补报或更正，包括为未来窗口提前建仓。
- 空 `quotes` 的定盘请求表示「仅用已存报价定盘」。
