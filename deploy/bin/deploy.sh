#!/bin/bash
# 部署或更新 Yuuyake（采集器、网页两个常驻服务 + 补采、预报、标注定时任务）：取指定版本到运行检出，跑测试，安装 systemd 单元，重启并做健康检查。
# 用法：deploy.sh [分支、标签或完整 40 位提交号，默认 main] [--from <git 仓库 URL 或 bundle 路径>]
#   --from  从别处取代码（例如 GitHub 尚未推送时用 git bundle 首次部署）；Remote Dashboard 只传版本号。
# 测试、启动或健康检查失败时自动回到上一版本并重启服务。
set -Eeuo pipefail
ROOT="$HOME/apps/yuuyake"
APP="$ROOT/app"
DATA="$HOME/.local/share/yuuyake"
REMOTE=https://github.com/Imanity/Yuuyake.git
SERVICE=yuuyake-collector.service
WEB=yuuyake-web.service
TIMERS=(yuuyake-backfill.timer yuuyake-forecast.timer yuuyake-label.timer)
UNITS=(yuuyake-collector.service yuuyake-web.service yuuyake-backfill.service yuuyake-backfill.timer yuuyake-forecast.service yuuyake-forecast.timer yuuyake-label.service yuuyake-label.timer)
HEALTH=http://127.0.0.1:8790/health
WEB_HEALTH=http://127.0.0.1:8797/api/health
WEB_ENV=/etc/yuuyake/web.env
REF=main
FROM=""
while [ $# -gt 0 ]; do
  case "$1" in
    --from) FROM="${2:?--from 需要参数}"; shift 2 ;;
    --from=*) FROM="${1#--from=}"; shift ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    -*) echo "未知参数：$1" >&2; exit 2 ;;
    *) REF="$1"; shift ;;
  esac
done

mkdir -p "$ROOT/bin" "$DATA"
exec 9>"$ROOT/.ops.lock"
flock -w 600 9 || { echo "另一个部署仍在进行" >&2; exit 1; }

if [ ! -d "$APP/.git" ]; then
  git init -q -b main "$APP"
  git -C "$APP" remote add origin "$REMOTE"
fi
cd "$APP"
prev="$(git rev-parse -q --verify HEAD || true)"
switched=0

# 回滚到还没有网页的旧版本时，只管采集器
has_web() { [ -f "deploy/systemd/$WEB" ]; }

healthy() {
  local url urls=("$HEALTH")
  if has_web; then urls+=("$WEB_HEALTH"); fi
  for url in "${urls[@]}"; do
    for _ in $(seq 1 30); do
      if curl -fs -o /dev/null --max-time 2 "$url"; then continue 2; fi
      sleep 1
    done
    echo "健康检查未通过：$url" >&2
    return 1
  done
}

# 网页的访问密钥：首次部署时随机生成（4 组 6 位十六进制），只写进 root 所有、0600 的文件，从不打印。
# 项目负责人用 sudo cat /etc/yuuyake/web.env 查看；要换密钥就删掉这个文件再部署（已登录的浏览器随之失效）。
ensure_web_key() {
  if sudo test -s "$WEB_ENV"; then return 0; fi
  sudo install -d -m 0755 "$(dirname "$WEB_ENV")"
  sudo install -m 0600 -o root -g root /dev/null "$WEB_ENV"
  python3 -c 'import secrets; print("YUUYAKE_WEB_KEY=" + "-".join(secrets.token_hex(3) for _ in range(4)))' | sudo tee "$WEB_ENV" > /dev/null
  echo "已生成网页访问密钥（sudo cat $WEB_ENV 查看）"
}

# 单元文件是模板，按部署用户渲染后与已安装的比较，有变化才安装并 daemon-reload
install_units() {
  local changed=0 u rendered
  rendered="$(mktemp -d)"
  for u in "${UNITS[@]}"; do
    [ -f "deploy/systemd/$u" ] || continue
    sed -e "s|@USER@|$(id -un)|g" -e "s|@GROUP@|$(id -gn)|g" -e "s|@HOME@|$HOME|g" "deploy/systemd/$u" > "$rendered/$u"
    if ! cmp -s "$rendered/$u" "/etc/systemd/system/$u"; then
      sudo install -m 0644 "$rendered/$u" "/etc/systemd/system/$u"
      changed=1
    fi
  done
  rm -rf -- "$rendered"
  if [ "$changed" = 1 ]; then sudo systemctl daemon-reload; fi
}

# 先清掉 systemd 的启动计数：失败版本在健康检查等待期间会被反复重启，
# 触发 StartLimitBurst 后，不清零的话回滚版本也起不来（2026-12-13 回滚演练发现）
restart_service() {
  sudo systemctl reset-failed "$SERVICE" "$WEB" 2>/dev/null || true
  sudo systemctl restart "$SERVICE"
  if has_web; then sudo systemctl restart "$WEB"; else sudo systemctl stop "$WEB" 2>/dev/null || true; fi
}

rollback() {
  trap - ERR
  set +e
  if [ -z "$prev" ]; then
    echo "首次部署失败，没有可回退的版本" >&2
    exit 1
  fi
  echo "部署失败，回到 ${prev:0:12}" >&2
  git checkout -q --force --detach "$prev"
  if [ "$switched" = 1 ]; then
    install_units
    restart_service
    if healthy; then echo "已恢复上一版本" >&2; else echo "上一版本也未通过健康检查，请查看 journalctl -u $SERVICE -u $WEB" >&2; fi
  fi
  exit 1
}
trap rollback ERR

if [ -n "$prev" ]; then echo "当前版本：$(git log -1 --format='%h %s')"; fi
if [ -n "$FROM" ]; then
  git fetch -q "$FROM" "$REF"
else
  git fetch -q --depth 1 origin "$REF"
fi
git checkout -q --force --detach FETCH_HEAD
echo "目标版本：$(git log -1 --format='%h %s')"

# 测试不访问网络，在 e2-small 上约 2 秒
python3 -m unittest discover -s tests -t tests
python3 -m compileall -q src

switched=1
ensure_web_key
install_units
sudo systemctl enable -q "$SERVICE" "$WEB" "${TIMERS[@]}"
restart_service
sudo systemctl start "${TIMERS[@]}"
if ! healthy; then
  sudo systemctl status --no-pager --lines=20 "$SERVICE" "$WEB" >&2 || true
  false
fi
echo "健康检查通过：$(curl -fsS --max-time 2 "$HEALTH")"
echo "网页：$(curl -fsS --max-time 2 "$WEB_HEALTH")"

# 更新脚本自身：原子替换，正在执行的这份不受影响，下次部署生效
if ! cmp -s deploy/bin/deploy.sh "$ROOT/bin/deploy.sh"; then
  install -m 0755 deploy/bin/deploy.sh "$ROOT/bin/deploy.sh.new"
  mv -f "$ROOT/bin/deploy.sh.new" "$ROOT/bin/deploy.sh"
  echo "已更新 $ROOT/bin/deploy.sh"
fi
echo "部署完成：$(git rev-parse --short=12 HEAD)"
