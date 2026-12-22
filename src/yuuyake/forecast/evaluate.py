"""把推测存档和标签按事件对齐，算出各方法的成绩。所有方法、版本都用这一个口径比。

- 事件键：``(camera_id, event_date, event)``；
- 每个事件取一次发布：在指定时效区间内、离事件最近的那次（same-day: 0–12 小时，day-ahead: 12–36 小时）；
  同一发布时刻有原始和重做两份存档时取一份（issue.best_per_issue）；
- 方法：``方法.气象模型``（yuuyake.ecmwf_ifs、…），加上只看云量的 naive.ecmwf_ifs，见 methods.flat；
  2026-12-22 以前的存档还有 MSM（jma_msm）和两模型平均（avg），照样列出，样本数各自计；
- 标签：视觉大模型标签，同一事件取最后写入的一条（重标后以新手册为准），只用 ``usable`` 为真的；
  同一事件有多个模型的标签时，按 ``--label-model`` 选一个；
- 相机：默认只用参与统计的相机（网页上的手动开关优先，其次相机档案，见 labeling.profile），
  ``--all-cameras`` 时全用；
- 指标：
  - Spearman：各方法自己的指数与 0–4 级标签的秩相关（各方法刻度不同，只比排序）；
  - AUC：区分「≥1 级」与「0 级」、「≥2 级」与「<2 级」的能力（0.5 = 随机）；
  - MAE：换算成 0–4 级后与标签的平均绝对误差，和「永远说 0 级」的误差并列（大多数事件是 0 级，
    只看 MAE 会让总说 0 的方法显得最好）；
  - 以及样本数、标签里 ≥2 级的比例（基础率）。
同一天气系统下的相机高度相关，有效样本远少于事件数；这里先报点估计，置信区间以后按日期分组自助法补上。
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from yuuyake.forecast.issue import load_archives
from yuuyake.forecast.methods import flat
from yuuyake.labeling import profile

LEADS = {"same-day": (0.0, 12.0), "day-ahead": (12.0, 36.0)}


def load_labels(data_dir: Path, model: str | None = None) -> dict[tuple, dict]:
    """每个事件最后写入的标签（不管能不能用）。"""
    root = Path(data_dir) / "labels" / "vlm"
    out: dict[tuple, dict] = {}
    if not root.exists():
        return out
    for path in sorted(root.glob("[0-9]*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if not rec.get("label") or (model and rec["model"] != model):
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


def evaluate(data_dir: Path, lead: str = "day-ahead", label_model: str | None = None, all_cameras: bool = False) -> dict:
    latest = load_labels(data_dir, label_model)
    profiles = profile.ProfileStore(data_dir).latest()
    flags = profile.load_human_flags(data_dir)
    unusable = sum(1 for r in latest.values() if not r["label"].get("usable"))
    labels = {k: r for k, r in latest.items() if r["label"].get("usable")}
    excluded = set()
    if not all_cameras:
        excluded = {k for k in labels if not profile.included(k[0], profiles, flags)}
        labels = {k: r for k, r in labels.items() if k not in excluded}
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
            "auc_grade_ge1": auc(xs, [y >= 1 for y in ys]),
            "auc_grade_ge2": auc(xs, [y >= 2 for y in ys]),
            "mae_grade": round(sum(abs(r[1] - r[2]) for r in graded) / len(graded), 3) if graded else None,
            "mae_always_0": round(sum(r[2] for r in graded) / len(graded), 3) if graded else None,
        }
    grades = [labels[k]["label"]["grade"] for k in keys]
    return {
        "lead": lead,
        "label_model": label_model,
        "all_cameras": all_cameras,
        "events_unusable": unusable,
        "events_excluded_camera": len(excluded),
        "cameras_excluded": sorted({k[0] for k in excluded}),
        "events_labeled": len(labels),
        "events_forecast": len(forecasts),
        "events_matched": len(keys),
        "days": len({k[1] for k in keys}),
        "base_rate_grade_ge1": round(sum(g >= 1 for g in grades) / len(grades), 3) if grades else None,
        "base_rate_grade_ge2": round(sum(g >= 2 for g in grades) / len(grades), 3) if grades else None,
        "methods": methods,
    }
