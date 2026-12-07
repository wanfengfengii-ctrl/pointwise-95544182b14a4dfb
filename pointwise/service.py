"""Use-case orchestration for the Pointwise rehearsal service.

The HTTP layer is a thin transport; every business rule lives here and is
exercised by the HTTP-driven ``verify.py`` / ``demo.py`` entry points.
"""

from __future__ import annotations

from typing import Any

from . import geometry as geo
from .policy import (
    POLICY_ID,
    POLICY_VERSION,
    canonical_checksum,
    evaluate_action,
    evaluate_curtain_change,
    policy_descriptor,
    required_shield_cells,
)
from .store import (
    BusinessRuleError,
    ConflictError,
    NotFoundError,
    Store,
    ValidationError,
    new_id,
    now_iso,
)


class Service:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------------ health
    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": "pointwise-community-projection-rehearsal",
            "policy_id": POLICY_ID,
            "policy_version": POLICY_VERSION,
            "time": now_iso(),
            "collections": {name: len(self.store.list(name)) for name in (
                "venues", "boards", "rehearsals", "approvals", "replays", "locks", "events")},
        }

    def catalog(self) -> dict[str, Any]:
        return {
            "version": 1,
            "coordinate_convention": "[row, col], 0-based, row grows downward, col rightward",
            "max_grid": geo.MAX_GRID,
            "action_types": list(geo.ACTION_TYPES),
            "move_deltas": {k: list(v) for k, v in geo.MOVE_DELTAS.items()},
            "turn_actions": {k: v for k, v in geo.TURN_ACTIONS.items()},
            "default_rotation_steps": geo.DEFAULT_ROTATION_STEPS,
            "max_rotation_steps": geo.MAX_ROTATION_STEPS,
            "policy": policy_descriptor(),
            "endpoints": [
                "GET  /api/health",
                "GET  /api/catalog",
                "GET  /api/policy",
                "GET  /api/policy/events",
                "POST /api/admin/reset",
                "GET  /api/venues",
                "PUT  /api/venues/{venue_id}",
                "GET  /api/venues/{venue_id}",
                "PUT  /api/venues/{venue_id}/curtains",
                "POST /api/venues/{venue_id}/curtains/move",
                "GET  /api/venues/{venue_id}/locks",
                "POST /api/venues/{venue_id}/locks",
                "DELETE /api/venues/{venue_id}/locks/{lock_id}",
                "GET  /api/boards",
                "PUT  /api/boards/{board_id}",
                "GET  /api/boards/{board_id}",
                "POST /api/boards/{board_id}/coverage-preview",
                "POST /api/rehearsals",
                "GET  /api/rehearsals",
                "GET  /api/rehearsals/{rehearsal_id}",
                "POST /api/rehearsals/{rehearsal_id}/actions",
                "POST /api/rehearsals/{rehearsal_id}/approvals",
                "GET  /api/rehearsals/{rehearsal_id}/approvals",
                "GET  /api/approvals/{approval_id}",
                "GET  /api/approvals/{approval_id}/offline-bundle",
                "POST /api/replays",
                "GET  /api/replays",
                "GET  /api/replays/{replay_id}",
                "POST /api/replays/{replay_id}/steps",
                "POST /api/replays/{replay_id}/close",
            ],
        }

    def policy(self) -> dict[str, Any]:
        return policy_descriptor()

    def reset(self) -> dict[str, Any]:
        self.store.reset()
        self.store.append_event({"kind": "data_reset", "message": "local data reset"})
        return {"reset": True, "time": now_iso()}

    def events(self) -> list[dict[str, Any]]:
        return self.store.list_events()

    # ------------------------------------------------------------------ venues
    def register_venue(self, venue_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        rows, cols = geo.validate_grid_size(body.get("rows"), body.get("cols"))
        visible = geo.validate_cell_set(body.get("visible", []), name="visible")
        curtains = geo.validate_cell_set(body.get("curtains", []), name="curtains")
        for cell in visible:
            geo.assert_in_stage(cell, rows, cols, name="visible cell")
        for cell in curtains:
            geo.assert_in_stage(cell, rows, cols, name="curtain cell")
        venue = {
            "id": venue_id,
            "name": str(body.get("name") or venue_id),
            "rows": rows,
            "cols": cols,
            "visible": [list(c) for c in sorted(visible)],
            "curtains": [list(c) for c in sorted(curtains)],
            "created_at": now_iso(),
        }
        existing = self.store.get("venues", venue_id)
        if existing is not None:
            venue["created_at"] = existing.get("created_at", venue["created_at"])
            venue["updated_at"] = now_iso()
        self.store.put("venues", venue_id, venue)
        self.store.append_event({
            "kind": "venue_registered",
            "venue_id": venue_id,
            "message": f"场地图 {venue_id} 登记为 {rows}x{cols}，可见区 {len(visible)} 格，帘位 {len(curtains)} 处",
        })
        return venue

    def get_venue(self, venue_id: str) -> dict[str, Any]:
        return self.store.require("venues", venue_id, label="venue")

    def list_venues(self) -> list[dict[str, Any]]:
        return self.store.list("venues")

    def _apply_curtains(
        self,
        venue_id: str,
        new_curtains: list[tuple[int, int]],
        reason: str | None,
        diff: dict[str, list[list[int]]],
        enforce_locks: bool,
    ) -> dict[str, Any]:
        venue = self.get_venue(venue_id)
        for cell in new_curtains:
            geo.assert_in_stage(cell, venue["rows"], venue["cols"], name="curtain cell")
        normalized = [list(c) for c in sorted(set(new_curtains))]

        approvals = [
            a for a in self.store.list("approvals") if a.get("venue_id") == venue_id
        ]
        rehearsals = {
            r["id"]: r for r in self.store.list("rehearsals")
        }
        locks = [
            lk for lk in self.store.list("locks") if lk.get("venue_id") == venue_id
        ]
        # Evaluate the *proposed* new layout, before persisting it.
        proposed_venue = dict(venue)
        proposed_venue["curtains"] = normalized
        decision = evaluate_curtain_change(proposed_venue, approvals, rehearsals, locks)

        if enforce_locks and decision["verdict"] != "continue":
            raise ConflictError(
                "curtain adjustment would expose approved stages or break a lock; "
                "use the published required_curtains / lock_conflicts to adjust first",
                details={"decision": decision},
            )
        venue["curtains"] = normalized
        venue["updated_at"] = now_iso()
        self.store.put("venues", venue_id, venue)

        for result in decision["approvals"]:
            approval = self.store.get("approvals", result["approval_id"])
            if approval is not None:
                approval["last_protection"] = {
                    "verdict": result["verdict"],
                    "evaluated_at": now_iso(),
                    "curtain_fingerprint": decision["curtain_fingerprint"],
                    "last_valid_seq": result["last_valid_seq"],
                    "last_valid_pose": result["last_valid_pose"],
                    "missing_curtain_cells": result["missing_curtain_cells"],
                }
                if result["verdict"] == "adjust_curtain":
                    approval["status"] = "protection_breached"
                self.store.put("approvals", approval["id"], approval)

        event = self.store.append_event({
            "kind": "curtain_adjusted",
            "venue_id": venue_id,
            "reason": reason,
            "diff": diff,
            "curtain_fingerprint": decision["curtain_fingerprint"],
            "decision_verdict": decision["verdict"],
            "decision_summary": decision["summary"],
            "required_curtains": decision["required_curtains"],
            "lock_conflicts": decision["lock_conflicts"],
            "message": f"帘位调整后保护口径判定：{decision['verdict']}",
        })
        return {
            "venue": venue,
            "diff": diff,
            "decision": decision,
            "event": event,
        }

    def replace_curtains(self, venue_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        raw = geo.validate_cell_set(body.get("curtains", []), name="curtains")
        from .policy import cell_key
        old = {cell_key(c) for c in self.get_venue(venue_id)["curtains"]}
        new_set = set(raw)
        diff = {
            "added": [list(c) for c in sorted(new_set - old)],
            "removed": [list(c) for c in sorted(old - new_set)],
        }
        return self._apply_curtains(
            venue_id,
            list(new_set),
            str(body.get("reason") or "replace curtains"),
            diff,
            bool(body.get("enforce_locks", False)),
        )

    def move_curtain(self, venue_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        frm = geo.validate_cell(body.get("from"), name="from")
        to = geo.validate_cell(body.get("to"), name="to")
        venue = self.get_venue(venue_id)
        geo.assert_in_stage(frm, venue["rows"], venue["cols"], name="from")
        geo.assert_in_stage(to, venue["rows"], venue["cols"], name="to")
        current = {tuple(c) for c in venue["curtains"]}
        if frm not in current:
            raise ValidationError(
                f"no curtain registered at {list(frm)}; current curtain cells: "
                f"{sorted(map(list, current))}"
            )
        new_set = (current - {frm}) | {to}
        diff = {"moved": [{"from": list(frm), "to": list(to)}],
                "added": [] if to in current else [list(to)],
                "removed": [list(frm)]}
        return self._apply_curtains(
            venue_id,
            list(new_set),
            str(body.get("reason") or f"move curtain {list(frm)} -> {list(to)}"),
            diff,
            bool(body.get("enforce_locks", False)),
        )

    # -------------------------------------------------------------------- locks
    def add_lock(self, venue_id: str, body: dict[str, Any]) -> dict[str, Any]:
        venue = self.get_venue(venue_id)
        cells = geo.validate_cell_set(body.get("cells", []), name="lock.cells")
        if not cells:
            raise ValidationError("lock requires at least one cell")
        for cell in cells:
            geo.assert_in_stage(cell, venue["rows"], venue["cols"], name="lock cell")
        lock = {
            "id": new_id("lock"),
            "venue_id": venue_id,
            "cells": [list(c) for c in sorted(set(cells))],
            "source": str(body.get("source") or "manual"),
            "approval_id": body.get("approval_id"),
            "label": str(body.get("label") or "manually locked occlusion cells"),
            "status": "locked",
            "created_at": now_iso(),
        }
        self.store.put("locks", lock["id"], lock)
        self.store.append_event({
            "kind": "lock_added", "venue_id": venue_id, "lock_id": lock["id"],
            "cells": lock["cells"], "source": lock["source"],
            "message": f"锁住遮挡格 {lock['cells']}",
        })
        return lock

    def list_locks(self, venue_id: str | None = None) -> list[dict[str, Any]]:
        locks = self.store.list("locks")
        if venue_id is not None:
            locks = [lk for lk in locks if lk.get("venue_id") == venue_id]
        return locks

    def release_lock(self, venue_id: str, lock_id: str) -> dict[str, Any]:
        lock = self.store.require("locks", lock_id, label="lock")
        if lock.get("venue_id") != venue_id:
            raise NotFoundError(f"lock {lock_id!r} not found under venue {venue_id!r}")
        lock["status"] = "released"
        lock["released_at"] = now_iso()
        self.store.put("locks", lock_id, lock)
        self.store.append_event({
            "kind": "lock_released", "venue_id": venue_id, "lock_id": lock_id,
            "message": f"释放锁 {lock_id}",
        })
        return lock

    # ------------------------------------------------------------------- boards
    def put_board(self, board_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        cells = geo.validate_board_cells(body.get("cells"))
        steps = geo.validate_steps(body.get("rotation_steps", geo.DEFAULT_ROTATION_STEPS))
        board = {
            "id": board_id,
            "name": str(body.get("name") or board_id),
            "cells": [list(c) for c in cells],
            "rotation_steps": steps,
            "created_at": now_iso(),
        }
        existing = self.store.get("boards", board_id)
        if existing is not None:
            board["created_at"] = existing.get("created_at", board["created_at"])
            board["updated_at"] = now_iso()
        self.store.put("boards", board_id, board)
        return board

    def get_board(self, board_id: str) -> dict[str, Any]:
        return self.store.require("boards", board_id, label="board")

    def list_boards(self) -> list[dict[str, Any]]:
        return self.store.list("boards")

    def coverage_preview(self, board_id: str, body: dict[str, Any]) -> dict[str, Any]:
        board = self.get_board(board_id)
        pose = self._validate_pose(body.get("pivot"), body.get("orientation", 0))
        action_type = body.get("action_type")
        if action_type not in geo.ACTION_TYPES:
            raise ValidationError(
                f"action_type must be one of {list(geo.ACTION_TYPES)}, got {action_type!r}"
            )
        venue = None
        rows, cols = geo.MAX_GRID, geo.MAX_GRID
        if body.get("venue_id"):
            venue = self.get_venue(str(body["venue_id"]))
            rows, cols = venue["rows"], venue["cols"]
        phases, to_pivot, to_orientation = self._build_phases(
            board, pose, action_type, body.get("rotation_steps"), rows, cols
        )
        action = {"seq": None, "type": action_type, "phases": [p.to_dict() for p in phases]}
        result: dict[str, Any] = {
            "board_id": board_id,
            "action_type": action_type,
            "from_pose": {"pivot": list(pose[0]), "orientation": pose[1]},
            "to_pose": {"pivot": list(to_pivot), "orientation": to_orientation},
            "phases": [p.to_dict() for p in phases],
        }
        if venue is not None:
            result["evaluation"] = evaluate_action(action, venue)
        return result

    # --------------------------------------------------------------- rehearsals
    def create_rehearsal(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        venue_id = body.get("venue_id")
        board_id = body.get("board_id")
        if not isinstance(venue_id, str) or not venue_id:
            raise ValidationError("body.venue_id is required")
        if not isinstance(board_id, str) or not board_id:
            raise ValidationError("body.board_id is required")
        venue = self.get_venue(venue_id)
        board = self.get_board(board_id)
        pivot, orientation = self._validate_pose(body.get("initial_pose", {}).get("pivot")
                                                 if isinstance(body.get("initial_pose"), dict)
                                                 else body.get("pivot"),
                                                 body.get("initial_pose", {}).get("orientation", 0)
                                                 if isinstance(body.get("initial_pose"), dict)
                                                 else body.get("orientation", 0))
        geo.assert_in_stage(pivot, venue["rows"], venue["cols"], name="initial pivot")
        rehearsal_id = body.get("id") or new_id("reh")
        if not isinstance(rehearsal_id, str) or not rehearsal_id:
            raise ValidationError("id must be a non-empty string")
        initial_pose = {"pivot": [pivot[0], pivot[1]], "orientation": orientation}
        rehearsal = {
            "id": rehearsal_id,
            "name": str(body.get("name") or rehearsal_id),
            "venue_id": venue_id,
            "board_id": board_id,
            "initial_pose": initial_pose,
            "pose": dict(initial_pose),
            "last_valid_pose": dict(initial_pose),
            "last_valid_seq": None,
            "actions": [],
            "created_at": now_iso(),
        }
        existing = self.store.get("rehearsals", rehearsal_id)
        if existing is not None and not body.get("replace"):
            raise ConflictError(
                f"rehearsal {rehearsal_id!r} already exists; use a new id or "
                f"POST /api/admin/reset for a clean demo run"
            )
        if existing is not None:
            rehearsal["created_at"] = existing.get("created_at", rehearsal["created_at"])
        self.store.put("rehearsals", rehearsal_id, rehearsal)
        self.store.append_event({
            "kind": "rehearsal_created", "rehearsal_id": rehearsal_id,
            "venue_id": venue_id, "board_id": board_id,
            "message": f"排练 {rehearsal_id} 从初始姿态 {initial_pose} 开始",
        })
        return self._rehearsal_view(rehearsal)

    def get_rehearsal(self, rehearsal_id: str) -> dict[str, Any]:
        rehearsal = self.store.require("rehearsals", rehearsal_id, label="rehearsal")
        return self._rehearsal_view(rehearsal)

    def list_rehearsals(self) -> list[dict[str, Any]]:
        return [self._rehearsal_view(r) for r in self.store.list("rehearsals")]

    def add_action(self, rehearsal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        rehearsal = self.store.require("rehearsals", rehearsal_id, label="rehearsal")
        venue = self.get_venue(rehearsal["venue_id"])
        board = self.get_board(rehearsal["board_id"])
        action_type = body.get("type")
        if action_type not in geo.ACTION_TYPES:
            raise ValidationError(
                f"type must be one of {list(geo.ACTION_TYPES)}, got {action_type!r}"
            )
        current_pose = rehearsal["pose"]
        pivot = geo.validate_cell(current_pose.get("pivot"), name="pose.pivot")
        orientation = current_pose.get("orientation", 0)
        if not geo.is_int(orientation) or not (0 <= orientation <= 3):
            raise ValidationError("stored pose orientation is invalid")

        phases, to_pivot, to_orientation, delta = self._build_action_phases(
            board, (pivot, orientation), action_type, body.get("rotation_steps"), venue
        )
        seq = len(rehearsal["actions"])
        record = {
            "seq": seq,
            "type": action_type,
            "created_at": now_iso(),
            "from_pose": {"pivot": [pivot[0], pivot[1]], "orientation": orientation},
            "to_pose": {"pivot": [to_pivot[0], to_pivot[1]], "orientation": to_orientation},
            "delta": [delta[0], delta[1]],
            "phases": [p.to_dict() for p in phases],
        }
        record["evaluation"] = evaluate_action(record, venue)
        record["safe"] = bool(record["evaluation"]["safe"])
        rehearsal["actions"].append(record)
        rehearsal["pose"] = dict(record["to_pose"])
        if record["safe"]:
            rehearsal["last_valid_pose"] = dict(record["to_pose"])
            rehearsal["last_valid_seq"] = seq
        self.store.put("rehearsals", rehearsal_id, rehearsal)
        self.store.append_event({
            "kind": "action_recorded", "rehearsal_id": rehearsal_id, "seq": seq,
            "action_type": action_type, "safe": record["safe"],
            "violation_kinds": [v["kind"] for v in record["evaluation"]["violations"]],
            "message": (
                f"动作 #{seq} {action_type} 登记 {len(record['phases'])} 阶段，"
                f"验证{'通过' if record['safe'] else '拒绝（存在阶段露出/越界）'}"
            ),
        })
        return record

    # --------------------------------------------------------------- approvals
    def create_approval(self, rehearsal_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        rehearsal = self.store.require("rehearsals", rehearsal_id, label="rehearsal")
        venue = self.get_venue(rehearsal["venue_id"])
        actions = rehearsal["actions"]
        if not actions:
            raise BusinessRuleError("rehearsal has no actions to approve yet")
        from_seq = body.get("from_seq", 0)
        to_seq = body.get("to_seq", len(actions) - 1)
        if not geo.is_int(from_seq) or not geo.is_int(to_seq):
            raise ValidationError("from_seq/to_seq must be integers")
        if not (0 <= from_seq <= to_seq < len(actions)):
            raise ValidationError(
                f"seq range must satisfy 0 <= from_seq <= to_seq < {len(actions)}"
            )
        grant = body.get("grant", "segment")
        if grant not in ("segment", "to_boundary"):
            raise ValidationError("grant must be 'segment' or 'to_boundary'")
        slice_actions = actions[from_seq:to_seq + 1]

        evaluations = [evaluate_action(a, venue) for a in slice_actions]
        unsafe = [
            {"seq": a["seq"], "violations": ev["violations"]}
            for a, ev in zip(slice_actions, evaluations) if not ev["safe"]
        ]
        if unsafe:
            raise BusinessRuleError(
                "approval rejected: one or more actions fail stage-by-stage protection; "
                "a safe endpoint is not sufficient",
                details={"unsafe_actions": unsafe},
            )

        required = required_shield_cells(slice_actions, venue)
        approval_id = new_id("ap")
        action_seqs = [a["seq"] for a in slice_actions]
        start_pose = (
            rehearsal["initial_pose"] if from_seq == 0
            else actions[from_seq - 1]["to_pose"]
        )
        end_pose = actions[to_seq]["to_pose"]
        approval: dict[str, Any] = {
            "id": approval_id,
            "rehearsal_id": rehearsal_id,
            "venue_id": rehearsal["venue_id"],
            "board_id": rehearsal["board_id"],
            "created_at": now_iso(),
            "label": str(body.get("label") or f"approval {approval_id}"),
            "grant": grant,
            "from_seq": from_seq,
            "to_seq": to_seq,
            "action_seqs": action_seqs,
            "status": "approved",
            "policy_id": POLICY_ID,
            "policy_version": POLICY_VERSION,
            "policy": policy_descriptor(),
            "curtain_fingerprint": self._fingerprint(venue["curtains"]),
            "required_shield_cells": required,
            "lock_ids": [],
            "start_pose": dict(start_pose),
            "end_pose": dict(end_pose),
        }
        if grant == "to_boundary":
            approval["boundary"] = {
                "at_seq": to_seq,
                "pose": dict(end_pose),
                "next_seq": to_seq + 1 if to_seq + 1 < len(actions) else None,
                "requires_curtain_recheck": True,
                "message": "仅批准到该边界；继续前必须重新核对帘位并重新批准",
            }

        lock_shields = body.get("lock_shields", True)
        if lock_shields and required:
            lock = {
                "id": new_id("lock"),
                "venue_id": venue["id"],
                "cells": required,
                "source": "approval",
                "approval_id": approval_id,
                "label": f"locked occlusion for {approval_id}",
                "status": "locked",
                "created_at": now_iso(),
            }
            self.store.put("locks", lock["id"], lock)
            approval["lock_ids"].append(lock["id"])
            self.store.append_event({
                "kind": "lock_added", "venue_id": venue["id"], "lock_id": lock["id"],
                "approval_id": approval_id, "cells": required,
                "message": f"为可播放段 {approval_id} 锁住遮挡格 {required}",
            })

        self.store.put("approvals", approval_id, approval)
        protection = evaluate_curtain_change(
            venue, [approval], {rehearsal["id"]: rehearsal},
            [lk for lk in self.store.list("locks") if lk.get("venue_id") == venue["id"]],
        )
        self.store.append_event({
            "kind": "approval_granted", "approval_id": approval_id,
            "rehearsal_id": rehearsal_id, "grant": grant,
            "action_seqs": action_seqs, "venue_id": venue["id"],
            "required_shield_cells": required, "lock_ids": approval["lock_ids"],
            "protection_publication": protection,
            "message": f"批准 {approval_id}（{grant}，动作 {action_seqs}）并公布保护口径",
        })
        approval["protection"] = protection
        return approval

    def get_approval(self, approval_id: str) -> dict[str, Any]:
        return self.store.require("approvals", approval_id, label="approval")

    def list_approvals(self, rehearsal_id: str | None = None) -> list[dict[str, Any]]:
        approvals = self.store.list("approvals")
        if rehearsal_id is not None:
            approvals = [a for a in approvals if a.get("rehearsal_id") == rehearsal_id]
        approvals.sort(key=lambda a: a.get("created_at", ""))
        return approvals

    def offline_bundle(self, approval_id: str) -> dict[str, Any]:
        approval = self.get_approval(approval_id)
        rehearsal = self.store.require("rehearsals", approval["rehearsal_id"], label="rehearsal")
        venue = self.get_venue(approval["venue_id"])
        board = self.get_board(approval["board_id"])
        actions = [rehearsal["actions"][seq] for seq in approval["action_seqs"]]
        locks = [self.store.get("locks", lid) for lid in approval.get("lock_ids", [])]
        locks = [lk for lk in locks if lk is not None]
        bundle = {
            "bundle_version": 1,
            "approval": {k: v for k, v in approval.items() if k != "protection"},
            "policy": policy_descriptor(),
            "venue": {
                "id": venue["id"], "name": venue["name"], "rows": venue["rows"],
                "cols": venue["cols"], "visible": venue["visible"],
                "curtains_at_approval": venue["curtains"],
                "curtain_fingerprint": approval.get("curtain_fingerprint"),
            },
            "board": {"id": board["id"], "name": board["name"],
                      "cells": board["cells"], "rotation_steps": board["rotation_steps"]},
            "rehearsal": {"id": rehearsal["id"], "name": rehearsal["name"],
                          "initial_pose": rehearsal["initial_pose"]},
            "actions": actions,
            "required_shield_cells": approval.get("required_shield_cells", []),
            "locks": locks,
            "offline_instructions": (
                "此包包含逐阶段覆盖证书与保护口径，排练端可断联照做；"
                "逐动作回执在重连后提交 /api/replays/{replay_id}/steps。"
            ),
        }
        bundle["checksum"] = canonical_checksum(bundle)
        return bundle

    # ------------------------------------------------------------------ replays
    def create_replay(self, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        approval_id = body.get("approval_id")
        if not isinstance(approval_id, str):
            raise ValidationError("body.approval_id is required")
        approval = self.get_approval(approval_id)
        replay = {
            "id": new_id("rp"),
            "approval_id": approval_id,
            "rehearsal_id": approval["rehearsal_id"],
            "client_id": str(body.get("client_id") or "offline-terminal"),
            "note": body.get("note"),
            "status": "open",
            "steps": [],
            "summary": None,
            "created_at": now_iso(),
        }
        self.store.put("replays", replay["id"], replay)
        self.store.append_event({
            "kind": "replay_created", "replay_id": replay["id"],
            "approval_id": approval_id,
            "message": f"为批准 {approval_id} 建立逐动作回放 {replay['id']}",
        })
        return replay

    def get_replay(self, replay_id: str) -> dict[str, Any]:
        replay = self.store.require("replays", replay_id, label="replay")
        return self._replay_view(replay)

    def list_replays(self) -> list[dict[str, Any]]:
        return [self._replay_view(r) for r in self.store.list("replays")]

    def add_replay_step(self, replay_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValidationError("request body must be a JSON object")
        replay = self.store.require("replays", replay_id, label="replay")
        approval = self.get_approval(replay["approval_id"])
        rehearsal = self.store.require("rehearsals", replay["rehearsal_id"], label="rehearsal")
        venue = self.get_venue(approval["venue_id"])
        seq = body.get("seq")
        if not geo.is_int(seq):
            raise ValidationError("body.seq must be an integer")
        if seq not in approval["action_seqs"]:
            raise ValidationError(
                f"seq {seq} is not part of approval {approval['id']} seqs {approval['action_seqs']}"
            )
        if any(step["seq"] == seq for step in replay["steps"]):
            raise ConflictError(f"replay {replay_id} already has a receipt for seq {seq}")
        action = rehearsal["actions"][seq]
        evaluation = evaluate_action(action, venue)
        step = {
            "seq": seq,
            "submitted_at": now_iso(),
            "client_reached_pose": body.get("client_reached_pose"),
            "note": body.get("note"),
            "curtain_fingerprint_at_verification": self._fingerprint(venue["curtains"]),
            "verification": {
                "safe": evaluation["safe"],
                "violations": evaluation["violations"],
                "phase_evaluations": evaluation["phase_evaluations"],
            },
            "status": "valid" if evaluation["safe"] else "blocked",
            "server_reached_pose": action["to_pose"] if evaluation["safe"] else None,
        }
        replay["steps"].append(step)
        replay["steps"].sort(key=lambda s: s["seq"])
        replay["summary"] = self._replay_summary(replay, approval, rehearsal)
        self.store.put("replays", replay_id, replay)
        if step["status"] == "blocked":
            self.store.append_event({
                "kind": "replay_step_blocked", "replay_id": replay_id, "seq": seq,
                "violations": evaluation["violations"],
                "last_valid_pose": replay["summary"]["last_valid_pose"],
                "message": f"回放动作 #{seq} 在当前帘位下阶段验证失败，停在真实最后有效姿态",
            })
        else:
            self.store.append_event({
                "kind": "replay_step_recorded", "replay_id": replay_id, "seq": seq,
                "message": f"回放动作 #{seq} 逐动作留存并通过复核",
            })
        return {"step": step, "summary": replay["summary"]}

    def close_replay(self, replay_id: str) -> dict[str, Any]:
        replay = self.store.require("replays", replay_id, label="replay")
        approval = self.get_approval(replay["approval_id"])
        rehearsal = self.store.require("rehearsals", replay["rehearsal_id"], label="rehearsal")
        replay["summary"] = self._replay_summary(replay, approval, rehearsal)
        replay["status"] = "closed"
        replay["closed_at"] = now_iso()
        self.store.put("replays", replay_id, replay)
        self.store.append_event({
            "kind": "replay_closed", "replay_id": replay_id,
            "completed": replay["summary"]["completed"],
            "last_valid_seq": replay["summary"]["last_valid_seq"],
            "last_valid_pose": replay["summary"]["last_valid_pose"],
            "message": (
                f"回放关闭：completed={replay['summary']['completed']}，"
                f"真实最后有效姿态={replay['summary']['last_valid_pose']}"
            ),
        })
        return self._replay_view(replay)

    # ------------------------------------------------------------- internals
    @staticmethod
    def _fingerprint(curtains: list[list[int]]) -> str:
        from .policy import curtain_fingerprint
        return curtain_fingerprint(curtains)

    @staticmethod
    def _validate_pose(pivot_raw: Any, orientation_raw: Any) -> tuple[tuple[int, int], int]:
        pivot = geo.validate_cell(pivot_raw, name="pose.pivot")
        orientation = 0 if orientation_raw is None else orientation_raw
        if not geo.is_int(orientation) or not (0 <= orientation <= 3):
            raise ValidationError("pose.orientation must be an integer in 0..3")
        return pivot, orientation

    def _build_phases(self, board, pose, action_type, steps_raw, rows: int, cols: int):
        """Preview-only builder returning (phases, to_pivot, to_orientation)."""
        pivot, orientation = pose
        to_pivot, to_orientation, delta = geo.apply_action_pose(
            {"pivot": list(pivot), "orientation": orientation}, action_type
        )
        if action_type in geo.TURN_ACTIONS:
            steps = geo.validate_steps(steps_raw or board.get("rotation_steps"))
            phases = geo.build_turn_phases(
                [tuple(c) for c in board["cells"]], pivot, orientation,
                geo.TURN_ACTIONS[action_type], steps, rows, cols,
            )
        else:
            phases = geo.build_move_phases(
                [tuple(c) for c in board["cells"]], pivot, orientation, delta, rows, cols
            )
        return phases, to_pivot, to_orientation

    def _build_action_phases(self, board, pose, action_type, steps_raw, venue):
        pivot, orientation = pose
        to_pivot, to_orientation, delta = geo.apply_action_pose(
            {"pivot": list(pivot), "orientation": orientation}, action_type
        )
        if action_type in geo.TURN_ACTIONS:
            steps = geo.validate_steps(steps_raw or board.get("rotation_steps"))
            phases = geo.build_turn_phases(
                [tuple(c) for c in board["cells"]], pivot, orientation,
                geo.TURN_ACTIONS[action_type], steps,
                venue["rows"], venue["cols"],
            )
        else:
            phases = geo.build_move_phases(
                [tuple(c) for c in board["cells"]], pivot, orientation, delta,
                venue["rows"], venue["cols"],
            )
        return phases, to_pivot, to_orientation, delta

    def _rehearsal_view(self, rehearsal: dict[str, Any]) -> dict[str, Any]:
        view = dict(rehearsal)
        view["action_count"] = len(rehearsal.get("actions", []))
        return view

    def _replay_view(self, replay: dict[str, Any]) -> dict[str, Any]:
        view = dict(replay)
        if view.get("summary") is None:
            try:
                approval = self.store.get("approvals", replay["approval_id"])
                rehearsal = self.store.get("rehearsals", replay["rehearsal_id"])
                if approval and rehearsal:
                    view["summary"] = self._replay_summary(replay, approval, rehearsal)
            except Exception:
                view["summary"] = None
        return view

    @staticmethod
    def _replay_summary(
        replay: dict[str, Any], approval: dict[str, Any], rehearsal: dict[str, Any]
    ) -> dict[str, Any]:
        steps_by_seq = {s["seq"]: s for s in replay.get("steps", [])}
        ordered_seqs = list(approval["action_seqs"])
        last_valid_seq: int | None = None
        stop_reason = "all_steps_verified"
        blocked_seqs: list[int] = []
        performed_seqs: list[int] = []
        for seq in ordered_seqs:
            step = steps_by_seq.get(seq)
            if step is None:
                stop_reason = "awaiting_step_receipt"
                break
            performed_seqs.append(seq)
            if step.get("status") != "valid":
                blocked_seqs.append(seq)
                stop_reason = f"protection_blocked_at_seq_{seq}"
                break
            last_valid_seq = seq
        if stop_reason == "all_steps_verified":
            completed = True
        else:
            completed = False
        if last_valid_seq is None:
            last_valid_pose = dict(rehearsal["initial_pose"])
        else:
            last_valid_pose = dict(rehearsal["actions"][last_valid_seq]["to_pose"])
        planned_final_pose = dict(rehearsal["actions"][ordered_seqs[-1]]["to_pose"])
        boundary_pose = None
        if approval.get("grant") == "to_boundary":
            boundary_pose = dict(approval.get("boundary", {}).get("pose") or approval["end_pose"])
        return {
            "completed": completed,
            "stop_reason": stop_reason,
            "approval_grant": approval.get("grant"),
            "ordered_seqs": ordered_seqs,
            "performed_seqs": performed_seqs,
            "blocked_seqs": blocked_seqs,
            "last_valid_seq": last_valid_seq,
            "last_valid_pose": last_valid_pose,
            "planned_final_pose": planned_final_pose,
            "boundary_pose": boundary_pose,
            "true_final_pose": last_valid_pose,
            "note": (
                "true_final_pose is the last pose reached through stages that passed "
                "verification; a stop at an approval boundary is not completion."
            ),
        }
