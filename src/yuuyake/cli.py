"""命令行入口：``python -m yuuyake <命令>``（部署环境用 ``PYTHONPATH=src``，无需安装）。

  collect run        常驻采集（systemd 服务）
  collect once       立即跑一轮（调试）
  collect backfill   按 URL 补采已结束窗口中缺失的帧
  collect stats      统计已采集数据并估算硬盘占用
  collect prune      按保留策略删除过期原图（常驻服务每天自动执行）
  catalog build-jma  从气象厅重建相机目录
  catalog list       列出相机及朝向
  windows            查看某天各相机的采集窗口
  status             查询运行中采集器的健康状态
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta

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
