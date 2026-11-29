#!/usr/bin/env bash
# 本机把当前仓库的代码换进一个已经装好的初星助手（Mac）：界面重新打包、替换 .app，Python 程序拷进 HIRO_HOME/src，再打开。
# 不发版、不推送。换完设置页「版本与更新」写「程序 本机代码（分支 · 提交）」；以后应用内更新到发布版时，
# 程序会自动换回同版本的发布版（app/upgrade.go sourceIsLocal）。设计：docs/ryugi/specs/2026-11-29-desktop-update-design.md
#
#   tools/desktop/local-update.sh --app <初星助手.app> --home <HIRO_HOME> [--launch <打开用的脚本>] [--no-build] [--force]
#
#   --app      要替换的 .app（旧的改名成 <app>.bak-<时间>，只留最近 2 份）
#   --home     这个初星助手的 HIRO_HOME（里面的 src/.venv 是装好的运行环境）
#   --launch   换完用这个脚本打开（比如验收环境自己的 launch.sh）；不给就 open --env HIRO_HOME=… 打开
#   --no-build 不重新打包，用 app/build 里已有的
#   --force    有任务在跑也换（会停掉任务；缺省拒绝）
set -euo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
APP="" HOME_DIR="" LAUNCH="" BUILD=1 FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --app) APP="${2%/}"; shift 2 ;;
    --home) HOME_DIR="${2%/}"; shift 2 ;;
    --launch) LAUNCH="$2"; shift 2 ;;
    --no-build) BUILD=0; shift ;;
    --force) FORCE=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "不认识的参数：$1" >&2; exit 2 ;;
  esac
done
say() { printf '· %s\n' "$*"; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

[ "$(uname)" = Darwin ] || die "这个脚本只管 Mac（Windows 以后另写）"
[ -n "$APP" ] && [ -n "$HOME_DIR" ] || die "要给 --app 和 --home（--help 看用法）"
case "$APP" in *.app) ;; *) die "--app 要指向一个 .app：$APP" ;; esac
[ -d "$APP" ] || die "找不到 $APP"
SRC="$HOME_DIR/src"
PY="$SRC/.venv/bin/python"
[ -x "$PY" ] || die "$HOME_DIR 里还没装好运行环境（没有 src/.venv）：先用这个初星助手装一次"
command -v go >/dev/null || die "要装 Go（打包界面用）"

# 1. 有任务在跑就不换（关掉初星助手会停掉任务）
service_pid() {
  [ -f "$HOME_DIR/service.json" ] || return 0
  "$PY" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("pid") or "")' "$HOME_DIR/service.json" 2>/dev/null || true
}
SPID=$(service_pid)
if [ -n "$SPID" ] && kill -0 "$SPID" 2>/dev/null; then
  STATE=$(HIRO_HOME="$HOME_DIR" PYTHONPATH="$SRC/src" "$PY" -m hiro.cli.main run status 2>/dev/null \
    | "$PY" -c 'import json,sys; d=json.load(sys.stdin).get("data") or {}; c=d.get("current") or {}; print(c.get("state") or "")' 2>/dev/null || true)
  case "$STATE" in
    running|paused|takeover|stopping)
      [ "$FORCE" = 1 ] || die "有任务在跑（${STATE}）：等它跑完再换，或者加 --force（会停掉任务）"
      say "有任务在跑（${STATE}），--force：照样换" ;;
  esac
fi

# 2. 打包界面（先打包再关旧的，少停一会儿）
ARCH=$(uname -m); [ "$ARCH" = x86_64 ] && ARCH=amd64
NEW="$REPO/app/build/darwin-$ARCH/初星助手.app"
if [ "$BUILD" = 1 ]; then
  say "打包界面（darwin/${ARCH}）…"
  mkdir -p "$REPO/app/build"
  (cd "$REPO/app" && go tool mygo build -platform "darwin/$ARCH" > "$REPO/app/build/local-update.log" 2>&1) \
    || { tail -20 "$REPO/app/build/local-update.log" >&2; die "打包失败，日志在 app/build/local-update.log"; }
fi
[ -d "$NEW" ] || die "没有打好的包：$NEW"

# 3. 关掉正在开着的这个初星助手（只关 --app 这一份，按可执行文件路径认；别的初星助手不动），后台服务一起停
EXE="$APP/Contents/MacOS/"
pids_of_app() { ps -axo pid=,command= | "$PY" -c 'import sys; exe=sys.argv[1]
for line in sys.stdin:
    pid, _, cmd = line.strip().partition(" ")
    if cmd.strip().startswith(exe): print(pid)' "$EXE"; }
PIDS=$(pids_of_app)
if [ -n "$PIDS" ]; then
  say "关掉正在开着的初星助手（pid $(echo $PIDS)）…"
  kill $PIDS 2>/dev/null || true
  for _ in $(seq 1 40); do [ -z "$(pids_of_app)" ] && break; sleep 0.5; done
  [ -z "$(pids_of_app)" ] || die "初星助手 20 秒没关掉：手动关掉后再跑一次"
fi
SPID=$(service_pid)
if [ -n "$SPID" ] && kill -0 "$SPID" 2>/dev/null; then
  say "停后台服务…"
  HIRO_HOME="$HOME_DIR" PYTHONPATH="$SRC/src" "$PY" -m hiro.cli.main service stop >/dev/null 2>&1 || true
  for _ in $(seq 1 30); do kill -0 "$SPID" 2>/dev/null || break; sleep 0.5; done
  kill -0 "$SPID" 2>/dev/null && die "后台服务（pid ${SPID}）停不下来"
fi

# 4. 换 .app（旧的留 2 份备份）
TS=$(date +%Y%m%d-%H%M%S)
say "换界面：${APP}（旧的改名 $(basename "$APP").bak-${TS}）"
mv "$APP" "$APP.bak-$TS"
ditto "$NEW" "$APP"
ls -dt "$APP".bak-* 2>/dev/null | tail -n +3 | while IFS= read -r old; do rm -rf -- "$old"; done

# 5. 换 Python 程序：仓库跟踪的文件 + 没被忽略的新文件拷进 src（.venv、游戏数据、缓存都不动；删掉的文件不删）
cd "$REPO"
LIST=$(mktemp)
{ git ls-files --recurse-submodules; git ls-files -o --exclude-standard; } | grep -v '^app/' | sort -u > "$LIST"
DEPS_CHANGED=0
cmp -s "$REPO/pyproject.toml" "$SRC/pyproject.toml" || DEPS_CHANGED=1
say "拷 Python 程序进 ${SRC}（$(wc -l < "$LIST" | tr -d ' ') 个文件）…"
rsync -a --files-from="$LIST" "$REPO/" "$SRC/"
rm -f "$LIST"
BRANCH=$(git rev-parse --abbrev-ref HEAD)
COMMIT=$(git rev-parse HEAD)
git diff --quiet HEAD -- . ':!app' 2>/dev/null || COMMIT="$COMMIT-dirty"
"$PY" - "$SRC/.hiro-source.json" "$BRANCH" "$COMMIT" "$REPO" <<'PYEOF'
import json, sys, datetime
path, branch, commit, repo = sys.argv[1:5]
try:
    info = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError):
    info = {}
prev = {k: info.get(k) for k in ("source", "ref", "commit") if info.get(k)}
info.update({"source": "local", "ref": branch, "commit": commit, "local_repo": repo,
             "updated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")})
if prev.get("source") != "local":
    info["before_local"] = prev  # 换成本机代码之前装的是哪一份
json.dump(info, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PYEOF

# 6. 打开
if [ -n "$LAUNCH" ]; then
  say "用 $LAUNCH 打开…"
  "$LAUNCH" >/dev/null
else
  say "打开…"
  open -n --env "HIRO_HOME=$HOME_DIR" "$APP"
fi
echo "✓ 换好了：界面 $(cd "$REPO/app" && "$PY" -c 'import json; print(json.load(open("mygo.json"))["version"])') 本机打包，程序 $BRANCH · ${COMMIT:0:7}"
[ "$DEPS_CHANGED" = 1 ] && echo "! pyproject.toml 变了（依赖可能变了）：在设置 → 运行环境点「重装运行环境」装一遍依赖"
exit 0
