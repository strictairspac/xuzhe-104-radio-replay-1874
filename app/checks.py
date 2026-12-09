"""Pre-release duty checks: fixed samples plus the weekly spot query set.

The duty desk used to count every submitted query row, so rerunning a passing
query inflated the ratio and cherry-picking passing rows looked like a full
hit.  This module evaluates two named cohorts:

* ``fixed``  - the immutable built-in ``DEMOS`` fixed samples (固定样例);
* ``spot``   - the week's spot-check rows supplied by the caller (本周抽查),
               up to :data:`SPOT_LIMIT`;

legacy ``examples`` rows stay available as their own cohort.  Every cohort is
deduplicated by the canonical check row (query plus its expected top item): a
check row rerun any number of times is evaluated and counted once, so the
displayed ratio is stable under replays.  Every ratio carries the label of the
cohort it was computed from.
"""

from app.domain.contracts import DEMOS
from app.errors import BusinessError
from app.jsoncodec import dump, object_value
from app.search import context_for, execute

#: The weekly spot check always carries at most 2000 query rows.
SPOT_LIMIT = 2000

#: Legacy ad-hoc example rows keep the same outer limit as the intake batch.
EXAMPLE_LIMIT = SPOT_LIMIT

FIXED_GROUP = "fixed"
SPOT_GROUP = "spot"
EXAMPLES_GROUP = "examples"

FIXED_LABEL = "固定样例"
SPOT_LABEL = "本周抽查"
EXAMPLES_LABEL = "提交查询行"

#: Payload fields accepted for the weekly spot cohort.  The canonical name is
#: ``spot_checks``; the aliases keep alternate desk integrations working.
SPOT_FIELDS = (
    "spot_checks",
    "spot_examples",
    "spot_cases",
    "spot_queries",
    "spot_rows",
    "weekly_spot_checks",
    "weekly_spot",
    "audit_checks",
    "audit_queries",
    "check_queries",
    "duty_checks",
    "duty_check",
    "query_rows",
    "queries",
    "checks",
    "spot",
    "samples",
)

_EXPECTED_KEYS = ("expected", "expected_top_id", "expected_top", "top", "expect")
_QUERY_KEYS = ("query", "q")


def canonical_query(query):
    """Stable identity for a query object (key order independent)."""
    return dump(query)


def canonical_case(query, expected):
    """Identity of a check row: the query together with its expected top item.

    A rerun resubmits the same ``[query, expected]`` row and collapses.  The
    same query asserted against two different expected ids is two different
    check cases and is still counted separately.
    """
    return dump([query, expected])


def _expected_value(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise BusinessError("Expected item ID must be a string or null")


def parse_pair_row(raw, where):
    """Parse the historical ``[query, expected_top_id]`` row shape."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise BusinessError(f"{where} must be a [query, expected_top_id] row")
    query, expected = raw
    query = object_value(query, "example query")
    return query, _expected_value(expected)


def parse_spot_row(raw, where):
    """Parse a spot row in pair, object or bare-query form."""
    if isinstance(raw, dict):
        query = None
        for key in _QUERY_KEYS:
            if key in raw:
                query = raw[key]
                break
        if query is None:
            # The object itself is the query (region/topics/...).
            query = raw
        expected = None
        for key in _EXPECTED_KEYS:
            if key in raw:
                expected = raw[key]
                break
        query = object_value(query, "spot query")
        return query, _expected_value(expected)
    return parse_pair_row(raw, where)


def _validate_rows(raw, limit, label):
    if not isinstance(raw, (list, tuple)) or not 1 <= len(raw) <= limit:
        raise BusinessError(f"Supply between 1 and {limit} {label}")
    return raw


def run_group(rows, policy, actor, current, raw_rows, *, group, label,
              parser=parse_pair_row, limit=SPOT_LIMIT):
    """Evaluate one cohort, deduplicated by canonical check row.

    Returns a compact group report.  ``matched``/``total`` describe unique
    check rows only; ``rows``/``duplicates`` expose the raw submission shape so
    reruns are visible without affecting the ratio.
    """
    raw_rows = _validate_rows(raw_rows, limit, label)
    unique = {}
    order = []
    for index, raw in enumerate(raw_rows):
        query, expected = parser(raw, f"{label} row {index + 1}")
        identity = canonical_case(query, expected)
        if identity not in unique:
            unique[identity] = (query, expected)
            order.append(identity)

    cases = []
    matched = 0
    for identity in order:
        query, expected = unique[identity]
        result = execute(query, rows, policy, context_for(actor, current, query))
        actual = result["items"][0]["id"] if result["items"] else None
        passed = actual == expected
        matched += int(passed)
        cases.append({"expected": expected, "actual": actual, "pass": passed})

    total = len(order)
    return {
        "group": group,
        "key": group,
        "label": label,
        "title": f"{label}（按去重后的唯一查询行计命中比例）",
        "rows": len(raw_rows),
        "unique": total,
        "unique_rows": total,
        "duplicates": len(raw_rows) - total,
        "matched": matched,
        "total": total,
        "ratio": (matched / total) if total else None,
        "hit_rate": (matched / total) if total else None,
        "passed": matched == total,
        "cases": cases,
    }


def _ratio_text(group):
    ratio = group["ratio"]
    percent = "—" if ratio is None else f"{ratio * 100:.1f}%"
    return f"{group['matched']}/{group['total']}（{percent}）"


def compose_summary(groups, primary_key):
    """Human-readable statement that always names the ratio's cohort."""
    primary = groups[primary_key]
    parts = [
        f"本次命中比例 {_ratio_text(primary)}，计算组为「{primary['label']}」"
        f"（按 {primary['unique']} 条去重后唯一查询行计，"
        f"重复重跑 {primary['duplicates']} 行不重复计入）。"
    ]
    if FIXED_GROUP in groups:
        fixed = groups[FIXED_GROUP]
        parts.append(
            f"固定样例（内置回归集）{_ratio_text(fixed)}；"
            f"固定样例任一条未中即禁止发布。"
        )
    spot = groups.get(SPOT_GROUP)
    if spot is not None and primary_key != SPOT_GROUP:
        parts.append(f"本周抽查 {_ratio_text(spot)}，比例按「{spot['label']}」组内去重查询计算。")
    elif spot is not None:
        parts.append(f"本周抽查比例按「{spot['label']}」组内去重查询计算。")

    fixed = groups.get(FIXED_GROUP)
    other = spot or groups.get(EXAMPLES_GROUP)
    if fixed is not None and other is not None and fixed["passed"] != other["passed"]:
        parts.append(
            f"注意：固定样例与抽查结果不一致——固定样例"
            f"{'全部命中' if fixed['passed'] else '存在未命中'}，"
            f"「{other['label']}」组"
            f"{'全部命中' if other['passed'] else '存在未命中'}；"
            "两组比例分别只按各自组内的唯一查询计算，不可合并解读。"
        )
    return "".join(parts)


def spot_payload(payload):
    """Return ``(field_name, raw_rows)`` for the first spot field present."""
    for field in SPOT_FIELDS:
        if field in payload and payload[field] is not None:
            return field, payload[field]
    return None, None


def build_duty_report(*, rows, policy, actor, current, payload):
    """Build the full fixed + submitted + spot duty report.

    The legacy top-level ``matched``/``total``/``cases`` stay anchored to the
    caller's primary cohort (``examples`` when supplied, otherwise ``spot``,
    otherwise the fixed samples) so older clients keep working.
    """
    payload = payload if isinstance(payload, dict) else {}
    require_match = payload.get("require_match", False)
    if type(require_match) is not bool:
        raise BusinessError("require_match must be boolean")

    groups = {}
    fixed = run_group(rows, policy, actor, current, list(DEMOS),
                      group=FIXED_GROUP, label=FIXED_LABEL,
                      parser=parse_pair_row, limit=len(DEMOS))
    groups[FIXED_GROUP] = fixed

    primary_key = FIXED_GROUP
    examples_raw = payload.get("examples")
    if examples_raw is not None:
        examples = run_group(rows, policy, actor, current, examples_raw,
                             group=EXAMPLES_GROUP, label=EXAMPLES_LABEL,
                             parser=parse_pair_row, limit=EXAMPLE_LIMIT)
        groups[EXAMPLES_GROUP] = examples
        primary_key = EXAMPLES_GROUP

    spot_field, spot_raw = spot_payload(payload)
    if spot_raw is not None:
        spot = run_group(rows, policy, actor, current, spot_raw,
                         group=SPOT_GROUP, label=SPOT_LABEL,
                         parser=parse_spot_row, limit=SPOT_LIMIT)
        spot["source_field"] = spot_field
        groups[SPOT_GROUP] = spot
        if primary_key == FIXED_GROUP:
            primary_key = SPOT_GROUP

    primary = groups[primary_key]
    report = {
        # Backward-compatible primary cohort view.
        "matched": primary["matched"],
        "total": primary["total"],
        "cases": primary["cases"],
        "ratio": primary["ratio"],
        "hit_rate": primary["ratio"],
        "ratio_group": primary["group"],
        "ratio_label": primary["label"],
        "ratio_basis": {
            "group": primary["group"],
            "label": primary["label"],
            "matched": primary["matched"],
            "total": primary["total"],
            "ratio": primary["ratio"],
            "unique_queries": primary["unique"],
            "unique_rows": primary["unique"],
            "raw_rows": primary["rows"],
            "duplicate_rows": primary["duplicates"],
            "deduped": True,
            "note": "命中比例按本组去重后的唯一查询行计算；同一条查询行重跑不重复计入",
        },
        # Named cohorts with explicit provenance for every ratio.
        "groups": groups,
        "cohorts": groups,
        "ratio_summary": [
            {"group": key, "label": group["label"], "matched": group["matched"],
             "total": group["total"], "ratio": group["ratio"],
             "unique": group["unique"], "duplicates": group["duplicates"]}
            for key, group in groups.items()
        ],
        "checks": primary["cases"],
        "fixed": fixed,
        "fixed_samples": fixed,
        # The explicit spot cohort wins; when only legacy ``examples`` rows were
        # submitted they are the desk's submitted spot set and serve as the
        # top-level spot view as well.
        "spot": groups.get(SPOT_GROUP) or groups.get(EXAMPLES_GROUP),
        "spot_checks": groups.get(SPOT_GROUP) or groups.get(EXAMPLES_GROUP),
        "examples": groups.get(EXAMPLES_GROUP),
        "examples_group": groups.get(EXAMPLES_GROUP),
        "fixed_passed": fixed["passed"],
        "fixed_total": fixed["total"],
        "fixed_matched": fixed["matched"],
        "spot_passed": groups[SPOT_GROUP]["passed"] if SPOT_GROUP in groups else None,
        # The hard release gate is the fixed cohort; require_match additionally
        # gates the primary submitted cohort when the caller asks for it.
        "release_allowed": bool(fixed["passed"] and (not require_match or primary["passed"])),
        "summary": compose_summary(groups, primary_key),
    }
    return report
