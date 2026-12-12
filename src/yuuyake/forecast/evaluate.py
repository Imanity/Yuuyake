"""把预报存档和标签按事件对齐，算出各方法的成绩。所有模型版本都用这一个口径比。

- 事件键：``(camera_id, event_date, event)``；
- 每个事件取一次发布：在指定时效区间内、离事件最近的那次（same-day: 0–12 小时，day-ahead: 12–36 小时）；
- 标签：视觉大模型标签里 ``usable`` 为真的；同一事件有多个模型的标签时，按 ``--label-model`` 选一个；
- 指标：
  - Spearman：预报指数与 0–4 级标签的秩相关；
  - AUC：区分「≥2 级」与「<2 级」的能力；
  - Brier：只对给出概率的方法（多模式平均的 ≥2 级模式占比）；
  - 以及样本数、标签里 ≥2 级的比例（基础率）。
同一天气系统下的相机高度相关，有效样本远少于事件数；这里先报点估计，置信区间以后按日期分组自助法补上。
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from yuuyake.forecast.issue import read_archive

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
    root = Path(data_dir) / "derived" / "forecast"
    for path in sorted(root.glob("*/*.json.gz")) if root.exists() else []:
        doc = read_archive(path)
        for ev in doc["events"]:
            if not lo <= ev["lead_h"] < hi:
                continue
            key = (ev["camera_id"], ev["event_date"], ev["event"])
            if key not in best or ev["lead_h"] < best[key]["lead_h"]:
                best[key] = ev
    return best


def predictions(ev: dict) -> dict[str, float | None]:
    out = {f"v0:{m}": s.get("glow") for m, s in ev["scores"].items()}
    out["v0:ensemble"] = ev["ensemble"].get("glow")
    naive = [s.get("naive") for s in ev["scores"].values() if s.get("naive") is not None]
    out["naive-cloud-cover"] = sum(naive) / len(naive) if naive else None
    return out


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
    by_method: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))
    probs, outcomes = [], []
    for key in keys:
        grade = labels[key]["label"]["grade"]
        for method, value in predictions(forecasts[key]).items():
            if value is not None:
                by_method[method][0].append(value)
                by_method[method][1].append(grade)
        p = forecasts[key]["ensemble"].get("p_grade_ge2")
        if p is not None:
            probs.append(p)
            outcomes.append(1.0 if grade >= 2 else 0.0)
    methods = {}
    for method, (xs, ys) in sorted(by_method.items()):
        methods[method] = {
            "n": len(xs),
            "spearman": spearman(xs, ys),
            "auc_grade_ge2": auc(xs, [y >= 2 for y in ys]),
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
        "brier_ensemble_p_ge2": round(sum((p - o) ** 2 for p, o in zip(probs, outcomes, strict=True)) / len(probs), 4)
        if probs
        else None,
        "methods": methods,
    }
