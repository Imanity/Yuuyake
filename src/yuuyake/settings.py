"""配置：代码默认值 < ``config/collector.toml`` < 环境变量。

环境变量（部署时在 systemd 单元或 ``~/.config/yuuyake/collector.env`` 里设置）：

- ``YUUYAKE_CONFIG``       配置文件路径，默认 ``<仓库>/config/collector.toml``
- ``YUUYAKE_DATA_DIR``     数据根目录，默认 ``<仓库>/data``
- ``YUUYAKE_USER_AGENT``   覆盖 User-Agent（可自行加联系方式）
- ``YUUYAKE_HEALTH_PORT``  健康检查端口
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class WindowSpec:
    before_min: int
    after_min: int


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    config_dir: Path
    poll_interval_s: int = 60
    poll_offset_s: int = 20
    tail_min: int = 15
    sunrise: WindowSpec = WindowSpec(20, 15)
    sunset: WindowSpec = WindowSpec(20, 15)
    user_agent: str = "Mozilla/5.0 (compatible; skycam-archiver/0.1)"
    max_rps: float = 4.0
    workers: int = 4
    timeout_s: float = 20.0
    health_host: str = "127.0.0.1"
    health_port: int = 8790
    min_free_gb: float = 2.0
    raw_retention_days: int = 30
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    backfill_max_rps: float = 2.0

    def catalog_path(self, source: str) -> Path:
        return self.config_dir / "cameras" / f"{source}.json"

    def overrides_path(self, source: str) -> Path:
        return self.config_dir / "cameras" / f"{source}_overrides.json"


def load_settings(config_path: str | Path | None = None, env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    path = Path(config_path or env.get("YUUYAKE_CONFIG") or REPO_ROOT / "config" / "collector.toml")
    doc: dict = {}
    if path.exists():
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    col = doc.get("collector", {})
    win = doc.get("windows", {})
    http = doc.get("http", {})
    health = doc.get("health", {})
    storage = doc.get("storage", {})
    cams = doc.get("cameras", {})
    backfill = doc.get("backfill", {})

    def window(name: str, default: WindowSpec) -> WindowSpec:
        w = win.get(name, {})
        return WindowSpec(int(w.get("before_min", default.before_min)), int(w.get("after_min", default.after_min)))

    base = Settings(data_dir=REPO_ROOT / "data", config_dir=path.parent)
    return Settings(
        data_dir=Path(env.get("YUUYAKE_DATA_DIR") or storage.get("data_dir") or base.data_dir).expanduser(),
        config_dir=path.parent,
        poll_interval_s=int(col.get("poll_interval_s", base.poll_interval_s)),
        poll_offset_s=int(col.get("poll_offset_s", base.poll_offset_s)),
        tail_min=int(col.get("tail_min", base.tail_min)),
        sunrise=window("sunrise", base.sunrise),
        sunset=window("sunset", base.sunset),
        user_agent=env.get("YUUYAKE_USER_AGENT") or http.get("user_agent", base.user_agent),
        max_rps=float(http.get("max_rps", base.max_rps)),
        workers=int(http.get("workers", base.workers)),
        timeout_s=float(http.get("timeout_s", base.timeout_s)),
        health_host=health.get("host", base.health_host),
        health_port=int(env.get("YUUYAKE_HEALTH_PORT") or health.get("port", base.health_port)),
        min_free_gb=float(storage.get("min_free_gb", base.min_free_gb)),
        raw_retention_days=int(doc.get("retention", {}).get("raw_days", base.raw_retention_days)),
        include=[str(c) for c in cams.get("include", [])],
        exclude=[str(c) for c in cams.get("exclude", [])],
        backfill_max_rps=float(backfill.get("max_rps", base.backfill_max_rps)),
    )
