"""命令行入口：``python -m yuuyake <命令>``（部署环境用 ``PYTHONPATH=src``，无需安装）。

  collect run        常驻采集（systemd 服务）
  collect once       立即跑一轮（调试）
  collect backfill   按 URL 补采已结束窗口中缺失的帧
  collect stats      统计已采集数据并估算硬盘占用
  collect prune      按保留策略删除过期原图（常驻服务每天自动执行）
  catalog build-jma  从气象厅重建相机目录
  catalog list       列出相机及朝向
  forecast issue     发布一次推测（本站基线、Skyglow 式、sunsetglow 式 × MSM、ECMWF）并存档
  forecast backfill  按历史发布时刻补算推测（只用当时已可用的模式运行）
  forecast redo      方法改版后重算旧的发布（另存，原存档保留）
  forecast show      查看最近一次发布的结果
  forecast evaluate  按事件对齐预报存档与标签，比较各方法的成绩
  label run          用 Claude Code（订阅）给最近几天未标注的事件打分（定时任务）
  label show         查看某天的标签
  web serve          网页（推测、回顾、看板），默认 127.0.0.1:8797
  windows            查看某天各相机的采集窗口
  status             查询运行中采集器的健康状态
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

from yuuyake import __version__
from yuuyake.settings import Settings, load_settings
from yuuyake.timeutil import JST, jst_date, utcnow


class _JournalFormatter(logging.Formatter):
    """在 systemd 下给每行加 ``<N>`` 优先级前缀，journald 据此记录级别，Dashboard 可按级别过滤。"""

    _PRIO = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4, logging.ERROR: 3, logging.CRITICAL: 2}

    def format(self, record: logging.LogRecord) -> str:
        return f"<{self._PRIO.get(record.levelno, 6)}>{super().format(record)}"


def setup_logging(verbose: bool = False) -> None:
    handler = logging.StreamHandler(sys.stderr)
    if os.environ.get("JOURNAL_STREAM"):
        handler.setFormatter(_JournalFormatter("%(name)s: %(message)s"))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[handler], force=True)


def _client(settings: Settings, max_rps: float | None = None):
    from yuuyake.httpclient import HttpClient

    return HttpClient(settings.user_agent, max_rps=max_rps or settings.max_rps, timeout_s=settings.timeout_s)


def _cameras(settings: Settings, codes: list[str] | None = None):
    from yuuyake import catalog
    from yuuyake.sources import jma_volcam

    cams = catalog.load_catalog(settings.catalog_path(jma_volcam.SOURCE), settings.overrides_path(jma_volcam.SOURCE))
    return catalog.select(cams, include=codes or settings.include, exclude=settings.exclude)


def _parse_date(text: str) -> date:
    return date.fromisoformat(text)


def cmd_collect_run(args, settings: Settings) -> int:
    from yuuyake.collector.service import run_service

    return run_service(settings)


def cmd_collect_once(args, settings: Settings) -> int:
    from yuuyake.collector.service import Collector
    from yuuyake.collector.status import Status
    from yuuyake.collector.store import FrameStore

    now = datetime.fromisoformat(args.at).astimezone(JST) if args.at else utcnow()
    store = FrameStore(settings.data_dir)
    collector = Collector(settings, _cameras(settings, args.camera), _client(settings), store, Status(settings))
    result = collector.run_cycle(now)
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    store.close()
    return 0 if not result.errors else 1


def cmd_collect_backfill(args, settings: Settings) -> int:
    from yuuyake.collector.backfill import backfill
    from yuuyake.collector.store import FrameStore

    if args.date:
        days = [_parse_date(d) for d in args.date]
    else:
        today = jst_date(utcnow())
        days = [today - timedelta(days=i) for i in range(args.days - 1, -1, -1)]
    store = FrameStore(settings.data_dir)
    summary = backfill(
        settings,
        _cameras(settings, args.camera),
        _client(settings, settings.backfill_max_rps),
        store,
        days,
        events=args.event,
    )
    store.close()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_collect_stats(args, settings: Settings) -> int:
    from yuuyake.collector.stats import storage_report
    from yuuyake.collector.store import FrameStore

    store = FrameStore(settings.data_dir)
    report = storage_report(store, settings, _cameras(settings))
    store.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_collect_prune(args, settings: Settings) -> int:
    from yuuyake.collector.store import FrameStore

    days = settings.raw_retention_days if args.days is None else args.days
    if days <= 0:
        print("保留天数为 0：不删除任何原图")
        return 0
    store = FrameStore(settings.data_dir)
    result = store.purge_raw(days, jst_date(utcnow()), dry_run=args.dry_run)
    store.close()
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_catalog_build(args, settings: Settings) -> int:
    from yuuyake.sources import jma_volcam

    doc = jma_volcam.build_catalog(_client(settings), page_delay_s=args.delay)
    out = args.out or settings.catalog_path(jma_volcam.SOURCE)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    n_img = sum(1 for c in doc["cameras"] if c["has_images"])
    print(f"wrote {out}: {len(doc['cameras'])} cameras, {n_img} with images")
    return 0


def cmd_catalog_list(args, settings: Settings) -> int:
    from yuuyake import catalog
    from yuuyake.sources import jma_volcam

    cams = catalog.load_catalog(settings.catalog_path(jma_volcam.SOURCE), settings.overrides_path(jma_volcam.SOURCE))
    for c in cams:
        if args.facing and c.facing != args.facing:
            continue
        bearing = f"{c.bearing_deg:5.1f}" if c.bearing_deg is not None else "  -  "
        flag = "" if c.enabled and c.image_dir else " [停用/无图]"
        checked = f"{c.facing_checked}/{c.check_confidence}" if c.facing_checked else "-"
        print(f"{c.code}  {bearing}°  geo={c.facing_geo or '-':5s}  checked={checked:16s}  {c.name}{flag}")
    return 0


def _forecast_api(settings: Settings, cfg):
    from yuuyake.forecast.openmeteo import OpenMeteo

    # Open-Meteo 的限额按调用计（每个坐标 1 次），由 OpenMeteo 按响应头节流；这里只限制请求间隔
    return OpenMeteo(_client(settings, max_rps=0.5), chunk=cfg.chunk)


def _budget_ok(settings: Settings, cfg, estimate: float, now: datetime) -> tuple[bool, str]:
    """补算和重做不能挤占当天剩下的定时发布：已用 + 本次 + 剩余定时发布 × 本次 ≤ daily_budget（UTC 日）。"""
    from yuuyake.forecast.issue import spent_on

    day = now.astimezone(timezone.utc).date()
    spent = spent_on(settings.data_dir, day.isoformat())
    slots = [datetime(day.year, day.month, day.day, h, tzinfo=timezone.utc) for h in (4, 16)]  # 13:00、01:00 JST
    reserve = estimate * sum(1 for t in slots if t > now)
    ok = spent + estimate + reserve <= cfg.daily_budget
    msg = f"今天（UTC {day}）已用约 {spent:.0f} 次，本次约 {estimate:.0f} 次，给之后的定时发布留 {reserve:.0f} 次，上限 {cfg.daily_budget:.0f}"
    return ok, msg


def _report(doc: dict, path) -> None:
    print(f"{doc['issued_utc']} {doc['kind']}: {len(doc['events'])} 个事件，{doc.get('calls', 0):.0f} 次调用 → {path}")
    for fam, meta in doc["models"].items():
        for feed, m in (meta.get("feeds") or {}).items():
            outside = f" (+{m['outside']} 个在模式范围外，未请求)" if m.get("outside") else ""
            print(
                f"  {fam:10s} {feed:6s} {m.get('model', ''):13s} run={m.get('run_utc') or '-':20s} "
                f"points={m.get('points', 0):5d}{outside} {m.get('error') or ''}"
            )
    if doc.get("aod"):
        print(f"  aerosol           points={doc['aod'].get('points', 0):5d} {doc['aod'].get('error') or ''}")


def _issue_one(settings: Settings, cfg, cameras, api, issue_utc, force: bool, *, scheduled: bool = False) -> int:
    from yuuyake.forecast.issue import (
        archive_path,
        estimate_calls,
        issue_forecast,
        record_usage,
        write_archive,
    )

    path = archive_path(settings.data_dir, issue_utc)
    if path.exists() and not force:
        print(f"已存在，跳过：{path}")
        return 0
    if not scheduled:
        est = estimate_calls(cameras, settings, cfg, issue_utc)["calls"]
        ok, msg = _budget_ok(settings, cfg, est, utcnow())
        if not ok:
            print(f"Open-Meteo 额度不够，跳过 {issue_utc:%Y-%m-%dT%H:%MZ}：{msg}", file=sys.stderr)
            return 2
    doc = issue_forecast(cameras, settings, cfg, api, issue_utc)
    path = write_archive(settings.data_dir, doc)
    record_usage(settings.data_dir, doc, "issue" if scheduled else "backfill")
    _report(doc, path)
    failed = [m for m, meta in doc["models"].items() if meta.get("error")]
    return 1 if len(failed) == len(doc["models"]) and doc["events"] else 0


def cmd_forecast_issue(args, settings: Settings) -> int:
    from yuuyake.forecast.issue import estimate_calls, load_forecast_config

    cfg = load_forecast_config(args.forecast_config)
    cameras = _cameras(settings, args.camera)
    issue_utc = datetime.fromisoformat(args.at) if args.at else utcnow()
    if args.dry_run:
        print(json.dumps(estimate_calls(cameras, settings, cfg, issue_utc), indent=2))
        return 0
    return _issue_one(settings, cfg, cameras, _forecast_api(settings, cfg), issue_utc, args.force, scheduled=not args.at)


def cmd_forecast_backfill(args, settings: Settings) -> int:
    from yuuyake.forecast.issue import issue_times, load_forecast_config

    cfg = load_forecast_config(args.forecast_config)
    cameras = _cameras(settings, args.camera)
    api = _forecast_api(settings, cfg)
    day, end = _parse_date(args.start), _parse_date(args.end)
    rc = 0
    while day <= end:
        for t in issue_times(day, args.times.split(",")):
            if t > utcnow():
                continue
            r = _issue_one(settings, cfg, cameras, api, t, args.force)
            if r == 2:
                print(f"本次共 {api.budget.spent:.0f} 次调用；额度用完，停在这里", file=sys.stderr)
                return 2
            rc |= r
        day += timedelta(days=1)
    print(f"本次共 {api.budget.spent:.0f} 次调用")
    return rc


def cmd_forecast_redo(args, settings: Settings) -> int:
    """方法改版后重算旧的发布：发布时刻不变，另存为 .redo.json.gz，原存档保留。"""
    from dataclasses import replace

    from yuuyake.forecast.issue import (
        archive_paths,
        best_per_issue,
        estimate_calls,
        issue_forecast,
        load_forecast_config,
        read_archive,
        record_usage,
        rescore_baseline,
        write_archive,
    )
    from yuuyake.forecast.methods import METHODS, versions

    cfg = load_forecast_config(args.forecast_config)
    wanted = tuple(args.methods.split(",")) if args.methods else cfg.methods
    unknown = [m for m in wanted if m not in METHODS]
    if unknown:
        print(f"未知方法：{unknown}", file=sys.stderr)
        return 2
    lo, hi = args.since.replace("-", ""), (args.until or "9999-12-31").replace("-", "")
    docs = best_per_issue([read_archive(p) for p in archive_paths(settings.data_dir) if lo <= p.parent.name <= hi])
    cameras = _cameras(settings)
    api = None
    rc = 0
    for doc in docs:
        have = versions(doc)
        todo = [m for m in wanted if have.get(m) != METHODS[m][1]]
        if not todo:
            continue
        issued = datetime.fromisoformat(doc["issued_utc"].replace("Z", "+00:00"))
        only_baseline = set(todo) <= {"yuuyake"} and all("inputs" in e for e in doc["events"]) and set(have) <= {"yuuyake"}
        if only_baseline:
            print(f"{doc['issued_utc']}: 用存档里的输入重算本站基线（不调用 Open-Meteo）")
            if not args.dry_run:
                new = rescore_baseline(doc)
                path = write_archive(settings.data_dir, new, redo=True)
                print(f"  → {path}")
            continue
        sub_cfg = replace(cfg, methods=tuple(m for m in cfg.methods if m in set(wanted) | set(have)))
        est = estimate_calls(cameras, settings, sub_cfg, issued)["calls"]
        ok, msg = _budget_ok(settings, cfg, est, utcnow())
        print(f"{doc['issued_utc']}: 重做 {', '.join(sub_cfg.methods)}，约 {est:.0f} 次调用。{msg}")
        if args.dry_run:
            continue
        if not ok:
            print("  额度不够，停在这里；明天再跑同一条命令会接着做", file=sys.stderr)
            return 2
        api = api or _forecast_api(settings, cfg)
        new = issue_forecast(cameras, settings, sub_cfg, api, issued)
        new["redo_of"] = {"created_utc": doc.get("created_utc"), "kind": doc.get("kind"), "methods": have}
        path = write_archive(settings.data_dir, new, redo=True)
        record_usage(settings.data_dir, new, "redo")
        _report(new, path)
        rc |= 1 if all(m.get("error") for m in new["models"].values()) else 0
    return rc


def _grade_cell(values: dict, key: str) -> str:
    v = (values.get(key) or {}).get("grade")
    return "-" if v is None else str(v)


def cmd_forecast_show(args, settings: Settings) -> int:
    from yuuyake.forecast.issue import latest_archive, read_archive
    from yuuyake.forecast.methods import METHODS, flat, versions

    path = latest_archive(settings.data_dir, _parse_date(args.date) if args.date else None)
    if path is None:
        print("还没有预报存档", file=sys.stderr)
        return 1
    doc = read_archive(path)
    names = {c.id: c for c in _cameras(settings)}
    print(f"{path.name}  发布 {doc['issued_utc']}  ({doc['kind']})  " + "  ".join(f"{k}={v}" for k, v in versions(doc).items()))
    rows = [e for e in doc["events"] if not args.event or e["event"] == args.event]
    rows.sort(key=lambda e: -((flat(e).get("yuuyake.avg") or {}).get("value") or -1))
    for e in rows[: args.top]:
        cam = names.get(e["camera_id"])
        f = flat(e)
        when = datetime.fromisoformat(e["event_utc"].replace("Z", "+00:00")).astimezone(JST)
        cells = "  ".join(f"{m[:4]} {_grade_cell(f, m + '.jma_msm')}/{_grade_cell(f, m + '.ecmwf_ifs')}" for m in METHODS)
        print(f"{e['code']} {e['event']:7s} {when:%m-%d %H:%M}  {cells}  {cam.name if cam else ''}")
    print("每格是 MSM/ECMWF 的等级（0–4）")
    print(f"来源：{doc['attribution']}")
    return 0


def cmd_forecast_evaluate(args, settings: Settings) -> int:
    from yuuyake.forecast.evaluate import evaluate

    print(json.dumps(evaluate(settings.data_dir, args.lead, args.label_model, args.all_cameras), ensure_ascii=False, indent=2))
    return 0


def cmd_label_run(args, settings: Settings) -> int:
    from yuuyake.collector.store import FrameStore
    from yuuyake.labeling import vlm
    from yuuyake.timeutil import utcnow

    cfg = vlm.load_label_config(args.label_config)
    days = args.date or vlm.recent_days(utcnow(), cfg.lookback_days)
    runner = vlm.ClaudeCode(cfg, settings.data_dir / "state" / "label-cwd")
    store = FrameStore(settings.data_dir)
    try:
        out = vlm.run_labels(
            runner,
            store,
            vlm.LabelStore(settings.data_dir),
            _cameras(settings, args.camera),
            days,
            cfg,
            limit=args.limit,
            dry_run=args.dry_run,
            relabel=args.relabel,
        )
    finally:
        store.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if out["stopped"] and "consecutive failures" in out["stopped"] else 0


def cmd_label_profile(args, settings: Settings) -> int:
    from yuuyake.collector.store import FrameStore
    from yuuyake.labeling import profile, vlm

    cfg = vlm.load_label_config(args.label_config)
    runner = profile.profile_runner(cfg, settings.data_dir / "state" / "label-cwd")
    store = FrameStore(settings.data_dir)
    try:
        out = profile.run_profiles(
            runner,
            store,
            vlm.LabelStore(settings.data_dir),
            profile.ProfileStore(settings.data_dir),
            _cameras(settings, args.camera),
            cfg,
            limit=args.limit,
            dry_run=args.dry_run,
            redo=args.redo,
        )
    finally:
        store.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if out["stopped"] and "consecutive failures" in out["stopped"] else 0


def cmd_label_profiles(args, settings: Settings) -> int:
    from yuuyake.labeling import profile

    profiles = profile.ProfileStore(settings.data_dir).latest()
    flags = profile.load_human_flags(settings.data_dir)
    cams = _cameras(settings)
    done = [c for c in cams if c.id in profiles]
    n_in = sum(profile.included(c.id, profiles, flags) for c in done)
    print(f"{len(done)}/{len(cams)} 台有档案，其中参与准确度统计 {n_in} 台（手动开关优先）")
    for c in sorted(done, key=lambda c: profiles[c.id]["profile"].get("sky_pct", 0)):
        p = profiles[c.id]["profile"]
        elig = profile.eligibility(profiles[c.id])
        flag = flags.get(c.id)
        mark = "参与" if profile.included(c.id, profiles, flags) else "不计"
        print(
            f"  {c.code:>6} {mark} 天空{p.get('sky_pct', '?'):>3}% {p.get('view', '?'):9s} {p.get('image_quality', '?'):4s} "
            f"地平线{'有' if p.get('horizon_visible') else '无'} {','.join(elig['reasons']) or '-':24s}"
            f"{' 手动' if flag else ''} {c.name}  {p.get('notes', '')}"
        )
    return 0


def cmd_label_show(args, settings: Settings) -> int:
    from collections import Counter

    from yuuyake.labeling import vlm
    from yuuyake.timeutil import utcnow

    day = args.date or vlm.recent_days(utcnow(), 1)[0]
    recs = [r for r in vlm.LabelStore(settings.data_dir).records(day) if r.get("label")]
    if args.model:
        recs = [r for r in recs if r["model"] == args.model]
    names = {c.id: c for c in _cameras(settings)}
    usable = [r for r in recs if r["label"].get("usable")]
    grades = Counter(r["label"]["grade"] for r in usable)
    versions = Counter(r.get("prompt_version") for r in recs)
    print(
        f"{day}：{len(recs)} 个事件有标签，可用 {len(usable)} 个；等级分布 "
        + " ".join(f"{g}级={grades.get(g, 0)}" for g in range(5))
        + "；手册 "
        + " ".join(f"{v}={n}" for v, n in sorted(versions.items(), key=lambda x: str(x[0])))
    )
    for r in sorted(usable, key=lambda r: -r["label"]["grade"])[: args.top]:
        cam = names.get(r["camera_id"])
        lab = r["label"]
        share = f"{lab['colored_cloud_pct']}%" if "colored_cloud_pct" in lab else lab.get("colored_cloud_share", "")
        print(
            f"  {r['camera_id'].split(':')[-1]} {r['event']:7s} 等级 {lab['grade']}  {share:>7}  "
            f"{lab['confidence']:6s} {cam.name if cam else ''}  {lab['notes']}"
        )
    return 0


def cmd_web_serve(args, settings: Settings) -> int:
    from yuuyake.collector.status import _revision
    from yuuyake.labeling.vlm import load_label_config
    from yuuyake.settings import REPO_ROOT
    from yuuyake.web.app import App, serve
    from yuuyake.web.auth import Auth
    from yuuyake.web.repo import Repo

    repo = Repo(settings, _cameras(settings), label_model=load_label_config().model)
    auth = Auth(os.environ.get("YUUYAKE_WEB_KEY"), secure=os.environ.get("YUUYAKE_WEB_INSECURE_COOKIE") != "1")
    if not auth.enabled:
        logging.getLogger("yuuyake.web").warning("web: YUUYAKE_WEB_KEY 未设置，人工打分的登录不可用")
    serve(App(repo, auth, REPO_ROOT / "web", _revision()), args.host, args.port)
    return 0


def cmd_windows(args, settings: Settings) -> int:
    from yuuyake.collector.windows import windows_for

    day = _parse_date(args.date) if args.date else jst_date(utcnow())
    rows = []
    for cam in _cameras(settings, args.camera):
        for w in windows_for(cam, day, settings):
            rows.append((w.start_utc, cam, w))
    rows.sort(key=lambda r: r[0])
    for _, cam, w in rows:
        print(
            f"{cam.code} {w.event:7s} {w.event_utc.astimezone(JST):%H:%M} "
            f"[{w.start_utc.astimezone(JST):%H:%M}–{w.end_utc.astimezone(JST):%H:%M} JST]  {cam.name}"
        )
    return 0


def cmd_status(args, settings: Settings) -> int:
    import urllib.request

    url = args.url or f"http://{settings.health_host}:{settings.health_port}/status"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            print(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 — CLI 直接报告
        print(f"无法连接 {url}: {exc}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="yuuyake", description="朝霞晚霞相机采集与分析")
    p.add_argument("--config", help="配置文件路径（默认 config/collector.toml）")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=f"yuuyake {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    collect = sub.add_parser("collect", help="采集").add_subparsers(dest="sub", required=True)
    collect.add_parser("run", help="常驻采集").set_defaults(func=cmd_collect_run)
    once = collect.add_parser("once", help="立即跑一轮")
    once.add_argument("--at", help="假定的当前时刻（ISO 8601，带时区），用于调试")
    once.add_argument("--camera", action="append", help="只处理这些 code，可重复")
    once.set_defaults(func=cmd_collect_once)
    bf = collect.add_parser("backfill", help="补采已结束窗口中缺失的帧")
    bf.add_argument("--days", type=int, default=2, help="最近几天（含今天，JST），默认 2")
    bf.add_argument("--date", action="append", help="指定日期 YYYY-MM-DD（JST），可重复")
    bf.add_argument("--camera", action="append", help="只处理这些 code，可重复")
    bf.add_argument("--event", choices=["sunrise", "sunset"], action="append", help="只补某类窗口")
    bf.set_defaults(func=cmd_collect_backfill)
    collect.add_parser("stats", help="统计数据量并估算硬盘占用").set_defaults(func=cmd_collect_stats)
    prune = collect.add_parser("prune", help="按保留策略删除过期原图")
    prune.add_argument("--days", type=int, help="保留最近几个 JST 日期（默认取配置 [retention] raw_days）")
    prune.add_argument("--dry-run", action="store_true", help="只统计，不删除")
    prune.set_defaults(func=cmd_collect_prune)

    cat = sub.add_parser("catalog", help="相机目录").add_subparsers(dest="sub", required=True)
    build = cat.add_parser("build-jma", help="从气象厅重建相机目录")
    build.add_argument("--out", help="输出路径（默认 config/cameras/jma_volcam.json）")
    build.add_argument("--delay", type=float, default=1.0, help="相机页之间的间隔秒数")
    build.set_defaults(func=cmd_catalog_build)
    ls = cat.add_parser("list", help="列出相机")
    ls.add_argument("--facing", choices=["north", "east", "south", "west"])
    ls.set_defaults(func=cmd_catalog_list)

    fc = sub.add_parser("forecast", help="预报").add_subparsers(dest="sub", required=True)
    fi = fc.add_parser("issue", help="发布一次预报并存档")
    fi.add_argument("--at", help="发布时刻（ISO 8601，带时区），默认现在；过去的时刻即补算")
    fi.add_argument("--camera", action="append")
    fi.add_argument("--force", action="store_true", help="覆盖已有存档")
    fi.add_argument("--dry-run", action="store_true", help="只估算事件数和调用次数")
    fi.add_argument("--forecast-config", help="默认 config/forecast.toml")
    fi.set_defaults(func=cmd_forecast_issue)
    fb = fc.add_parser("backfill", help="按历史发布时刻补算")
    fb.add_argument("--start", required=True, help="YYYY-MM-DD（JST）")
    fb.add_argument("--end", required=True, help="YYYY-MM-DD（JST），含")
    fb.add_argument("--times", default="01:00,13:00", help="每天的名义发布时刻（JST），默认与定时任务一致")
    fb.add_argument("--camera", action="append")
    fb.add_argument("--force", action="store_true")
    fb.add_argument("--forecast-config")
    fb.set_defaults(func=cmd_forecast_backfill)
    fr = fc.add_parser("redo", help="方法改版后重算旧的发布（另存为 .redo.json.gz，原存档保留）")
    fr.add_argument("--since", required=True, help="发布日期 YYYY-MM-DD（JST）起")
    fr.add_argument("--until", help="发布日期 YYYY-MM-DD（JST）止，含；默认到最新")
    fr.add_argument("--methods", help="只重算这些方法，逗号分隔；默认 config/forecast.toml 里的全部")
    fr.add_argument("--dry-run", action="store_true", help="只列出要做什么和估算调用量")
    fr.add_argument("--forecast-config")
    fr.set_defaults(func=cmd_forecast_redo)
    fs = fc.add_parser("show", help="查看最近一次发布")
    fs.add_argument("--date", help="发布日期 YYYY-MM-DD（JST），默认最新")
    fs.add_argument("--event", choices=["sunrise", "sunset"])
    fs.add_argument("--top", type=int, default=20)
    fs.set_defaults(func=cmd_forecast_show)
    fe = fc.add_parser("evaluate", help="与标签对齐，比较各方法")
    fe.add_argument("--lead", choices=["same-day", "day-ahead"], default="day-ahead")
    fe.add_argument("--label-model", help="只用这个模型打的标签")
    fe.add_argument("--all-cameras", action="store_true", help="不按相机档案和手动开关排除相机")
    fe.set_defaults(func=cmd_forecast_evaluate)

    lb = sub.add_parser("label", help="视觉大模型弱标签").add_subparsers(dest="sub", required=True)
    lr = lb.add_parser("run", help="给未标注的事件打分（Claude Code，订阅额度）")
    lr.add_argument("--date", action="append", help="事件日期 YYYY-MM-DD（JST），可重复；默认最近 lookback_days 天")
    lr.add_argument("--camera", action="append")
    lr.add_argument("--limit", type=int, help="最多标几个事件（试跑用）")
    lr.add_argument("--dry-run", action="store_true", help="只统计待标事件，不调用 Claude")
    lr.add_argument("--relabel", action="store_true", help="只有旧版手册标签的事件也用当前手册重标（旧标签保留）")
    lr.add_argument("--label-config", help="默认 config/labeling.toml")
    lr.set_defaults(func=cmd_label_run)
    lp = lb.add_parser("profile", help="给相机建档案：天空占比、视野、画质（Claude Code，订阅额度，每台一次）")
    lp.add_argument("--camera", action="append")
    lp.add_argument("--limit", type=int, help="最多建几台（试跑用）")
    lp.add_argument("--dry-run", action="store_true", help="只统计待建的相机，不调用 Claude")
    lp.add_argument("--redo", action="store_true", help="已有档案的也重做（相机转动或变焦后）")
    lp.add_argument("--label-config", help="默认 config/labeling.toml")
    lp.set_defaults(func=cmd_label_profile)
    lb.add_parser("profiles", help="查看相机档案和是否参与准确度统计").set_defaults(func=cmd_label_profiles)
    ls = lb.add_parser("show", help="查看某天的标签")
    ls.add_argument("--date", help="事件日期 YYYY-MM-DD（JST），默认今天")
    ls.add_argument("--model", help="只看这个模型的标签")
    ls.add_argument("--top", type=int, default=20)
    ls.set_defaults(func=cmd_label_show)

    wb = sub.add_parser("web", help="网页").add_subparsers(dest="sub", required=True)
    ws = wb.add_parser("serve", help="启动网页服务")
    ws.add_argument("--host", default="127.0.0.1")
    ws.add_argument("--port", type=int, default=8797)
    ws.set_defaults(func=cmd_web_serve)

    win = sub.add_parser("windows", help="查看采集窗口")
    win.add_argument("--date", help="YYYY-MM-DD（JST），默认今天")
    win.add_argument("--camera", action="append")
    win.set_defaults(func=cmd_windows)

    st = sub.add_parser("status", help="查询运行中采集器的状态")
    st.add_argument("--url", help="默认 http://127.0.0.1:<port>/status")
    st.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows 控制台默认 GBK，打印日文会报错
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    settings = load_settings(args.config)
    return args.func(args, settings)
