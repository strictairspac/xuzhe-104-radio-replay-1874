from collections import Counter

from .scheduling import Program, arrange, integer, labels


def evaluate(query, records, policy, context):
    region = query.get("region")
    if not isinstance(region, str) or not region.strip():
        raise ValueError("须指定授权地区")
    region = region.strip().casefold()
    topics = labels(query.get("topics"))
    begin = integer(query.get("air_minute"), "接棒分钟", 0, 10079)
    budget = integer(query.get("minutes"), "编排预算", 1, 120)
    limit = integer(policy["max_pool"], "候选上限", 1, 16)
    exclusions = Counter()
    pool = []
    for row in records:
        try:
            if row.get("status") != "cleared":
                exclusions["paused"] += 1
                continue
            if region not in labels(row["regions"]):
                exclusions["no_territorial_rights"] += 1
                continue
            item = Program.parse(row, topics & labels(row["topics"]))
            if item.starts > begin or item.expires < begin + item.length:
                exclusions["rights_window"] += 1
                continue
            if item.length > budget:
                exclusions["too_long"] += 1
                continue
            pool.append(item)
        except (KeyError, TypeError, ValueError):
            exclusions["input_quarantine"] += 1
    pool.sort(key=lambda item: (-item.weight(begin, policy), item.expires, item.key))
    chosen = arrange(pool[:limit], begin, budget, policy)
    result = []
    minute = begin
    for item in chosen:
        end = minute + item.length
        result.append({"id": item.key, "series": item.series, "starts": minute, "ends": end,
                       "rights_until": item.expires, "receipt": item.receipt, "hits": list(item.hits),
                       "urgency": item.expires - end, "weight": item.weight(minute, policy)})
        minute = end
    return {"items": result, "excluded": dict(exclusions), "unfilled": budget - (minute - begin),
            "shortlist_truncated": len(pool) > limit, "policy_edition": policy["edition"]}
