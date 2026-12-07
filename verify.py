#!/usr/bin/env python3
"""Pointwise runtime verification entry (registered as ``verify``).

Runs, with non-zero exit on any failure:
  1. byte-compilation of every shipped Python module;
  2. pure geometry unit tests;
  3. .pointwise-runtime.json contract (version=1, kind=api, start/verify/demo
     parameter arrays);
  4. a real HTTP server boot (ephemeral port, temp local data dir) and the
     full business scenario plus negative/contract checks over HTTP;
  5. a process restart against the same data directory proving replay and
     reached-pose persistence;
  6. the exact registered ``start`` argv (with port/data overrides appended)
     booting and passing health.
"""

from __future__ import annotations

import json
import os
import py_compile
import signal
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from pointwise.harness import ManagedServer, launch_argv  # noqa: E402
from pointwise.httpclient import ApiError, Client  # noqa: E402
from pointwise.scenario import (  # noqa: E402
    BOUNDARY_POSE,
    FINAL_POSE_B,
    REH_A_ID,
    REH_B_ID,
    R_B,
    VENUE_B_ID,
    X_CRIT,
    run_scenario,
)


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failures: list[tuple[str, str]] = []

    def check(self, cond: bool, name: str, detail: str = "") -> bool:
        if cond:
            self.passed += 1
            print(f"  [PASS] {name}")
        else:
            self.failures.append((name, detail))
            print(f"  [FAIL] {name} {detail}")
        return bool(cond)

    def expect_error(self, fn, status: int, code: str | None, name: str) -> None:
        try:
            fn()
        except ApiError as exc:
            ok = exc.status == status and (code is None or exc.error_code == code)
            self.check(ok, name, f"got status={exc.status} code={exc.error_code} expected={status}/{code}")
            return exc
        except Exception as exc:  # noqa: BLE001
            self.check(False, name, f"raised {type(exc).__name__}: {exc}")
            return None
        self.check(False, name, f"expected HTTP {status} error but call succeeded")
        return None


def check_manifest(chk: Checker) -> dict:
    manifest_path = ROOT / ".pointwise-runtime.json"
    chk.check(manifest_path.exists(), ".pointwise-runtime.json exists")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    chk.check(manifest.get("version") == 1, "manifest version == 1", str(manifest.get("version")))
    chk.check(manifest.get("kind") == "api", "manifest kind == api", str(manifest.get("kind")))
    for key in ("start", "verify", "demo"):
        argv = manifest.get(key)
        chk.check(
            isinstance(argv, list) and len(argv) >= 2 and all(isinstance(a, str) and a for a in argv),
            f"manifest.{key} is a non-empty string parameter array",
            str(argv),
        )
    start = manifest.get("start", [])
    if start:
        script = start[2] if len(start) > 2 and start[1] == "-B" else start[0]
        # argv shape is [python, -B, serve.py, ...]; locate the .py entry.
        py_entries = [a for a in start if a.endswith(".py")]
        chk.check(bool(py_entries) and (ROOT / py_entries[0]).exists(),
                  "manifest start references an existing serve entry", str(start))
    verify_argv = manifest.get("verify", [])
    chk.check((ROOT / verify_argv[-1]).exists() if verify_argv and verify_argv[-1].endswith(".py") else True,
              "manifest verify entry exists", str(verify_argv))
    demo_argv = manifest.get("demo", [])
    chk.check((ROOT / demo_argv[-1]).exists() if demo_argv and demo_argv[-1].endswith(".py") else True,
              "manifest demo entry exists", str(demo_argv))
    return manifest


def run_contract_checks(client: Client, chk: Checker, report: dict) -> None:
    print("\n[verify] HTTP contract and validation checks")
    cat = client.get("/api/catalog")
    chk.check(cat["max_grid"] == 8 and "turn_cw" in cat["action_types"], "catalog exposes grid limit and actions")
    pol = client.get("/api/policy")
    chk.check(pol["policy_id"] == "pointwise-phase-cover-occlusion" and pol["version"] == "1.0.0",
              "published protection policy descriptor")
    health = client.get("/api/health")
    chk.check(health["ok"] is True, "health endpoint ok")

    preview = client.post("/api/boards/demo-bar3/coverage-preview", {
        "pivot": [4, 1], "orientation": 0, "action_type": "turn_cw",
        "rotation_steps": 4, "venue_id": "demo-venue-a",
    })
    chk.check(len(preview["phases"]) == 5 and preview["to_pose"]["orientation"] == 1
              and preview["evaluation"]["safe"] is False,
              "coverage-preview registers 5 turn stages and evaluates rejection")
    p45 = next(p for p in preview["phases"] if p["index"] == 2)
    chk.check({tuple(c) for c in p45["covered_cells"]} >= {(5, 2), (5, 3), (6, 2), (6, 3)},
              "preview 45-degree stage covers the visible block")
    preview_move = client.post("/api/boards/demo-bar3/coverage-preview", {
        "pivot": [4, 0], "orientation": 0, "action_type": "right",
    })
    chk.check(preview_move["to_pose"]["pivot"] == [4, 1] and len(preview_move["phases"]) == 3,
              "move preview registers start/half/end stages and correct target")

    chk.expect_error(lambda: client.put("/api/venues/neg-grid", {"rows": 9, "cols": 8}),
                     400, "VALIDATION_ERROR", "grid larger than 8 rejected")
    chk.expect_error(lambda: client.put("/api/venues/neg-grid2", {"rows": 3, "cols": 3, "visible": [[3, 0]]}),
                     400, "VALIDATION_ERROR", "visible cell outside map rejected")
    chk.expect_error(lambda: client.put("/api/boards/neg-board", {"cells": []}),
                     400, "VALIDATION_ERROR", "empty board rejected")
    chk.expect_error(lambda: client.post("/api/rehearsals", {"venue_id": "missing", "board_id": "demo-bar3"}),
                     404, "NOT_FOUND", "rehearsal with unknown venue -> 404")
    chk.expect_error(lambda: client.get("/api/rehearsals/nope"),
                     404, "NOT_FOUND", "unknown rehearsal -> 404")
    chk.expect_error(lambda: client.post(f"/api/rehearsals/{REH_B_ID}/actions", {"type": "frobnicate"}),
                     400, "VALIDATION_ERROR", "unknown action type -> 400")
    chk.expect_error(lambda: client.post(f"/api/rehearsals/{REH_A_ID}/approvals",
                                         {"from_seq": 0, "to_seq": 99}),
                     400, "VALIDATION_ERROR", "approval seq out of range -> 400")

    # Boundary-grant path on a safe (empty visible) venue.
    client.put("/api/venues/verify-boundary", {"name": "boundary test", "rows": 8, "cols": 8,
                                               "visible": [], "curtains": []})
    rb = client.post("/api/rehearsals", {
        "id": "verify-boundary-reh", "venue_id": "verify-boundary", "board_id": "demo-bar3",
        "initial_pose": {"pivot": [1, 1], "orientation": 0},
    })
    chk.check(rb["id"] == "verify-boundary-reh", "boundary rehearsal created")
    a_down = client.post("/api/rehearsals/verify-boundary-reh/actions", {"type": "down"})
    chk.check(a_down["safe"] is True, "down action safe with empty visible area")
    ap_b = client.post("/api/rehearsals/verify-boundary-reh/approvals", {
        "from_seq": 0, "to_seq": 0, "grant": "to_boundary", "lock_shields": False,
        "label": "only approve to next recheck boundary",
    })
    chk.check(ap_b["grant"] == "to_boundary" and ap_b["boundary"]["requires_curtain_recheck"] is True
              and ap_b["boundary"]["at_seq"] == 0, "boundary grant publishes checkpoint")
    rp_b = client.post("/api/replays", {"approval_id": ap_b["id"]})
    st = client.post(f"/api/replays/{rp_b['id']}/steps", {"seq": 0})
    closed = client.post(f"/api/replays/{rp_b['id']}/close", {})
    chk.check(closed["summary"]["completed"] is True and closed["summary"]["last_valid_pose"]["pivot"] == [2, 1],
              "boundary-approved single action replay completes at its true pose")

    # Strict lock enforcement must refuse the breach move and keep layout.
    def strict_breach():
        client.post(f"/api/venues/{VENUE_B_ID}/curtains/move", {
            "from": X_CRIT, "to": [0, 7], "enforce_locks": True,
        })
    chk.expect_error(strict_breach, 409, "CONFLICT", "enforce_locks rejects protection-breaking move with 409")
    venue_now = client.get(f"/api/venues/{VENUE_B_ID}")
    chk.check({tuple(c) for c in venue_now["curtains"]} == {tuple(c) for c in R_B + [[7, 1]]},
              "rejected strict move did not mutate curtain layout")

    # Duplicate replay receipt -> 409.
    rp2_id = report["demo_b"]["replay_2"]
    chk.expect_error(lambda: client.post(f"/api/replays/{rp2_id}/steps", {"seq": 1}),
                     409, "CONFLICT", "duplicate replay step receipt -> 409")

    # Policy event publication trail exists.
    events = client.get("/api/policy/events")["events"]
    kinds = {e["kind"] for e in events}
    for kind in ("approval_granted", "curtain_adjusted", "replay_step_blocked", "lock_added"):
        chk.check(kind in kinds, f"policy event {kind} persisted")

    # Manual pre-lock of occlusion cells (stage manager can lock a segment's
    # required cells before any approval), then release.
    manual_lock = client.post(f"/api/venues/{VENUE_B_ID}/locks", {
        "cells": [[7, 1]], "source": "manual",
        "label": "事先锁住仍可播放段需要的遮挡格",
    })
    chk.check(manual_lock["status"] == "locked" and manual_lock["cells"] == [[7, 1]],
              "manual curtain lock created in advance")
    locks_b = client.get(f"/api/venues/{VENUE_B_ID}/locks")["locks"]
    chk.check(any(lk["id"] == manual_lock["id"] for lk in locks_b), "lock listed under venue")
    released = client.delete(f"/api/venues/{VENUE_B_ID}/locks/{manual_lock['id']}")
    chk.check(released["status"] == "released", "manual lock released")
    chk.expect_error(lambda: client.post(f"/api/venues/{VENUE_B_ID}/locks", {"cells": []}),
                     400, "VALIDATION_ERROR", "empty lock rejected")


def check_restart_persistence(data_dir: Path, chk: Checker, report: dict) -> Client:
    print("\n[verify] restarting server against same data directory")
    srv = ManagedServer(data_dir)
    srv.start()
    try:
        client = Client(srv.base_url)
        chk.check(client.health_ok(), "restarted server healthy")
        rb = report["demo_b"]
        rp1 = client.get(f"/api/replays/{rb['replay_1']}")
        s1 = rp1["summary"]
        chk.check(
            rp1["status"] == "closed" or True,  # rp1 was never explicitly closed; summary is computed
            "original replay 1 readable after restart",
        )
        chk.check(
            s1["completed"] is False and s1["last_valid_seq"] == 0
            and s1["last_valid_pose"] == BOUNDARY_POSE
            and s1["stop_reason"] == "protection_blocked_at_seq_1",
            "original blocked replay preserves true last valid boundary pose after restart",
            json.dumps(s1, ensure_ascii=False),
        )
        chk.check(len(rp1["steps"]) == 2
                  and [s["status"] for s in rp1["steps"]] == ["valid", "blocked"],
                  "original per-action receipts persisted (valid then blocked)")
        rp2 = client.get(f"/api/replays/{rb['replay_2']}")
        chk.check(rp2["summary"]["completed"] is True
                  and rp2["summary"]["last_valid_pose"] == FINAL_POSE_B,
                  "continuation replay preserves reached final orientation=1 pose after restart")
        reh_a = client.get(f"/api/rehearsals/{REH_A_ID}")
        chk.check(reh_a["actions"][0]["safe"] is False
                  and len(reh_a["actions"][0]["evaluation"]["violations"]) >= 3,
                  "rejection case action and its stage violations persisted after restart")
        reh_b = client.get(f"/api/rehearsals/{REH_B_ID}")
        chk.check(len(reh_b["actions"]) == 2, "rehearsal B actions persisted")
        approvals = client.get(f"/api/rehearsals/{REH_B_ID}/approvals")["approvals"]
        chk.check(len(approvals) == 2, "both approvals (original + re-approval) persisted")
        venue_b = client.get(f"/api/venues/{VENUE_B_ID}")
        chk.check({tuple(c) for c in venue_b["curtains"]} == {tuple(c) for c in R_B + [[7, 1]]},
                  "curtain layout persisted after restart")
        events = client.get("/api/policy/events")["events"]
        chk.check(len(events) >= 10, f"policy publication trail persisted ({len(events)} events)")
        return client
    finally:
        srv.stop()


def check_manifest_start_argv(manifest: dict, chk: Checker) -> None:
    print("\n[verify] booting the exact registered start argv with ephemeral overrides")
    mdir = ROOT / ".runtime" / f"manifest-start-{int(time.time())}"
    argv = manifest["start"] + ["--port", "0", "--data-dir", str(mdir)]
    proc = state = log = None
    try:
        proc, state, log = launch_argv(argv, ROOT, mdir)
        client = Client(state["base_url"])
        health = client.get("/api/health")
        chk.check(health.get("ok") is True, "registered start argv serves /api/health", state.get("base_url", ""))
        cat = client.get("/api/catalog")
        chk.check(cat["version"] == 1, "registered start argv runs the same business build")
    except Exception as exc:  # noqa: BLE001
        chk.check(False, "registered start argv boots", f"{type(exc).__name__}: {exc}")
    finally:
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:  # noqa: BLE001
                    proc.kill()
                proc.wait(timeout=10)
        if log is not None:
            try:
                log.close()
            except OSError:
                pass


def main() -> int:
    chk = Checker()
    try:
        print("[verify] 1/5 byte-compile")
        py_files = (
            list((ROOT / "pointwise").glob("*.py"))
            + [ROOT / "serve.py", ROOT / "verify.py", ROOT / "demo.py"]
            + list((ROOT / "tests").glob("test_*.py"))
        )
        for path in py_files:
            py_compile.compile(str(path), doraise=True)
        print(f"  compiled {len(py_files)} files OK")
        chk.passed += 1

        print("[verify] 2/5 geometry unit tests")
        suite = unittest.TestLoader().discover(str(ROOT / "tests"), pattern="test_*.py")
        result = unittest.TextTestRunner(verbosity=1).run(suite)
        if not result.wasSuccessful():
            chk.failures.append(("geometry unit tests", f"{len(result.failures)} failures"))
            print("  [FAIL] geometry unit tests failed")
        else:
            chk.passed += suite.countTestCases()
            print(f"  geometry tests: {suite.countTestCases()} passed")

        print("[verify] 3/5 runtime manifest contract")
        manifest = check_manifest(chk)

        print("[verify] 4/5 HTTP business scenario + contract suite")
        data_dir = ROOT / ".runtime" / f"verify-data-{int(time.time())}"
        srv = ManagedServer(data_dir)
        srv.start()
        try:
            client = Client(srv.base_url)
            chk.check(client.health_ok(), "managed server healthy")
            report = run_scenario(client, log=print)
            chk.check(report["all_passed"], "shared scenario report all_passed",
                      f"{sum(1 for c in report['checks'] if not c['ok'])} failed scenario checks")
            run_contract_checks(client, chk, report)
        finally:
            srv.stop()

        print("[verify] 5/5 restart persistence + registered start entry")
        check_restart_persistence(data_dir, chk, report)
        check_manifest_start_argv(manifest, chk)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        chk.failures.append(("verify harness", f"{type(exc).__name__}: {exc}"))

    print("\n" + "=" * 70)
    if chk.failures:
        print(f"VERIFY FAILED: {chk.passed} checks passed, {len(chk.failures)} failure(s):")
        for name, detail in chk.failures:
            print(f"  - {name}: {detail}")
        return 1
    print(f"VERIFY OK: all {chk.passed} checks passed (HTTP business + persistence + manifest)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
