"""Deterministic end-to-end business scenario shared by demo.py and verify.py.

Everything here drives the running HTTP service through its public JSON API
(no in-process business calls), so the same script is both the live demo and
the core acceptance check.  Geometry coordinates were tuned against
``pointwise.geometry``:

* Scenario A — 8x8 map, visible 2x2 block at rows 5-6 / cols 2-3.  The
  three-cell bar with an end pivot starts along row 4 and ends along col 1;
  both endpoint poses stay outside the visible area, while the 22.5/45/67.5
  degree stages sweep cells inside the visible block without curtains.
* Scenario B — visible band rows 3-6 cols 1-3; curtains initially cover the
  ten shield cells R required by a preceding right-step plus the pending
  quarter turn.  Moving a spare curtain into the hidden sweep cell (7,1)
  keeps the published criterion green (continue); moving the critical
  middle-stage shield (5,2) away breaches stages 1-3 and leaves the replay at
  the boundary pose after seq 0; restoring it and re-approving from that pose
  completes the continuation.
"""

from __future__ import annotations

from typing import Any, Callable

from .httpclient import ApiError, Client

BAR_ID = "demo-bar3"
BAR_CELLS = [[0, 0], [0, 1], [0, 2]]
BAR_STEPS = 4

VENUE_A_ID = "demo-venue-a"
VISIBLE_A = [[5, 2], [5, 3], [6, 2], [6, 3]]
CURTAINS_A = [[0, 0], [0, 7]]
POSE_A = [4, 1]
A_EXPECTED_BAD_PHASES = [1, 2, 3]
A_PHASE2_EXPOSED = [[5, 2], [5, 3], [6, 2], [6, 3]]

VENUE_B_ID = "demo-venue-b"
VISIBLE_B = [[r, c] for r in range(3, 7) for c in range(1, 4)]
R_B = [
    [3, 1], [4, 1], [4, 2], [4, 3],
    [5, 1], [5, 2], [5, 3],
    [6, 1], [6, 2], [6, 3],
]
SPARE = [0, 0]
CURTAINS_B0 = sorted(R_B + [SPARE])
POSE_B0 = [4, 0]          # initial pivot; seq0 = right -> [4,1] boundary
BOUNDARY_POSE = {"pivot": [4, 1], "orientation": 0}
X_CRIT = [5, 2]           # shielded at turn middle phases 1/2/3 only
HIDDEN_TARGET = [7, 1]    # covered at turn phase 3 but outside visible area
Y_OUT = [0, 7]            # outside the whole sweep and visible area
FINAL_POSE_B = {"pivot": [4, 1], "orientation": 1}

REH_A_ID = "demo-rehearsal-a"
REH_B_ID = "demo-rehearsal-b"


class ScenarioAssertion(AssertionError):
    pass


def _check(cond: bool, message: str) -> None:
    if not cond:
        raise ScenarioAssertion(message)


def _sets_equal(a: list[list[int]], b: list[list[int]]) -> bool:
    return {tuple(c) for c in a} == {tuple(c) for c in b}


def run_scenario(client: Client, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Run the two required demonstrations over HTTP; return the report."""
    report: dict[str, Any] = {"checks": []}

    def mark(name: str, ok: bool, detail: str = "") -> None:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        log(f"    [{'PASS' if ok else 'FAIL'}] {name} {detail}")
        _check(ok, f"{name} {detail}")

    # Fresh, self-contained local data for a repeatable run.
    client.post("/api/admin/reset", {})

    # ============================================================ setup board
    log("\n[SETUP] 登记带转轴的三格纸板（转轴位于端格 (0,0)，四分之一转分 4 子阶段）")
    board = client.put(f"/api/boards/{BAR_ID}", {
        "name": "三格横板·端转轴",
        "cells": BAR_CELLS,
        "rotation_steps": BAR_STEPS,
    })
    mark("board registered with 3 cells", len(board["cells"]) == 3)

    # ============================================ DEMO A: rejection case ----
    log("\n" + "=" * 78)
    log("演示一  四分之一转：首尾姿态安全、中间阶段露出 -> 拒绝批准")
    log("=" * 78)
    venue_a = client.put(f"/api/venues/{VENUE_A_ID}", {
        "name": "社区广场 8x8（拒绝案例）",
        "rows": 8, "cols": 8,
        "visible": VISIBLE_A,
        "curtains": CURTAINS_A,
    })
    log(f"  场地图 {venue_a['rows']}x{venue_a['cols']}；可见区 V={VISIBLE_A}")
    log(f"  登记帘位={CURTAINS_A}（舞台翼侧，不参与本次扫掠）")

    reh_a = client.post("/api/rehearsals", {
        "id": REH_A_ID,
        "name": "拒绝案例排练",
        "venue_id": VENUE_A_ID,
        "board_id": BAR_ID,
        "initial_pose": {"pivot": POSE_A, "orientation": 0},
    })
    log(f"  排练 {REH_A_ID} 建立；初始姿态 pivot={POSE_A}, orientation=0（横板向东）")

    act_a = client.post(f"/api/rehearsals/{REH_A_ID}/actions", {"type": "turn_cw"})
    log("  纸板登记的四分之一转各阶段覆盖（绝对格 / 判定）：")
    bad_phases = []
    phase2_exposed = []
    for ph in act_a["phases"]:
        ev = next(
            pe for pe in act_a["evaluation"]["phase_evaluations"]
            if pe["index"] == ph["index"]
        )
        flag = "SAFE " if ev["safe"] else "EXPOSE"
        log(
            f"      stage {ph['index']} t={ph['t']:<4} angle={ph['angle_deg']:>6.1f}° "
            f"{flag} covered={ph['covered_cells']}"
        )
        if not ev["safe"]:
            bad_phases.append(ph["index"])
        if ph["index"] == 2:
            phase2_exposed = ev["exposed_cells"]

    mark("turn action recorded as unsafe", act_a["safe"] is False)
    mark("intermediate phases 1/2/3 expose", bad_phases == A_EXPECTED_BAD_PHASES,
         f"bad_phases={bad_phases}")
    mark("45-degree stage exposes exactly the visible 2x2 block",
         _sets_equal(phase2_exposed, A_PHASE2_EXPOSED), f"exposed={phase2_exposed}")
    log(f"  >> 判定：动作 #{act_a['seq']} {act_a['type']} 被业务拒绝："
        f"首阶段(0°)与末阶段(90°)均不在可见区，但 22.5/45/67.5° 中间阶段扫入可见区")

    approval_error = None
    try:
        client.post(f"/api/rehearsals/{REH_A_ID}/approvals",
                    {"from_seq": 0, "to_seq": 0, "grant": "segment"})
        mark("approval of unsafe turn is rejected", False, "no error raised")
    except ApiError as exc:
        approval_error = exc
        mark("approval of unsafe turn returns HTTP 422", exc.status == 422,
             f"status={exc.status} code={exc.error_code}")
        details = exc.details or {}
        unsafe = (details.get("unsafe_actions") or [{}])[0]
        mark("422 details name the exposing stages",
             bool(unsafe.get("violations")), "violations present")
        log(f"  >> 批准接口拒绝：{exc.error_code} — {exc}")

    reh_a_after = client.get(f"/api/rehearsals/{REH_A_ID}")
    lvp_a = reh_a_after["last_valid_pose"]
    mark("true last valid pose stays at initial pose",
         lvp_a == {"pivot": POSE_A, "orientation": 0}, f"last_valid_pose={lvp_a}")
    report["demo_a"] = {
        "venue_id": VENUE_A_ID, "rehearsal_id": REH_A_ID,
        "action_seq": act_a["seq"], "bad_phases": bad_phases,
        "phase2_exposed": phase2_exposed,
        "approval_status": approval_error.status if approval_error else None,
        "last_valid_pose": lvp_a,
    }

    # ============================================ DEMO B: approval + curtain
    log("\n" + "=" * 78)
    log("演示二  批准后移动与待转区域相交的帘位：保护口径裁决 续练 / 改帘")
    log("=" * 78)
    venue_b = client.put(f"/api/venues/{VENUE_B_ID}", {
        "name": "社区广场 8x8（帘位决策案例）",
        "rows": 8, "cols": 8,
        "visible": VISIBLE_B,
        "curtains": CURTAINS_B0,
    })
    log(f"  可见带 V={VISIBLE_B}")
    log(f"  初始帘位 C0={CURTAINS_B0}")
    log(f"  其中系统核算的整段所需遮挡格 R（10 格）={R_B}")

    reh_b = client.post("/api/rehearsals", {
        "id": REH_B_ID,
        "name": "帘位决策排练",
        "venue_id": VENUE_B_ID,
        "board_id": BAR_ID,
        "initial_pose": {"pivot": POSE_B0, "orientation": 0},
    })
    log(f"  排练 {REH_B_ID} 初始 pivot={POSE_B0}；先做 right 一步到边界 {BOUNDARY_POSE['pivot']}")

    act0 = client.post(f"/api/rehearsals/{REH_B_ID}/actions", {"type": "right"})
    mark("preceding right step is safe at all stages", act0["safe"] is True)
    act1 = client.post(f"/api/rehearsals/{REH_B_ID}/actions", {"type": "turn_cw"})
    mark("pending quarter turn is safe at all 5 stages under C0", act1["safe"] is True,
         f"violations={act1['evaluation']['violations']}")
    log("  动作 #0 right（平移三阶段）与 #1 turn_cw（0/22.5/45/67.5/90°）全部阶段通过")

    ap1 = client.post(f"/api/rehearsals/{REH_B_ID}/approvals", {
        "label": "整段批准：right + 待转四分之一转",
        "from_seq": 0, "to_seq": 1,
        "grant": "segment", "lock_shields": True,
    })
    ap1_id = ap1["id"]
    mark("segment approval granted", ap1["status"] == "approved", f"id={ap1_id}")
    mark("approval required shield set equals R",
         _sets_equal(ap1["required_shield_cells"], R_B),
         f"R={ap1['required_shield_cells']}")
    mark("approval created a lock for R", len(ap1["lock_ids"]) == 1,
         f"lock_ids={ap1['lock_ids']}")
    mark("grant publication verdict continue",
         ap1["protection"]["verdict"] == "continue")
    log(f"  >> 系统公布保护口径 {ap1['policy']['policy_id']} v{ap1['policy']['version']}："
        f"逐阶段全覆盖遮挡；锁定 {len(ap1['required_shield_cells'])} 个遮挡格；"
        f"批准号 {ap1_id}")

    bundle = client.get(f"/api/approvals/{ap1_id}/offline-bundle")
    mark("offline bundle carries per-stage certificates and checksum",
         len(bundle.get("checksum", "")) == 64 and len(bundle["actions"]) == 2
         and bundle["policy"]["policy_id"] == "pointwise-phase-cover-occlusion",
         f"checksum={bundle.get('checksum', '')[:16]}...")
    log(f"  >> 生成断联包 checksum={bundle['checksum'][:24]}...（含逐阶段覆盖证书，排练端可断联照做）")

    rp1 = client.post("/api/replays", {
        "approval_id": ap1_id, "client_id": "community-terminal-01",
        "note": "断联排练端逐动作回执",
    })
    rp1_id = rp1["id"]
    log(f"  建立逐动作回放 {rp1_id}")

    step0 = client.post(f"/api/replays/{rp1_id}/steps",
                        {"seq": 0, "note": "断联照做：right 完成"})
    mark("step seq0 receipt verified valid", step0["step"]["status"] == "valid")
    mark("replay after step0 waits for seq1 (not complete)",
         step0["summary"]["completed"] is False
         and step0["summary"]["last_valid_seq"] == 0)
    log(f"  动作 #0 回执复核通过；回放当前真实最后有效姿态="
        f"{step0['summary']['last_valid_pose']}（边界 {BOUNDARY_POSE['pivot']}）")

    # ---- curtain move 1: spare -> hidden cell inside the pending sweep ----
    log("\n  -- 帘位调整①：把备用帘位 " + str(SPARE) +
        " 移到待转区域内的隐式格 " + str(HIDDEN_TARGET) + "（67.5° 阶段覆盖、不在可见区）")
    m1 = client.post(f"/api/venues/{VENUE_B_ID}/curtains/move", {
        "from": SPARE, "to": HIDDEN_TARGET,
        "reason": "场务调整帘位：移入待转四分之一转扫过区域",
    })
    d1 = m1["decision"]
    mark("move1 applied with diff",
         m1["diff"]["moved"][0]["from"] == SPARE and m1["diff"]["moved"][0]["to"] == HIDDEN_TARGET)
    mark("policy verdict after move1 is continue (续练)",
         d1["verdict"] == "continue", f"verdict={d1['verdict']}")
    mark("approval still fully safe after move1",
         d1["approvals"][0]["all_actions_safe"] is True)
    log(f"  >> 保护口径裁决：{d1['verdict']} —— {d1['summary']}")
    log(f"     新帘位指纹 {d1['curtain_fingerprint']}；R 中遮挡格仍全部有帘 → 允许续练/断联播放")

    # ---- curtain move 2: critical required shield -> outside ---------------
    log("\n  -- 帘位调整②：把待转中间阶段关键遮挡格 " + str(X_CRIT) +
        " 的帘移到扫掠区外 " + str(Y_OUT))
    m2 = client.post(f"/api/venues/{VENUE_B_ID}/curtains/move", {
        "from": X_CRIT, "to": Y_OUT,
        "reason": "场务移动与待转区域相交的关键帘位",
    })
    d2 = m2["decision"]
    ap_res = next(a for a in d2["approvals"] if a["approval_id"] == ap1_id)
    mark("policy verdict after move2 is adjust_curtain (改帘)",
         d2["verdict"] == "adjust_curtain", f"verdict={d2['verdict']}")
    mark("published required curtains names the critical cell",
         any(set(c) == set(X_CRIT) for c in d2["required_curtains"]),
         f"required={d2['required_curtains']}")
    mark("lock conflict reported for the approved segment lock",
         any(c["lock_id"] in ap1["lock_ids"] for c in d2["lock_conflicts"]),
         f"conflicts={d2['lock_conflicts']}")
    mark("affected approval safe prefix is only seq0",
         ap_res["safe_prefix_seqs"] == [0] and ap_res["first_unsafe_seq"] == 1,
         f"prefix={ap_res['safe_prefix_seqs']}")
    mark("system publishes true last valid pose = boundary after seq0",
         ap_res["last_valid_pose"] == BOUNDARY_POSE,
         f"last_valid_pose={ap_res['last_valid_pose']}")
    log(f"  >> 保护口径裁决：{d2['verdict']} —— {d2['summary']}")
    log(f"     违约阶段：动作 #1 的 22.5/45/67.5°；缺帘格={ap_res['missing_curtain_cells']}")
    log(f"     系统公布改帘口径：须在 {d2['required_curtains']} 恢复遮挡；"
        f"否则只可播放到边界姿态 {ap_res['last_valid_pose']}")

    # ---- the offline terminal syncs the pending turn receipt --------------
    step1 = client.post(f"/api/replays/{rp1_id}/steps",
                        {"seq": 1, "note": "断联照做待转动作后同步回执（当前帘位已变）"})
    mark("step seq1 is recorded blocked under changed curtains",
         step1["step"]["status"] == "blocked", f"status={step1['step']['status']}")
    summ1 = step1["summary"]
    mark("original replay reports true last valid pose at boundary",
         summ1["completed"] is False
         and summ1["last_valid_seq"] == 0
         and summ1["last_valid_pose"] == BOUNDARY_POSE
         and summ1["stop_reason"] == "protection_blocked_at_seq_1",
         f"summary={ {k: summ1[k] for k in ('completed','last_valid_seq','last_valid_pose','stop_reason')} }")
    log(f"  >> 原回放 {rp1_id} 如实留存：completed=false，"
        f"真实最后有效姿态={summ1['last_valid_pose']}，停止原因={summ1['stop_reason']}")
    log("     （停在边界 [4,1] 不等于整段完成；计划终点 orientation=1 未被有效触达）")

    # ---- stage manager follows the published correction -------------------
    log("\n  -- 场务按公布口径改帘：" + str(Y_OUT) + " -> " + str(X_CRIT) + " 恢复关键遮挡")
    m3 = client.post(f"/api/venues/{VENUE_B_ID}/curtains/move", {
        "from": Y_OUT, "to": X_CRIT,
        "reason": "按保护口径恢复关键遮挡格",
    })
    d3 = m3["decision"]
    mark("correction restores continue verdict", d3["verdict"] == "continue",
         f"verdict={d3['verdict']}")
    mark("curtain layout restored to R plus hidden cell",
         _sets_equal(m3["venue"]["curtains"], R_B + [HIDDEN_TARGET]),
         f"curtains={m3['venue']['curtains']}")
    log(f"  >> 改帘后裁决回到 {d3['verdict']}：保护口径重新满足")

    # ---- re-approval from the true boundary pose --------------------------
    ap2 = client.post(f"/api/rehearsals/{REH_B_ID}/approvals", {
        "label": "重新批准：自边界姿态 [4,1]/orient0 接续待转四分之一转",
        "from_seq": 1, "to_seq": 1,
        "grant": "segment", "lock_shields": True,
    })
    ap2_id = ap2["id"]
    mark("re-approval from boundary pose granted", ap2["status"] == "approved",
         f"id={ap2_id}")
    log(f"  >> 重新批准 {ap2_id}：由真实最后有效姿态 {BOUNDARY_POSE} 接续动作 #1")

    rp2 = client.post("/api/replays", {
        "approval_id": ap2_id, "client_id": "community-terminal-01",
        "note": "改帘后接续回放",
    })
    rp2_id = rp2["id"]
    step1b = client.post(f"/api/replays/{rp2_id}/steps", {"seq": 1, "note": "接续完成四分之一转"})
    mark("continuation step verified valid", step1b["step"]["status"] == "valid")
    closed2 = client.post(f"/api/replays/{rp2_id}/close", {})
    summ2 = closed2["summary"]
    mark("continuation replay completes at true final pose orientation 1",
         summ2["completed"] is True
         and summ2["last_valid_seq"] == 1
         and summ2["last_valid_pose"] == FINAL_POSE_B,
         f"summary={ {k: summ2[k] for k in ('completed','last_valid_seq','last_valid_pose')} }")
    log(f"  >> 接续回放 {rp2_id} 完成：真实触达姿态={summ2['last_valid_pose']}（orientation=1）")

    report["demo_b"] = {
        "venue_id": VENUE_B_ID, "rehearsal_id": REH_B_ID,
        "approval_1": ap1_id, "replay_1": rp1_id,
        "move1_verdict": d1["verdict"], "move2_verdict": d2["verdict"],
        "move2_required": d2["required_curtains"],
        "replay1_summary": summ1,
        "correction_verdict": d3["verdict"],
        "approval_2": ap2_id, "replay_2": rp2_id,
        "replay2_summary": summ2,
        "bundle_checksum": bundle["checksum"],
    }
    report["all_passed"] = all(c["ok"] for c in report["checks"])
    log("\n[SCENARIO] 两个演示剧本的全部业务断言通过")
    return report
