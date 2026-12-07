# Pointwise 社区无图投影排练服务 — HTTP API 说明

- 基础地址（`start` 默认）：`http://127.0.0.1:8765`
- 协议：HTTP/1.1，请求与响应均为 `application/json; charset=utf-8`
- 坐标约定：所有格坐标为 `[row, col]`，**0 基**，`row` 向下增大、`col` 向右增大；场地图行列数均为 1..8。
- 数据：全部业务数据以 JSON 文件保存在 `--data-dir`（默认 `data/`），纯 Python 标准库，离线自包含，无外部依赖。
- 时间字段为 UTC ISO-8601 字符串。

## 1. 通用约定

### 成功响应

- 查询/登记类：`200`；创建类（建立排练、动作、批准、回放、回执、锁）：`201`。
- 响应体即业务对象或 `{"<collection>": [...]}` 包装。

### 错误响应

所有错误使用统一信封，并带合适的 HTTP 状态码：

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "stage map must be within 8x8 cells, got rows=12, cols=8",
    "details": { }
  }
}
```

| HTTP | code | 含义 |
|---|---|---|
| 400 | `INVALID_JSON` / `VALIDATION_ERROR` | 请求体不是 JSON、坐标/尺寸/枚举非法、参数越界 |
| 404 | `NOT_FOUND` | 场地、纸板、排练、批准、回放、锁或路由不存在 |
| 409 | `CONFLICT` | 重复建立、重复回执，或 `enforce_locks=true` 时改帘会破坏保护 |
| 422 | `BUSINESS_RULE_VIOLATION` | 业务规则拒绝（典型：动作存在中间阶段露出却申请批准），`details.unsafe_actions` 给出逐阶段违约 |
| 500 | `INTERNAL_ERROR` | 服务端异常（栈会打印到服务日志） |

> `verify.py` 在任何检查失败时以退出码 1 结束；非法输入在 HTTP 层稳定返回 4xx，脚本化校验据此判定。

## 2. 保护口径（系统自行选择并公布）

`GET /api/policy` 返回完整口径描述，核心为 **`pointwise-phase-cover-occlusion` v1.0.0（逐阶段全覆盖遮挡口径）**：

1. 场地登记 `visible`（观众可见区）与 `curtains`（帘位格集合）。某格在某阶段“露出”当且仅当：该格被纸板覆盖、属于 `visible`、且当前没有帘位。覆盖到 8×8 地图外是另一种硬违约 `outside_stage`。
2. 四分之一转按纸板的 `rotation_steps`（默认 4，即 0°/22.5°/45°/67.5°/90° 共 5 个阶段）采样；每个阶段把纸板各格的单位方形绕转轴旋转后，用多边形裁剪精确光栅化到网格，登记 `covered_cells`（绝对格）与 `relative_cells`（相对转轴格）。平移动作登记起点、半程、终点三阶段。
3. **动作安全 = 所有阶段全部通过**；终点停在安全格不能抵消中间阶段露出。
4. 批准一段动作时，系统计算所需遮挡格
   `R = ⋃(所有阶段的 covered_cells ∩ visible)`，即整段播放期间必须一直有帘的格子；批准默认同时为 R 建立 `source:"approval"` 的帘锁。
5. 每次调帘后，系统用批准包内冻结的逐阶段覆盖证书对所有相关批准重新裁决，公布：
   - `verdict:"continue"`：新帘位下所有已批准动作的全部阶段仍安全 → 可续练/断联播放，口径快照更新（帘位指纹变化）；
   - `verdict:"adjust_curtain"`：存在阶段会露出 → 响应给出 `required_curtains`（须恢复的帘格）、`lock_conflicts`（被破坏的锁）、每个批准的最长安全前缀 `safe_prefix_seqs` 与 `last_valid_pose`。
6. 回放回执在提交时按**当前帘位**复核；被阻断的动作记为 `status:"blocked"`，回放汇总的 `true_final_pose/last_valid_pose` 只沿连续有效回执推进。停在批准边界或被阻断点都不是完成（`completed:false`，`stop_reason` 明示）；修正帘位后可由该真实姿态发起新批准接续。

## 3. 端点明细

### 3.1 健康与目录

#### `GET /api/health`

```json
{ "ok": true, "service": "pointwise-community-projection-rehearsal",
  "policy_id": "pointwise-phase-cover-occlusion", "policy_version": "1.0.0",
  "time": "2026-12-07T02:08:14+00:00",
  "collections": { "venues": 0, "boards": 0, "rehearsals": 0,
                    "approvals": 0, "replays": 0, "locks": 0, "events": 0 } }
```

#### `GET /api/catalog`

返回 `version:1`、`max_grid:8`、`coordinate_convention`、`action_types`
（`up|down|left|right|turn_cw|turn_ccw`）、`move_deltas`、`default_rotation_steps:4`、
完整 `policy` 与全部端点清单。

#### `GET /api/policy`

返回第 2 节的口径对象（`policy_id/version/name/principle/stage_model/safe_action_rule/
required_shield_rule/curtain_change_decisions/offline_invariant`）。

#### `GET /api/policy/events`

返回 `{"events": [...]}`：所有“公布/登记”时间线，含 `venue_registered`、
`rehearsal_created`、`action_recorded`、`approval_granted`（内含完整
`protection_publication`）、`lock_added/lock_released`、`curtain_adjusted`
（内含裁决 `decision`）、`replay_created`、`replay_step_recorded`、
`replay_step_blocked`、`replay_closed`、`data_reset`。按时间升序。

#### `POST /api/admin/reset`

本地维护接口：清空全部业务集合（演示/验证用来获得可重复初始状态）。返回
`{"reset": true, "time": "..."}`。仅绑定本机使用。

---

### 3.2 场地图、帘位与可见区

#### `PUT /api/venues/{venue_id}` — 场务登记/重登记场地

请求：

```json
{
  "name": "社区广场 8x8（拒绝案例）",
  "rows": 8,
  "cols": 8,
  "visible": [[5, 2], [5, 3], [6, 2], [6, 3]],
  "curtains": [[0, 0], [0, 7]]
}
```

响应 `200`：规范化（去重、排序）后的场地对象：

```json
{ "id": "demo-venue-a", "name": "社区广场 8x8（拒绝案例）",
  "rows": 8, "cols": 8,
  "visible": [[5, 2], [5, 3], [6, 2], [6, 3]],
  "curtains": [[0, 0], [0, 7]],
  "created_at": "..." }
```

校验：`rows/cols` 为 1..8 整数；每个格坐标为两个整数且落在地图内，否则 400。

#### `GET /api/venues` / `GET /api/venues/{venue_id}`

列表包装 `{"venues": [...]}`；单取不存在返回 404。

#### `PUT /api/venues/{venue_id}/curtains` — 整体调整帘位

请求：

```json
{ "curtains": [[3, 1], [5, 2], [7, 1]], "reason": "例行调整", "enforce_locks": false }
```

响应 `200`：

```json
{
  "venue": { "id": "demo-venue-b", "curtains": [[3,1],[5,2],[7,1]], "...": "..." },
  "diff": { "added": [[7, 1]], "removed": [[0, 0]] },
  "decision": {
    "policy": { "policy_id": "pointwise-phase-cover-occlusion", "version": "1.0.0", "...": "..." },
    "curtain_fingerprint": "46e1b23fe045c83b",
    "verdict": "continue",
    "summary": "新帘位下所有已批准动作的全部阶段仍受保护……",
    "required_curtains": [],
    "lock_conflicts": [],
    "approvals": [ { "approval_id": "ap_...", "all_actions_safe": true,
                     "safe_prefix_seqs": [0, 1], "first_unsafe_seq": null,
                     "last_valid_seq": 1,
                     "last_valid_pose": { "pivot": [4, 1], "orientation": 1 },
                     "missing_curtain_cells": [],
                     "verdict": "continue" } ]
  },
  "event": { "id": "ev_...", "kind": "curtain_adjusted", "...": "..." }
}
```

当 `enforce_locks:true` 且裁决为 `adjust_curtain` 时，**不写入**新帘位，直接返回
`409 CONFLICT`，错误 `details.decision` 即上述裁决对象。

#### `POST /api/venues/{venue_id}/curtains/move` — 移动一块帘位

请求：

```json
{ "from": [5, 2], "to": [0, 7], "reason": "移动与待转区域相交的帘位", "enforce_locks": false }
```

- `from` 必须是当前有帘的格，否则 400；`from/to` 必须在地图内。
- 语义为把一块帘板从 `from`  relocate 到 `to`（集合去重）；响应结构同
  `PUT .../curtains`，`diff.moved=[{"from":[5,2],"to":[0,7]}]`。

#### 帘锁

- `GET /api/venues/{venue_id}/locks` → `{"locks":[...]}`
- `POST /api/venues/{venue_id}/locks` 请求 `{"cells":[[...]],"reason":"...","source":"manual"}`
  → `201` 锁对象 `{id:"lock_...", venue_id, cells, source, approval_id, status:"locked", created_at}`
- `DELETE /api/venues/{venue_id}/locks/{lock_id}` → 锁对象（`status:"released"`）。

批准段时系统自动创建的锁 `source:"approval"` 并带 `approval_id`。

---

### 3.3 带转轴的多格纸板

#### `PUT /api/boards/{board_id}` — 排练员编辑纸板

请求：

```json
{ "name": "三格横板·端转轴",
  "cells": [[0, 0], [0, 1], [0, 2]],
  "rotation_steps": 4 }
```

- `cells`：相对转轴原点 `(0,0)` 的整数格偏移数组，非空、≤64、自动去重。
- `rotation_steps`：每个四分之一转的子阶段数，1..12，缺省 4。
- 转轴固定为相对原点；`(0,0)` 通常是纸板上的一个格（转轴穿过该格中心）。

响应 `200` 为规范化后的 board 对象。

#### `GET /api/boards` / `GET /api/boards/{board_id}`

#### `POST /api/boards/{board_id}/coverage-preview` — 不落地地登记某动作各阶段覆盖

请求：

```json
{ "pivot": [4, 1], "orientation": 0, "action_type": "turn_cw",
  "rotation_steps": 4, "venue_id": "demo-venue-a" }
```

响应 `200`：

```json
{ "board_id": "demo-bar3", "action_type": "turn_cw",
  "from_pose": {"pivot": [4,1], "orientation": 0},
  "to_pose":   {"pivot": [4,1], "orientation": 1},
  "phases": [
    { "index": 0, "t": 0.0, "angle_deg": 0.0, "pivot": [4,1],
      "covered_cells": [[4,1],[4,2],[4,3]],
      "relative_cells": [[0,0],[0,1],[0,2]], "outside_stage_cells": [] },
    { "index": 2, "t": 0.5, "angle_deg": 45.0, "pivot": [4,1],
      "covered_cells": [[3,1],[4,0],[4,1],[4,2],[5,1],[5,2],[5,3],[6,2],[6,3]],
      "relative_cells": [[-1,0],[0,-1],[0,0],[0,1],[1,0],[1,1],[1,2],[2,1],[2,2]],
      "outside_stage_cells": [] }
  ],
  "evaluation": { "safe": false, "violations": [ { "kind":"exposed", "phase_index":2,
      "angle_deg":45.0, "cells":[[5,2],[5,3],[6,2],[6,3]], "message":"..." } ] } }
```

提供 `venue_id` 时附带按当前帘位/可见区的逐阶段判定；不提供则只返回几何登记。

---

### 3.4 排练场次与逐动作练习

#### `POST /api/rehearsals` — 建立排练

请求：

```json
{ "id": "demo-rehearsal-b", "name": "帘位决策排练",
  "venue_id": "demo-venue-b", "board_id": "demo-bar3",
  "initial_pose": { "pivot": [4, 0], "orientation": 0 } }
```

- `id` 可由客户端指定（便于剧本固定引用）；已存在且未带 `"replace":true` 返回 409。
- `initial_pose.pivot` 必须在地图内；`orientation` 为 0..3（每单位 = 顺时针 90°）。

响应 `201` 排练视图：

```json
{ "id": "demo-rehearsal-b", "venue_id": "demo-venue-b", "board_id": "demo-bar3",
  "initial_pose": {"pivot":[4,0],"orientation":0},
  "pose": {"pivot":[4,0],"orientation":0},
  "last_valid_pose": {"pivot":[4,0],"orientation":0},
  "last_valid_seq": null, "actions": [], "action_count": 0, "created_at": "..." }
```

`pose` 是编辑模型当前姿态（含已尝试动作的计划终点）；`last_valid_pose` 只随
**全阶段通过**的动作推进，是“真实最后有效姿态”的场次级来源。

#### `GET /api/rehearsals` / `GET /api/rehearsals/{rehearsal_id}`

返回完整动作序列（每个动作含全部阶段覆盖与评估）。

#### `POST /api/rehearsals/{rehearsal_id}/actions` — 练习一个动作并由纸板登记各阶段

请求：

```json
{ "type": "turn_cw", "rotation_steps": 4 }
```

`type` 取值 `up/down/left/right/turn_cw/turn_ccw`；`rotation_steps` 可覆盖纸板默认。
服务端按当前 `pose` 计算 `from_pose/to_pose`、生成阶段覆盖、按当前场地帘位评估并
**追加为不可变动作记录**（`seq` 从 0 递增）。响应 `201` 即动作记录：

```json
{ "seq": 0, "type": "turn_cw", "created_at": "...",
  "from_pose": {"pivot":[4,1],"orientation":0},
  "to_pose":   {"pivot":[4,1],"orientation":1},
  "delta": [0,0],
  "phases": [ { "index":0, "t":0.0, "angle_deg":0.0,
                "covered_cells": [...], "relative_cells": [...],
                "outside_stage_cells": [] }, "..." ],
  "evaluation": { "action_seq": 0, "action_type": "turn_cw", "safe": false,
                  "phase_evaluations": [ {"index":0,"safe":true,"exposed_cells":[],"..." : "..."}, "..." ],
                  "violations": [ {"kind":"exposed","phase_index":1,"cells":[[5,2],[5,3]], "...":"..."},
                                   {"kind":"exposed","phase_index":2,"cells":[[5,2],[5,3],[6,2],[6,3]], "..."},
                                   {"kind":"exposed","phase_index":3,"cells":[[5,2],[6,2]], "..."} ] },
  "safe": false }
```

- 动作即使不安全也会留存（练习日志），但 `safe:false` 且不可被批准。
- 安全动作会把排练的 `last_valid_pose` 推进到其 `to_pose`；不安全动作不推进。

---

### 3.5 批准（整段锁定 / 只到边界）与断联包

#### `POST /api/rehearsals/{rehearsal_id}/approvals`

请求：

```json
{ "from_seq": 0, "to_seq": 1,
  "grant": "segment",
  "lock_shields": true,
  "label": "整段批准：right + 待转四分之一转" }
```

- `grant:"segment"`（默认）：批准连续区间 `[from_seq,to_seq]` 作为一个可断联播放段；
  `grant:"to_boundary"`：只批准到 `to_seq` 边界，响应额外含
  `boundary:{at_seq, pose, next_seq, requires_curtain_recheck:true}`，表示继续前必须重新核对帘位。
- 区间内任一动作在**当前帘位**下任一阶段不安全 → `422 BUSINESS_RULE_VIOLATION`，
  `details.unsafe_actions=[{"seq":1,"violations":[...]}]`。
- 全部通过时 `201` 返回批准对象，关键字段：

```json
{ "id": "ap_d203d66fe4a5", "rehearsal_id": "demo-rehearsal-b",
  "venue_id": "demo-venue-b", "board_id": "demo-bar3",
  "grant": "segment", "from_seq": 0, "to_seq": 1, "action_seqs": [0, 1],
  "status": "approved",
  "policy_id": "pointwise-phase-cover-occlusion", "policy_version": "1.0.0",
  "curtain_fingerprint": "....",
  "required_shield_cells": [[3,1],[4,1],[4,2],[4,3],[5,1],[5,2],[5,3],[6,1],[6,2],[6,3]],
  "lock_ids": ["lock_a79ae0192381"],
  "start_pose": {"pivot":[4,0],"orientation":0},
  "end_pose":   {"pivot":[4,1],"orientation":1},
  "protection": { "verdict": "continue", "approvals": [ "..."], "policy": "..." } }
```

`grant:"to_boundary"` 时还有 `boundary` 对象。帘位后续被改到违约时，该批准的
`status` 会被策略更新为 `protection_breached`，并在 `last_protection` 记录裁决；
历史事件与回放不被改写。

#### `GET /api/rehearsals/{rehearsal_id}/approvals`

`{"approvals":[...]}`（按时间升序）。

#### `GET /api/approvals/{approval_id}`

#### `GET /api/approvals/{approval_id}/offline-bundle` — 断联照做包

`200`，包含：`bundle_version:1`、`approval`、完整 `policy`、`venue`
（含批准时帘位与指纹）、`board`（格形与阶段数）、`rehearsal`（初始姿态）、
`actions`（区间内全部动作的**逐阶段覆盖证书**）、`required_shield_cells`、`locks`、
`offline_instructions`，以及对以上规范化内容计算的 `checksum`（sha256，64 位十六进制）。
排练端可保存此包后断联，按动作照做；重连后逐动作提交回执。

---

### 3.6 逐动作回放与真实最后有效姿态

#### `POST /api/replays`

```json
{ "approval_id": "ap_d203d66fe4a5", "client_id": "community-terminal-01", "note": "..." }
```

→ `201` 回放对象 `{id:"rp_...", approval_id, rehearsal_id, client_id, status:"open", steps:[], summary:null, created_at}`。

#### `GET /api/replays` / `GET /api/replays/{replay_id}`

回放视图始终附带由台账重算的 `summary`。

#### `POST /api/replays/{replay_id}/steps` — 逐动作留存 + 服务端复核

请求：

```json
{ "seq": 1, "client_reached_pose": {"pivot":[4,1],"orientation":1}, "note": "断联照做后同步" }
```

- `seq` 必须属于该批准的 `action_seqs`；同一回放同一 seq 重复提交 → `409`。
- 服务端取该动作冻结的阶段覆盖，按**当前场地帘位**重新评估，写入回执：

```json
{ "step": { "seq": 1, "submitted_at": "...",
           "curtain_fingerprint_at_verification": "....",
           "verification": { "safe": false,
             "violations": [ {"kind":"exposed","phase_index":1,"cells":[[5,2]],"..." : "..."}, "..." ],
             "phase_evaluations": [ ... ] },
           "status": "blocked",
           "server_reached_pose": null },
  "summary": {
    "completed": false,
    "stop_reason": "protection_blocked_at_seq_1",
    "approval_grant": "segment",
    "ordered_seqs": [0, 1], "performed_seqs": [0, 1], "blocked_seqs": [1],
    "last_valid_seq": 0,
    "last_valid_pose": {"pivot":[4,1],"orientation":0},
    "planned_final_pose": {"pivot":[4,1],"orientation":1},
    "boundary_pose": null,
    "true_final_pose": {"pivot":[4,1],"orientation":0},
    "note": "true_final_pose is the last pose reached through stages that passed verification; a stop at an approval boundary is not completion."
  } }
```

安全时 `step.status:"valid"`、`server_reached_pose` 为动作终点姿态，汇总推进。

#### `POST /api/replays/{replay_id}/close`

关闭回放并固化最终 `summary`（`status:"closed"`），追加 `replay_closed` 事件。
被阻断/未演完的回放也可关闭，其 `completed:false` 与真实姿态如实保留，供重开后复阅。

## 4. 端到端 curl 走查（与 `demo.py` 同一剧本）

```bash
# 0. 启动服务（另一个终端，或用清单 start）
python3 -B serve.py --port 8765 --data-dir data

# 1. 登记纸板与拒绝案例场地
curl -s -X PUT localhost:8765/api/boards/demo-bar3 -H 'Content-Type: application/json' \
  -d '{"name":"三格横板","cells":[[0,0],[0,1],[0,2]],"rotation_steps":4}'
curl -s -X PUT localhost:8765/api/venues/demo-venue-a -H 'Content-Type: application/json' \
  -d '{"rows":8,"cols":8,"visible":[[5,2],[5,3],[6,2],[6,3]],"curtains":[[0,0],[0,7]]}'

# 2. 建排练并练习四分之一转 -> safe:false（中间阶段露出）
curl -s -X POST localhost:8765/api/rehearsals -H 'Content-Type: application/json' \
  -d '{"id":"demo-rehearsal-a","venue_id":"demo-venue-a","board_id":"demo-bar3",
       "initial_pose":{"pivot":[4,1],"orientation":0}}'
curl -s -X POST localhost:8765/api/rehearsals/demo-rehearsal-a/actions \
  -H 'Content-Type: application/json' -d '{"type":"turn_cw"}'

# 3. 申请批准 -> 422
curl -s -o /tmp/ap.json -w '%{http_code}\n' -X POST \
  localhost:8765/api/rehearsals/demo-rehearsal-a/approvals \
  -H 'Content-Type: application/json' -d '{"from_seq":0,"to_seq":0}'
cat /tmp/ap.json

# 4. 演示二场地（帘位覆盖 R）与排练
curl -s -X PUT localhost:8765/api/venues/demo-venue-b -H 'Content-Type: application/json' \
  -d '{"rows":8,"cols":8,
       "visible":[[3,1],[3,2],[3,3],[4,1],[4,2],[4,3],[5,1],[5,2],[5,3],[6,1],[6,2],[6,3]],
       "curtains":[[0,0],[3,1],[4,1],[4,2],[4,3],[5,1],[5,2],[5,3],[6,1],[6,2],[6,3]]}'
curl -s -X POST localhost:8765/api/rehearsals -H 'Content-Type: application/json' \
  -d '{"id":"demo-rehearsal-b","venue_id":"demo-venue-b","board_id":"demo-bar3",
       "initial_pose":{"pivot":[4,0],"orientation":0}}'
curl -s -X POST localhost:8765/api/rehearsals/demo-rehearsal-b/actions \
  -H 'Content-Type: application/json' -d '{"type":"right"}'
curl -s -X POST localhost:8765/api/rehearsals/demo-rehearsal-b/actions \
  -H 'Content-Type: application/json' -d '{"type":"turn_cw"}'

# 5. 批准整段并取断联包
AP=$(curl -s -X POST localhost:8765/api/rehearsals/demo-rehearsal-b/approvals \
  -H 'Content-Type: application/json' \
  -d '{"from_seq":0,"to_seq":1,"grant":"segment","lock_shields":true}' | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
curl -s localhost:8765/api/approvals/$AP/offline-bundle | python3 -m json.tool | head -40

# 6. 调帘：先续练裁决，再改帘裁决
curl -s -X POST localhost:8765/api/venues/demo-venue-b/curtains/move \
  -H 'Content-Type: application/json' -d '{"from":[0,0],"to":[7,1]}' | python3 -c 'import json,sys;d=json.load(sys.stdin)["decision"];print(d["verdict"],d["summary"])'
curl -s -X POST localhost:8765/api/venues/demo-venue-b/curtains/move \
  -H 'Content-Type: application/json' -d '{"from":[5,2],"to":[0,7]}' | python3 -c 'import json,sys;d=json.load(sys.stdin)["decision"];print(d["verdict"],d["required_curtains"])'

# 7. 重开服务进程后，GET /api/replays/{rp_id} 仍可复阅原回放与真实姿态
```

完整可执行剧本见 `pointwise/scenario.py`，由 `python3 -B demo.py` 实际调用上述全部端点；
机器可读证据在 `artifacts/demo-report.json`。
