"""三种推测方法的登记：页面上的名字、版本、等级换算，以及把新旧两种存档格式统一成「方法 × 气象模型」。

- yuuyake：本站基线（forecast/baseline.py），分层云量的经验公式；
- skyglow：按 Skyglow 的方法独立复现（forecast/skyglow.py），物理分项 + 原作者在上海标定的岭回归；
- sunsetglow：按 sunsetglow 的方法独立复现（forecast/sunsetglow.py），沿太阳方位的截面光线追踪。

每种方法在每个气象模型上各给一个结果：``value`` 是方法自己的连续指数（刻度各不相同，
只用来排序和算 AUC），``grade`` 是换算到本站 0–4 级的等级。
2026-12-22 起只用 ECMWF 发布。更早的存档里还有 MSM（jma_msm）的结果，这时另给 ``avg``：两个模型的指数取平均后
再换算等级。只有一个模型时不给 ``avg``，免得评估时把两种口径混在一起。
"""

from __future__ import annotations

from statistics import mean

from yuuyake.forecast import baseline, skyglow, sunsetglow

METHODS = {
    # 键: (页面上的名字, 当前版本, 指数 → 0–4 级)
    "yuuyake": ("本站基线", baseline.VERSION, baseline.grade_of),
    "skyglow": ("Skyglow 式", skyglow.VERSION, skyglow.grade_of),
    "sunsetglow": ("sunsetglow 式", sunsetglow.VERSION, sunsetglow.grade_of),
}
MODEL_KEYS = ("jma_msm", "ecmwf_ifs")
AVG = "avg"
NAIVE = "naive"
NAIVE_THRESHOLDS = (0.10, 0.25, 0.45, 0.65)  # 只看云量的对照自己的分档，不随本站基线改版


def event_guesses(ev: dict) -> dict[str, dict[str, dict]]:
    """{方法: {气象模型: {value, grade, ...}}}。schema 1 的存档只有本站基线 v0（scores 字段）。"""
    if "guesses" in ev:
        return ev["guesses"]
    out: dict[str, dict] = {}
    for model, s in (ev.get("scores") or {}).items():
        out.setdefault("yuuyake", {})[model] = {
            "value": s.get("glow"),
            "grade": s.get("grade"),
            **{k: s.get(k) for k in ("canvas", "path_clear", "view", "naive")},
        }
    return out


def average(method: str, per_model: dict[str, dict]) -> dict:
    values = [v["value"] for v in per_model.values() if v and v.get("value") is not None]
    if not values:
        return {"value": None, "grade": None, "spread": None}
    grades = [v["grade"] for v in per_model.values() if v and v.get("grade") is not None]
    m = mean(values)
    return {
        "value": round(m, 3),
        "grade": METHODS[method][2](m),
        "spread": (max(grades) - min(grades)) if len(grades) > 1 else None,
    }


def flat(ev: dict) -> dict[str, dict]:
    """平铺成 ``方法.模型``：yuuyake.ecmwf_ifs、…，再加只看云量的 naive.ecmwf_ifs；存档里有两个模型时另给各自的 avg。"""
    guesses = event_guesses(ev)
    out: dict[str, dict] = {}
    for method in METHODS:
        per = {m: v for m, v in (guesses.get(method) or {}).items() if m in MODEL_KEYS}
        if not per:
            continue
        for model, v in per.items():
            out[f"{method}.{model}"] = v
        if len(per) > 1:
            out[f"{method}.{AVG}"] = average(method, per)
    naive = {m: v["naive"] for m, v in (guesses.get("yuuyake") or {}).items() if m in MODEL_KEYS and v and v.get("naive") is not None}
    if len(naive) > 1:
        naive[AVG] = mean(naive.values())
    for model, n in naive.items():
        out[f"{NAIVE}.{model}"] = {"value": round(n, 3), "grade": sum(n >= t for t in NAIVE_THRESHOLDS)}
    return out


def versions(doc: dict) -> dict[str, str]:
    """存档里各方法的版本。schema 1 只有本站基线。"""
    if doc.get("schema", 1) >= 2:
        return dict(doc.get("methods") or {})
    return {"yuuyake": doc.get("method") or "baseline-v0"}
