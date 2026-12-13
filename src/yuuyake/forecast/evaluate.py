"""把推测存档和标签按事件对齐，算出各方法的成绩。所有方法、版本都用这一个口径比。

- 事件键：``(camera_id, event_date, event)``；
- 每个事件取一次发布：在指定时效区间内、离事件最近的那次（same-day: 0–12 小时，day-ahead: 12–36 小时）；
  同一发布时刻有原始和重做两份存档时取一份（issue.best_per_issue）；
- 方法：``方法.气象模型``（yuuyake.jma_msm、…、sunsetglow.avg），加上只看云量的 naive.avg，见 methods.flat；
- 标签：视觉大模型标签里 ``usable`` 为真的；同一事件有多个模型的标签时，按 ``--label-model`` 选一个；
- 指标：
  - Spearman：各方法自己的指数与 0–4 级标签的秩相关（各方法刻度不同，只比排序）；
  - AUC：区分「≥2 级」与「<2 级」的能力；
  - MAE：换算成 0–4 级后与标签的平均绝对误差；
  - 以及样本数、标签里 ≥2 级的比例（基础率）。
同一天气系统下的相机高度相关，有效样本远少于事件数；这里先报点估计，置信区间以后按日期分组自助法补上。
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from yuuyake.forecast.issue import load_archives
from yuuyake.forecast.methods import flat

LEADS = {"same-day": (0.0, 12.0), "day-ahead": (12.0, 36.0)}


def load_labels(data_dir: Path, model: str | None = None) -> dict[tuple, dict]:
    root = Path(data_dir) / "labels" / "vlm"
    out: dict[tuple, dict] = {}
    if not root.exists():
        return out
    for path in sorted(root.glob("[0-9]*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            label = rec.get("label")
            if not label or not label.get("usable") or (model and rec["model"] != model):
                continue
            out[(rec["camera_id"], rec["event_date"], rec["event"])] = rec  # 同键后写的覆盖先写的
    return out


def load_forecasts(data_dir: Path, lead: str) -> dict[tuple, dict]:
    lo, hi = LEADS[lead]
    best: dict[tuple, dict] = {}
    for doc in load_archives(data_dir):
        for ev in doc["events"]:
            if not lo <= ev["lead_h"] < hi:
                continue
            key = (ev["camera_id"], ev["event_date"], ev["event"])
            if key not in best or ev["lead_h"] < best[key]["lead_h"]:
                best[key] = ev
    return best


def predictions(ev: dict) -> dict[str, tuple[float | None, int | None]]:
    """{方法.模型: (指数, 0–4 级)}。"""
    return {k: (v.get("value"), v.get("grade")) for k, v in flat(ev).items()}


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx) ** 0.5
    vy = sum((b - my) ** 2 for b in ry) ** 0.5
    return None if vx == 0 or vy == 0 else round(cov / (vx * vy), 3)


def auc(scores: list[float], positive: list[bool]) -> float | None:
    pos = [s for s, p in zip(scores, positive, strict=True) if p]
    neg = [s for s, p in zip(scores, positive, strict=True) if not p]
    if not pos or not neg:
        return None
    ranks = _ranks(scores)
    rank_pos = sum(r for r, p in zip(ranks, positive, strict=True) if p)
    return round((rank_pos - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)), 3)


def evaluate(data_dir: Path, lead: str = "day-ahead", label_model: str | None = None) -> dict:
    labels = load_labels(data_dir, label_model)
    forecasts = load_forecasts(data_dir, lead)
    keys = sorted(set(labels) & set(forecasts))
    by_method: dict[str, list[tuple]] = defaultdict(list)
    for key in keys:
        grade = labels[key]["label"]["grade"]
        for method, (value, g) in predictions(forecasts[key]).items():
            if value is not None:
                by_method[method].append((value, g, grade))
    methods = {}
    for method, rows in sorted(by_method.items()):
        xs, ys = [r[0] for r in rows], [r[2] for r in rows]
        graded = [r for r in rows if r[1] is not None]
        methods[method] = {
            "n": len(rows),
            "spearman": spearman(xs, ys),
            "auc_grade_ge2": auc(xs, [y >= 2 for y in ys]),
            "mae_grade": round(sum(abs(r[1] - r[2]) for r in graded) / len(graded), 3) if graded else None,
        }
    grades = [labels[k]["label"]["grade"] for k in keys]
    return {
        "lead": lead,
        "label_model": label_model,
        "events_labeled": len(labels),
        "events_forecast": len(forecasts),
        "events_matched": len(keys),
        "days": len({k[1] for k in keys}),
        "base_rate_grade_ge2": round(sum(g >= 2 for g in grades) / len(grades), 3) if grades else None,
        "methods": methods,
    }
