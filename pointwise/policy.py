"""Published protection criterion (the "保护口径") for the rehearsal service.

The system itself chooses and publishes one deterministic criterion,
``phase-cover-occlusion`` v1:

* A stage cell is **audience-visible** when it belongs to the venue's
  registered ``visible`` area and has **no curtain panel** registered on it.
* At every registered stage of every action, every cardboard-covered cell
  must either lie outside the visible area (backstage/hidden) or carry a
  curtain.  A covered cell outside the 8x8 map is a separate hard violation.
* An action is safe only when **all** its stages pass — stopping on a safe
  endpoint never excuses an exposed intermediate stage.
* The shield cells an approved segment needs locked are
  ``R = union over all stages of covered cells ∩ visible area``.  Every one
  of those cells must keep a curtain for the whole playable segment.
* After a curtain adjustment the system re-evaluates every approval against
  the frozen per-stage coverage certificates and publishes a verdict:
  ``continue`` (every approved action still passes) or ``adjust_curtain``
  (some stage would expose; the response names the required curtain cells
  and the longest still-valid prefix / true last valid pose).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from .geometry import ACTION_TYPES

POLICY_ID = "pointwise-phase-cover-occlusion"
POLICY_VERSION = "1.0.0"
POLICY_NAME = "逐阶段全覆盖遮挡口径"


def policy_descriptor() -> dict[str, Any]:
    return {
        "policy_id": POLICY_ID,
        "version": POLICY_VERSION,
        "name": POLICY_NAME,
        "principle": (
            "Each action is verified at every registered stage. A covered cell "
            "is protected iff it is outside the registered visible area or has a "
            "curtain at the same cell."
        ),
        "stage_model": {
            "turn": "quarter turn sampled into rotation_steps+1 stages "
                    "(default 4 sub-steps -> 0/22.5/45/67.5/90 degrees); "
                    "coverage is positive-area rasterisation of the rotated cell squares",
            "move": "cardinal translation registered at start, half-shift and end stages",
        },
        "safe_action_rule": "all phases must have zero exposed and zero out-of-map cells",
        "required_shield_rule": (
            "required_shield_cells(segment) = sorted union of covered cells that "
            "belong to the visible area across every stage of every segment action"
        ),
        "curtain_change_decisions": {
            "continue": "all evaluated approved actions remain safe under the new curtain set",
            "adjust_curtain": (
                "at least one approved action has an exposed/out-of-map stage; the "
                "publication returns missing curtain cells and the longest valid prefix"
            ),
        },
        "offline_invariant": (
            "Every action in an approval bundle carries a frozen per-stage coverage "
            "certificate. Playback step ingestion re-verifies the certificate against "
            "the current curtain layout; a blocked step keeps the replay's last valid "
            "pose and never reports the planned endpoint as reached."
        ),
        "action_types": list(ACTION_TYPES),
        "max_grid": 8,
    }


def cell_key(cell: Iterable[int]) -> tuple[int, int]:
    r, c = cell
    return int(r), int(c)


def curtain_fingerprint(curtains: Iterable[Iterable[int]]) -> str:
    cells = sorted(cell_key(c) for c in curtains)
    payload = json.dumps(cells, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def evaluate_action(action: dict[str, Any], venue: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one stored action record against a venue's current layout."""
    visible = {cell_key(c) for c in venue.get("visible", [])}
    curtains = {cell_key(c) for c in venue.get("curtains", [])}
    rows = int(venue["rows"])
    cols = int(venue["cols"])

    phase_results: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for phase in action.get("phases", []):
        covered = [cell_key(c) for c in phase.get("covered_cells", [])]
        outside_map = [
            c for c in covered if not (0 <= c[0] < rows and 0 <= c[1] < cols)
        ]
        exposed = [c for c in covered if c in visible and c not in curtains]
        phase_safe = not exposed and not outside_map
        result = {
            "index": phase["index"],
            "t": phase.get("t"),
            "angle_deg": phase.get("angle_deg"),
            "safe": phase_safe,
            "covered_cells": [list(c) for c in covered],
            "exposed_cells": [list(c) for c in exposed],
            "outside_stage_cells": [list(c) for c in outside_map],
        }
        phase_results.append(result)
        if exposed:
            violations.append(
                {
                    "kind": "exposed",
                    "phase_index": phase["index"],
                    "angle_deg": phase.get("angle_deg"),
                    "cells": [list(c) for c in exposed],
                    "message": (
                        f"stage {phase['index']} ({phase.get('angle_deg')}°) exposes "
                        f"visible uncurtained cell(s) {[list(c) for c in exposed]}"
                    ),
                }
            )
        if outside_map:
            violations.append(
                {
                    "kind": "outside_stage",
                    "phase_index": phase["index"],
                    "angle_deg": phase.get("angle_deg"),
                    "cells": [list(c) for c in outside_map],
                    "message": (
                        f"stage {phase['index']} covers cell(s) outside the "
                        f"{rows}x{cols} map: {[list(c) for c in outside_map]}"
                    ),
                }
            )

    safe = not violations
    return {
        "action_seq": action.get("seq"),
        "action_type": action.get("type"),
        "safe": safe,
        "phase_evaluations": phase_results,
        "violations": violations,
    }


def required_shield_cells(actions: list[dict[str, Any]], venue: dict[str, Any]) -> list[list[int]]:
    """Union of covered visible cells across all stages of the given actions."""
    visible = {cell_key(c) for c in venue.get("visible", [])}
    required: set[tuple[int, int]] = set()
    for action in actions:
        for phase in action.get("phases", []):
            for raw in phase.get("covered_cells", []):
                cell = cell_key(raw)
                if cell in visible:
                    required.add(cell)
    return [list(c) for c in sorted(required)]


def _pose_dict(pivot: tuple[int, int], orientation: int) -> dict[str, Any]:
    return {"pivot": [pivot[0], pivot[1]], "orientation": orientation}


def pose_after_seq(rehearsal: dict[str, Any], seq: int | None) -> dict[str, Any]:
    """Return the pose reached after action ``seq``; ``None`` -> initial pose."""
    if seq is None:
        init = rehearsal["initial_pose"]
        return _pose_dict(cell_key(init["pivot"]), int(init.get("orientation", 0)))
    action = rehearsal["actions"][seq]
    return {
        "pivot": list(action["to_pose"]["pivot"]),
        "orientation": int(action["to_pose"]["orientation"]),
    }


def evaluate_approval(
    approval: dict[str, Any],
    rehearsal: dict[str, Any],
    venue: dict[str, Any],
) -> dict[str, Any]:
    """Re-evaluate an approval's frozen action certificates under a layout."""
    curtains = {cell_key(c) for c in venue.get("curtains", [])}
    visible = {cell_key(c) for c in venue.get("visible", [])}
    seqs = list(approval["action_seqs"])
    per_action: list[dict[str, Any]] = []
    safe_prefix: list[int] = []
    first_unsafe: int | None = None
    missing: set[tuple[int, int]] = set()

    for seq in seqs:
        action = rehearsal["actions"][seq]
        evaluation = evaluate_action(action, venue)
        per_action.append(
            {
                "seq": seq,
                "type": action["type"],
                "safe": evaluation["safe"],
                "violations": evaluation["violations"],
            }
        )
        if evaluation["safe"] and first_unsafe is None:
            safe_prefix.append(seq)
        if not evaluation["safe"] and first_unsafe is None:
            first_unsafe = seq
        # Cells the approval's segment needs but the current layout lacks.
        for shield in approval.get("required_shield_cells", []):
            key = cell_key(shield)
            if key in visible and key not in curtains:
                missing.add(key)

    all_safe = first_unsafe is None
    last_valid_seq = safe_prefix[-1] if safe_prefix else None
    return {
        "approval_id": approval["id"],
        "grant": approval.get("grant"),
        "action_seqs": seqs,
        "all_actions_safe": all_safe,
        "per_action": per_action,
        "safe_prefix_seqs": safe_prefix,
        "first_unsafe_seq": first_unsafe,
        "last_valid_seq": last_valid_seq,
        "last_valid_pose": pose_after_seq(rehearsal, last_valid_seq),
        "planned_final_pose": pose_after_seq(rehearsal, seqs[-1]) if seqs else rehearsal["initial_pose"],
        "missing_curtain_cells": [list(c) for c in sorted(missing)],
        "required_shield_cells": approval.get("required_shield_cells", []),
        "verdict": "continue" if all_safe else "adjust_curtain",
    }


def evaluate_curtain_change(
    venue: dict[str, Any],
    approvals: list[dict[str, Any]],
    rehearsals_by_id: dict[str, dict[str, Any]],
    locks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Publish the protection decision for a new curtain layout."""
    fingerprints = curtain_fingerprint(venue.get("curtains", []))
    approval_results = []
    aggregate_missing: set[tuple[int, int]] = set()
    breached = False
    for approval in approvals:
        rehearsal = rehearsals_by_id.get(approval["rehearsal_id"])
        if rehearsal is None:
            continue
        result = evaluate_approval(approval, rehearsal, venue)
        approval_results.append(result)
        if result["verdict"] == "adjust_curtain":
            breached = True
            aggregate_missing.update(cell_key(c) for c in result["missing_curtain_cells"])

    # Lock conflicts: registered lock cells no longer curtained.
    curtains = {cell_key(c) for c in venue.get("curtains", [])}
    lock_conflicts: list[dict[str, Any]] = []
    for lock in locks or []:
        if lock.get("status") == "released":
            continue
        missing_locked = [
            list(c) for c in lock.get("cells", []) if cell_key(c) not in curtains
        ]
        if missing_locked:
            lock_conflicts.append(
                {
                    "lock_id": lock["id"],
                    "source": lock.get("source"),
                    "approval_id": lock.get("approval_id"),
                    "missing_cells": missing_locked,
                }
            )
    if lock_conflicts:
        breached = True
        for conflict in lock_conflicts:
            aggregate_missing.update(cell_key(c) for c in conflict["missing_cells"])

    verdict = "adjust_curtain" if breached else "continue"
    if verdict == "continue":
        summary = (
            "新帘位下所有已批准动作的全部阶段仍受保护，保护口径维持，"
            "可按批准段断联播放并继续排练。"
        )
    else:
        summary = (
            "新帘位会使已批准动作的某些阶段露出；按公布口径须改帘至"
            f" {sorted(aggregate_missing)} 或只播放到最后有效姿态边界后重新核对批准。"
        )
    return {
        "policy": policy_descriptor(),
        "curtain_fingerprint": fingerprints,
        "verdict": verdict,
        "summary": summary,
        "required_curtains": [list(c) for c in sorted(aggregate_missing)],
        "lock_conflicts": lock_conflicts,
        "approvals": approval_results,
    }


def canonical_checksum(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
