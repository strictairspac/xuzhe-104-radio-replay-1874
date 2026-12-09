import re

from app import inventory, policies, releases
from app.checks import (EXAMPLES_GROUP, FIXED_GROUP, SPOT_GROUP, build_duty_report,
                        spot_payload)
from app.domain.contracts import DEMOS
from app.errors import BusinessError, Conflict
from app.jsoncodec import digest, integer, object_value, dump, load


CHECKSUM = re.compile(r"[0-9a-f]{64}")


def _snapshot(db):
    snapshot = inventory.rows_at_head(db)
    return [row[2] for row in snapshot], inventory.change_number(db), inventory.snapshot_digest(snapshot)


def _signature(policy, revision, generation, high_water, checksum, payload, report):
    # The signature binds the exact submitted cohorts and their evaluated
    # unique cases, so swapping rows after a preview fails the CAS compare.
    spot_field, spot_rows = spot_payload(payload)
    return digest({
        "policy": policy,
        "revision": revision,
        "generation": generation,
        "high_water": high_water,
        "checksum": checksum,
        "examples": payload.get("examples") if payload.get("examples") is not None else DEMOS,
        "spot_field": spot_field,
        "spot_checks": spot_rows,
        "checks": report["cases"],
        "groups": {key: group["cases"] for key, group in report["groups"].items()},
    })


def _draft(actor, generation, revision, policy, snapshot, payload):
    rows, high_water, checksum = snapshot
    report = build_duty_report(rows=rows, policy=policy, actor=actor,
                               current={"revision": revision, "generation": generation},
                               payload=payload)
    signature = _signature(policy, revision, generation, high_water, checksum, payload, report)
    return {**report, "generation": generation, "revision": revision, "high_water": high_water,
            "checksum": checksum, "preview_checksum": signature}


def record_run(db, actor, kind, report):
    """Persist one duty-check result.

    Called inside the request transaction for previews and successful
    publishes.  A gate failure rolls that transaction back; the service layer
    re-records the failed report in its own transaction so the check result
    survives the rejected release.
    """
    groups = report.get("groups", {})
    fixed = groups.get(FIXED_GROUP) or {}
    spot = groups.get(SPOT_GROUP) or groups.get(EXAMPLES_GROUP) or {}
    db.execute(
        "INSERT INTO check_runs(actor,kind,revision,generation,high_water,checksum,"
        "fixed_matched,fixed_total,spot_matched,spot_total,passed,summary,report) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (actor, kind, report.get("revision", 0), report.get("generation", 0),
         report.get("high_water", 0), report.get("checksum", ""),
         fixed.get("matched", 0), fixed.get("total", 0),
         spot.get("matched", 0), spot.get("total", 0),
         1 if report.get("release_allowed") else 0,
         report.get("summary", ""), dump(report)),
    )


def list_runs(db, after=0, limit=50):
    rows = db.execute(
        "SELECT id,actor,kind,revision,generation,high_water,checksum,"
        "fixed_matched,fixed_total,spot_matched,spot_total,passed,summary,report,created "
        "FROM check_runs WHERE id>? ORDER BY id DESC LIMIT ?",
        (integer(after, "after", 0), integer(limit, "limit", 1, 100)),
    ).fetchall()
    runs = []
    for row in rows:
        item = dict(row)
        item["passed"] = bool(item["passed"])
        item["report"] = load(item.pop("report"))
        runs.append(item)
    next_after = runs[-1]["id"] if runs else after
    return {"runs": runs, "after": after, "next_after": next_after}


def preview(db, actor, payload):
    payload = object_value(payload)
    current = releases.active(db) or {"generation": 0, "revision": 0}
    revision = payload.get("revision", current["revision"])
    return _draft(actor, current["generation"], revision, policies.get(db, revision),
                  _snapshot(db), payload)


# Alias for integrations that name the duty evaluation "check".
check = preview


def _expect(body, field, actual):
    if field not in body:
        return
    expected = body[field]
    if field == "expected_high_water":
        expected = integer(expected, field)
    elif not isinstance(expected, str) or not CHECKSUM.fullmatch(expected):
        raise BusinessError(f"{field} must be a lowercase SHA-256 digest")
    if actual != expected:
        raise Conflict("Draft changed after preview", details={field.removeprefix("expected_"): actual})


def _gate_failure(report, group_key, message, reason):
    group = report["groups"][group_key]
    failures = [case for case in group["cases"] if not case["pass"]]
    return Conflict(message, details={
        "reason": reason,
        "group": group_key,
        "label": group["label"],
        "matched": group["matched"],
        "total": group["total"],
        "ratio": group["ratio"],
        "failures": failures,
        "groups": report["groups"],
        "summary": report["summary"],
        "report": report,
    })


def publish(db, actor, body):
    current = releases.require_generation(db, body.get("expected_generation")) or {"generation": 0}
    revision = integer(body.get("revision"), "revision", 1)
    require_match = body.get("require_match", False)
    if type(require_match) is not bool:
        raise BusinessError("require_match must be boolean")
    snapshot = _snapshot(db)
    _, high_water, checksum = snapshot
    _expect(body, "expected_high_water", high_water)
    _expect(body, "expected_checksum", checksum)
    policy = policies.get(db, revision)
    # The report always covers the immutable fixed samples and every submitted
    # cohort (legacy examples and/or the 2000-row weekly spot set), deduplicated.
    report = _draft(actor, current["generation"], revision, policy, snapshot, body)
    _expect(body, "expected_preview_checksum", report["preview_checksum"])

    fixed = report["groups"][FIXED_GROUP]
    if not fixed["passed"]:
        # Hard gate: one missing fixed sample never reaches production, even if
        # every cherry-picked spot row passes.
        raise _gate_failure(
            report, FIXED_GROUP,
            "固定样例核对存在未命中查询，禁止发布（fixed sample checks failed）",
            "fixed_samples_failed")

    if require_match:
        primary_key = report["ratio_group"]
        primary = report["groups"][primary_key]
        if primary["matched"] != primary["total"]:
            raise _gate_failure(
                report, primary_key, "Draft failed requested release checks",
                "requested_checks_failed")

    record_run(db, actor.name, "publish", report)
    return releases.publish(db, revision, body["expected_generation"], actor.name)
