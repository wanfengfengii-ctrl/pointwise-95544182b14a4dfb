#!/usr/bin/env python3
"""Pointwise live demo entry (registered as ``demo``).

Runs the two required community-rehearsal demonstrations against a real local
HTTP service (booted by this script on an ephemeral port with a persistent
local data directory), then restarts the service process and re-reads the
original replays and the poses actually reached.  A JSON evidence report is
written to ``artifacts/demo-report.json``.

Exit code is non-zero if any demonstrated business assertion fails.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from pointwise.harness import ManagedServer  # noqa: E402
from pointwise.httpclient import Client  # noqa: E402
from pointwise.scenario import run_scenario  # noqa: E402

ARTIFACTS = ROOT / "artifacts"
DEMO_DATA = ROOT / ".runtime" / "demo-data"


def banner(title: str) -> None:
    print("\n" + "#" * 80)
    print(f"# {title}")
    print("#" * 80)


def main() -> int:
    ARTIFACTS.mkdir(exist_ok=True)
    external = os.environ.get("POINTWISE_BASE_URL", "").strip()
    server: ManagedServer | None = None
    try:
        if external:
            banner(f"DEMO（连接已运行服务 {external}）")
            client = Client(external)
            if not client.health_ok():
                raise RuntimeError(f"external service at {external} is not healthy")
            restart_note = "external mode: process restart not performed by demo"
            report = run_scenario(client, log=print)
            post_restart = None
        else:
            banner("DEMO 启动本机 Pointwise HTTP 服务（离线、数据自包含）")
            server = ManagedServer(DEMO_DATA)
            server.start()
            print(f"  service base URL: {server.base_url}")
            print(f"  data directory:   {DEMO_DATA}")
            client = Client(server.base_url)
            report = run_scenario(client, log=print)

            banner("重开验证：停止服务进程并以同一数据目录重新启动")
            server.restart()
            client2 = Client(server.base_url)
            if not client2.health_ok():
                raise RuntimeError("service did not become healthy after restart")
            print("  服务已重开；通过 HTTP 复阅原回放与真正触达的姿态：")
            rb = report["demo_b"]
            rp1 = client2.get(f"/api/replays/{rb['replay_1']}")
            rp2 = client2.get(f"/api/replays/{rb['replay_2']}")
            reh_a = client2.get(f"/api/rehearsals/{report['demo_a']['rehearsal_id']}")
            reh_b = client2.get(f"/api/rehearsals/{rb['rehearsal_id']}")
            events = client2.get("/api/policy/events")["events"]
            post_restart = {
                "restarted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "replay_1_original": rp1,
                "replay_2_continuation": rp2,
                "rehearsal_a_rejection_action": reh_a["actions"][0],
                "rehearsal_b_actions": [
                    {"seq": a["seq"], "type": a["type"], "safe": a["safe"],
                     "to_pose": a["to_pose"]} for a in reh_b["actions"]
                ],
                "policy_event_kinds": sorted({e["kind"] for e in events}),
                "policy_event_count": len(events),
            }
            print(f"  - 原回放 {rp1['id']}: completed={rp1['summary']['completed']}, "
                  f"真实最后有效姿态={rp1['summary']['last_valid_pose']}, "
                  f"停止原因={rp1['summary']['stop_reason']}")
            print(f"  - 接续回放 {rp2['id']}: completed={rp2['summary']['completed']}, "
                  f"真正触达姿态={rp2['summary']['last_valid_pose']}")
            print(f"  - 拒绝案例动作 #{reh_a['actions'][0]['seq']} 仍为 safe="
                  f"{reh_a['actions'][0]['safe']}，阶段违约 {len(reh_a['actions'][0]['evaluation']['violations'])} 条")
            print(f"  - 政策公布事件 {len(events)} 条：{post_restart['policy_event_kinds']}")
            restart_note = "restarted managed server against same data directory and re-read records"

            # Persist standalone replay evidence files.
            (ARTIFACTS / "replay-original-blocked.json").write_text(
                json.dumps(rp1, ensure_ascii=False, indent=2), encoding="utf-8")
            (ARTIFACTS / "replay-continuation-completed.json").write_text(
                json.dumps(rp2, ensure_ascii=False, indent=2), encoding="utf-8")
            bundle1 = client2.get(f"/api/approvals/{rb['approval_1']}/offline-bundle")
            (ARTIFACTS / "offline-bundle-approval-1.json").write_text(
                json.dumps(bundle1, ensure_ascii=False, indent=2), encoding="utf-8")

        if not report.get("all_passed"):
            raise ScenarioFailure("scenario assertions did not all pass")

        evidence = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "runtime_manifest": json.loads((ROOT / ".pointwise-runtime.json").read_text(encoding="utf-8")),
            "restart": restart_note,
            "scenario_report": report,
            "after_restart": post_restart,
        }
        (ARTIFACTS / "demo-report.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

        banner("DEMO 结论")
        print("  演示一（拒绝）：四分之一转首尾安全，但 22.5/45/67.5° 中间阶段扫入")
        print("    可见区未帘蔽格 -> 动作登记为不安全，批准返回 422，最后有效姿态留在初始位。")
        print("  演示二（帘位决策）：整段批准并锁定 R=10 个遮挡格、发布保护口径；")
        print("    帘位移入待转区隐式格 (7,1) -> 裁决 continue（续练）；")
        print("    移走关键中间阶段遮挡 (5,2) -> 裁决 adjust_curtain（改帘），")
        print("    原回放停在边界姿态 [4,1]/orient0，不把边界当完成；")
        print("    按公布口径恢复 (5,2) 后，由该姿态重新批准并接续，回放真正到达 orient=1。")
        print(f"  重开复阅：{restart_note}")
        print(f"  证据文件：{ARTIFACTS / 'demo-report.json'}")
        print("\nDEMO OK")
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"\nDEMO FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        try:
            (ARTIFACTS / "demo-report.json").write_text(
                json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                           ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        return 1
    finally:
        if server is not None:
            server.stop()


class ScenarioFailure(RuntimeError):
    pass


if __name__ == "__main__":
    raise SystemExit(main())
