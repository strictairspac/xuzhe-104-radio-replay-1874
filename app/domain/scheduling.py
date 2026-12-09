from dataclasses import dataclass
from functools import lru_cache
from collections import Counter


def integer(value, label, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{label}超出范围")
    return value


def labels(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 12:
        raise ValueError("主题或地区须使用文本列表")
    if any(not isinstance(value, str) or not 1 <= len(value.strip()) <= 40 for value in values):
        raise ValueError("主题或地区格式无效")
    return frozenset(value.strip().casefold() for value in values)


@dataclass(frozen=True)
class Program:
    key: str
    series: str
    starts: int
    expires: int
    length: int
    value: int
    hits: tuple
    receipt: str

    @classmethod
    def parse(cls, row, hits):
        start = integer(row["starts"], "生效分钟", 0, 10080)
        expires = integer(row["expires"], "截止分钟", start + 1, 10080)
        length = integer(row["minutes"], "节目时长", 1, 120)
        value = integer(row["value"], "编辑推荐值", 0, 1000)
        if not isinstance(row["series"], str) or not row["series"] or not isinstance(row["receipt"], str):
            raise ValueError("缺少节目序列或许可凭证")
        return cls(row["id"], row["series"], start, expires, length, value, tuple(sorted(hits)), row["receipt"])

    def weight(self, begin, policy):
        slack = self.expires - begin - self.length
        urgent = policy["urgent_gain"] if slack <= policy["urgent_within"] else 0
        return self.value + policy["topic_gain"] * len(self.hits) + urgent


def arrange(pool, begin, budget, policy):
    per_series = integer(policy["max_per_series"], "系列配额", 1, 3)
    # Earliest-deadline ordering produces a feasible order for the selected set.
    # Rights that start later are not eligible at the current cutover minute.
    all_programs = tuple(sorted(pool, key=lambda item: (item.expires, item.key)))
    total = len(all_programs)

    @lru_cache(maxsize=None)
    def best(index, used, counted):
        if index == total:
            return 0, 0, ()
        worst = best(index + 1, used, counted)
        item = all_programs[index]
        series = Counter(dict(counted))
        end = begin + used + item.length
        if used + item.length > budget or end > item.expires or series[item.series] >= per_series:
            return worst
        series[item.series] += 1
        score, span, selected = best(index + 1, used + item.length, tuple(sorted(series.items())))
        candidate = score + item.weight(begin + used, policy), span + item.length, (item.key, *selected)
        return min((worst, candidate), key=lambda row: (-row[0], -row[1], row[2]))

    _, _, ids = best(0, 0, ())
    lookup = {item.key: item for item in all_programs}
    return [lookup[key] for key in ids]
