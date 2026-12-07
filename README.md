# Pointwise · 社区无图投影排练服务

给社区无图投影排练用的本机 HTTP 服务：场务登记 **8×8 以内场地图、帘位、可见区**；
排练员编辑一张**带转轴的多格纸板**，按 `上/下/左/右` 或**四分之一转**练习；
每次转动在各阶段实际覆盖的相对格由几何登记器逐阶段光栅化留存。停在安全格仍会
逐阶段验证；批准后排练端可拿**断联包**照做并逐动作留存回放；场务调整帘位时，
系统按自行选择并公布的**保护口径**裁决“续练 / 改帘”，并保证已批准可断联播放的
动作不会因改帘在任何阶段暴露；回放只承认**真实最后有效姿态**，停在边界不算完成，
修正后可由该姿态重新批准接续；服务重开后可复阅原回放与真正触达的姿态。

- 语言/依赖：Python 3.11（仅标准库；3.9+ 即可），**零第三方依赖、完全离线**。
- 接口文档：[`docs/API.md`](docs/API.md)（完整请求/响应、错误信封、curl 走查）。
- 运行清单：[`.pointwise-runtime.json`](.pointwise-runtime.json)（`version:1`、`kind:"api"`，
  以参数数组登记 `start` / `verify` / `demo`）。

## 运行清单

```json
{
  "version": 1,
  "kind": "api",
  "start":  ["python3", "-B", "serve.py", "--host", "127.0.0.1", "--port", "8765", "--data-dir", "data"],
  "verify": ["python3", "-B", "verify.py"],
  "demo":   ["python3", "-B", "demo.py"]
}
```

| 入口 | 作用 | 退出码 |
|---|---|---|
| `start` | 前台启动本机 HTTP 服务（默认 `127.0.0.1:8765`，数据目录 `data/`）；启动后打印 `POINTWISE_SERVER_READY <url>`，并写 `data/server-state.json`（含 pid/端口），收到 SIGTERM/SIGINT 优雅退出并清理状态文件 | 绑定失败为 2；正常停止为 0 |
| `verify` | 编译全部模块 → 几何单元测试 → 校验清单契约 → 自启临时端口服务并通过 **HTTP** 跑完整业务剧本 + 400/404/409/422 契约检查 → 重启同一数据目录验证持久化 → 实测清单 `start` argv（追加 `--port 0` 覆盖）可健康启动 | 全部通过 `VERIFY OK` 退出 **0**；任一失败 `VERIFY FAILED` 退出 **1** |
| `demo` | 自启演示服务（临时端口、持久目录 `.runtime/demo-data/`），通过 HTTP 完整演出两个规定案例，然后**真实重启服务进程**复阅回放，写出 `artifacts/demo-report.json` 与回放/断联包证据 | 成功打印 `DEMO OK` 退出 **0**；断言失败打印 `DEMO FAILED` 退出 **1** |

三个入口都以仓库根目录为执行目录；也可以手动运行：

```bash
python3 -B serve.py                 # 等价于清单 start（可用 --port/--data-dir/--host 覆盖）
python3 -B verify.py                # 完整验证（会自行拉起/关闭测试服务）
python3 -B demo.py                  # 完整演示（会自行拉起/重启/关闭演示服务）
curl -s http://127.0.0.1:8765/api/health
```

`demo.py` 也支持 `POINTWISE_BASE_URL=http://127.0.0.1:8765` 对已运行服务做客户端演示
（默认模式自管服务并执行重启复阅，这是“重开后复阅”的确定性保证）。

## 规定演示剧本（`demo.py` 实际调用业务）

坐标与断言在 [`pointwise/scenario.py`](pointwise/scenario.py) 中固定，`verify.py`
复用同一剧本，因此“演示”和“验证”调用的是同一套 HTTP 业务。

### 演示一 · 四分之一转首尾安全、中间阶段露出 → 拒绝

- 8×8 场地 A；可见区 `V={(5,2),(5,3),(6,2),(6,3)}`；帘位仅在翼侧 `(0,0),(0,7)`。
- 三格横板 `cells=[(0,0),(0,1),(0,2)]`，转轴在端格，初始 pivot `(4,1)`，横板向东。
- `turn_cw` 分 4 子阶段：
  - 0° 覆盖 row4 cols1-3（不在可见区）→ 安全；
  - 22.5° 露出 `(5,2),(5,3)`；45° 恰好露出整个 2×2 可见块；67.5° 露出 `(5,2),(6,2)`；
  - 90° 覆盖 col1 rows4-6（不在可见区）→ 终点安全。
- 动作记录 `safe:false`，批准请求返回 **422** 且 `details.unsafe_actions` 列出阶段；
  排练 `last_valid_pose` 保持初始姿态 `[4,1]/orientation 0`。

### 演示二 · 批准后移动与待转区域相交的帘位 → 口径裁决改帘或续练

- 场地 B 可见带 rows3-6 / cols1-3；初始帘位 = 系统核算的整段所需遮挡格
  `R`（10 格）+ 备用帘 `(0,0)`。
- 排练序列：`right`（pivot `(4,0)→(4,1)`，边界姿态 B）+ 待转 `turn_cw`（B 处）。
  两动作全部阶段在 C0 下通过；批准整段 `[0,1]`、自动锁住 R，并公布
  `pointwise-phase-cover-occlusion v1.0.0` 与断联包（sha256 checksum、逐阶段证书）。
- 建回放并留存动作 #0 回执（valid，真实姿态到边界 B）。
- 调帘①：`(0,0) → (7,1)`。`(7,1)` 位于待转 67.5° 扫过区域但在可见区外；
  R 中遮挡格无一缺失 → 裁决 **`continue`（续练）**，新帘位指纹与口径快照公布。
- 调帘②：`(5,2) → (0,7)`。`(5,2)` 是待转 22.5/45/67.5° 仅有的关键中间遮挡之一，
  且属于已锁 R → 裁决 **`adjust_curtain`（改帘）**：公布 `required_curtains=[[5,2]]`、
  锁冲突、批准安全前缀仅 `[0]`、真实最后有效姿态 B=`[4,1]/orient0`。
- 同步动作 #1 回执 → 服务端按当前帘位复核记为 `blocked`；原回放
  `completed:false`、`stop_reason=protection_blocked_at_seq_1`，
  `true_final_pose=B`——停在边界不等于完成。
- 场务按公布口径改帘 `(0,7) → (5,2)` → 裁决回到 `continue`；
  由边界姿态对动作 #1 **重新批准**（新批准号、新锁、新断联包），新回放逐动作复核通过，
  真正触达终点姿态 `[4,1]/orientation 1`。
- **重开**：demo 杀掉服务进程并以同一 `.runtime/demo-data/` 重启，HTTP 复阅：
  原阻断回放（含两条回执）、接续完成回放、拒绝案例动作与违约、21+ 条政策公布事件均在；
  证据写入 `artifacts/demo-report.json`、`artifacts/replay-original-blocked.json`、
  `artifacts/replay-continuation-completed.json`、`artifacts/offline-bundle-approval-1.json`。

`verify.py` 在此之外还覆盖：清单契约、5 个几何单测、全部输入校验 400、404、
`grant:"to_boundary"` 边界批准、`enforce_locks:true` 的 409 且不落库、重复回执 409、
重启持久化、以及清单 `start` argv 实测启动。最近一次运行结果：
**`VERIFY OK: all 50 checks passed`**，`demo` 输出 **`DEMO OK`**。

## 目录结构

```
.pointwise-runtime.json      # 运行清单（version 1 / kind api / start-verify-demo 参数数组）
serve.py                     # HTTP 服务入口（argparse + 信号优雅退出 + 状态文件）
verify.py                    # 清单 verify 入口（编译/单测/HTTP 契约/剧本/重启/start 实测）
demo.py                      # 清单 demo 入口（自管服务 + 两案例 + 重启复阅 + 证据落盘）
pointwise/
  geometry.py                # 8x8 校验、纸板格形、旋转/平移阶段采样、多边形裁剪光栅化
  policy.py                  # 保护口径 v1、逐动作评估、R 计算、改帘裁决、校验和
  store.py                   # JSON 原子持久化 + 线程锁 + 集合/事件/错误类型
  service.py                 # 用例编排（登记/动作/批准/断联包/回放台账/锁/决策）
  http_server.py             # stdlib ThreadingHTTPServer 路由与 JSON 错误信封
  httpclient.py              # verify/demo 用的 JSON HTTP 客户端
  harness.py                 # 子进程托管、空闲端口、健康等待、真实重启、argv 启动
  scenario.py               # 两个规定案例的确定性 HTTP 剧本与断言（demo/verify 共用）
tests/test_geometry.py       # 几何单元测试（unittest）
docs/API.md                  # 完整请求/响应说明与 curl 走查
data/                        # 清单 start 的默认数据目录（运行后生成 venues.json 等）
.runtime/                    # verify/demo 的隔离运行数据与日志（gitignore）
artifacts/                   # demo 证据报告与回放导出（运行 demo 后生成）
```

## 数据与离线自包含

- 不访问网络、不安装依赖、不使用数据库；每个集合一个 JSON 文件，写采用
  临时文件 + `os.replace` 原子替换，服务内用可重入锁保护。
- 业务状态可直接复制 `data/`（或 `.runtime/demo-data/`）归档；重启同一目录即完整复阅。
- 所有演示/验证数据由脚本在本地临时/隔离目录生成，`POST /api/admin/reset` 可清空，
  不依赖任何外部服务或预置数据。

## 手工探索

```bash
python3 -B serve.py
python3 -B -m unittest discover -s tests -v
# 另一个终端：
curl -s http://127.0.0.1:8765/api/catalog | python3 -m json.tool
```

接口字段与错误码见 [`docs/API.md`](docs/API.md)。
