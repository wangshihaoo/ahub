#!/usr/bin/env bash
# 重启 AHub 应用进程：先调用 stop.sh，再后台启动 FastAPI 与 Celery worker。
# 端口/队列从项目根目录 .env 读取（APP_HOST / APP_PORT / CELERY_QUEUE）。
set -euo pipefail

# 交互式 shell 可能导出了在 WSL 内不可达的本地代理（例如 http://127.0.0.1:15732）。
# 默认清理代理变量，避免 uvicorn/celery 继承死代理后无法访问 DeepSeek/DashScope 等外网 API。
# 如确实需要经系统代理访问外网，可用 AHUB_KEEP_PROXY=1 ./my_script/restart.sh 显式保留。
if [[ "${AHUB_KEEP_PROXY:-0}" != "1" ]]; then
  unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
fi
export NO_PROXY="127.0.0.1,localhost,::1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
RUNTIME_DIR="$PROJECT_DIR/logs"
ENV_FILE="$PROJECT_DIR/.env"
VENV_DIR="$PROJECT_DIR/.venv"
UVICORN_BIN="$VENV_DIR/bin/uvicorn"
CELERY_BIN="$VENV_DIR/bin/celery"
API_PID_FILE="$RUNTIME_DIR/ahub-api.pid"
WORKER_PID_FILE="$RUNTIME_DIR/ahub-celery.pid"
API_LOG="$RUNTIME_DIR/ahub-api.log"
WORKER_LOG="$RUNTIME_DIR/ahub-celery.log"

dotenv_get() {
  local key="$1"
  local fallback="$2"
  local line=""
  if [[ -f "$ENV_FILE" ]]; then
    line="$(grep -m1 -E "^[[:space:]]*${key}[[:space:]]*=" "$ENV_FILE" 2>/dev/null || true)"
  fi
  [[ -n "$line" ]] || { printf '%s' "$fallback"; return; }

  local value="${line#*=}"
  value="${value%$'\r'}"
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  if [[ "$value" == \"*\" && "$value" == *\" ]]; then
    value="${value:1:${#value}-2}"
  elif [[ "$value" == \'*\' && "$value" == *\' ]]; then
    value="${value:1:${#value}-2}"
  fi
  printf '%s' "${value:-$fallback}"
}

cd "$PROJECT_DIR"

if [[ ! -x "$UVICORN_BIN" || ! -x "$CELERY_BIN" ]]; then
  echo "未找到项目虚拟环境中的 uvicorn/celery：$VENV_DIR" >&2
  echo "请先在项目目录执行：uv sync --group dev" >&2
  exit 1
fi

API_HOST="$(dotenv_get APP_HOST "127.0.0.1")"
API_PORT="$(dotenv_get APP_PORT "8000")"
CELERY_QUEUE="$(dotenv_get CELERY_QUEUE "agent_rag")"
WORKER_LOG_LEVEL="$(dotenv_get LOG_LEVEL "INFO")"

if [[ ! "$API_PORT" =~ ^[0-9]+$ ]] || ((API_PORT < 1 || API_PORT > 65535)); then
  echo "无效的 APP_PORT：$API_PORT" >&2
  exit 1
fi
if [[ -z "$API_HOST" ]]; then
  echo "APP_HOST 不能为空" >&2
  exit 1
fi
if [[ ! "$WORKER_LOG_LEVEL" =~ ^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$ ]]; then
  WORKER_LOG_LEVEL="INFO"
fi

# 先停止本项目已有进程；stop.sh 失败则不继续启动，避免重复实例。
bash "$SCRIPT_DIR/stop.sh"

mkdir -p "$RUNTIME_DIR"
RESTART_STAMP="$(date -Is)"
printf '\n===== %s restart AHub =====\n' "$RESTART_STAMP" >> "$API_LOG"
printf '\n===== %s restart AHub =====\n' "$RESTART_STAMP" >> "$WORKER_LOG"

echo "启动 FastAPI：http://${API_HOST}:${API_PORT}"
nohup "$UVICORN_BIN" app.main:app --host "$API_HOST" --port "$API_PORT" \
  >> "$API_LOG" 2>&1 < /dev/null &
API_PID=$!
echo "$API_PID" > "$API_PID_FILE"

echo "启动 Celery worker：queue=${CELERY_QUEUE}, pool=solo"
nohup "$CELERY_BIN" -A app.tasks.celery_app:celery_app worker \
  -Q "$CELERY_QUEUE" --loglevel="$WORKER_LOG_LEVEL" --pool=solo \
  >> "$WORKER_LOG" 2>&1 < /dev/null &
WORKER_PID=$!
echo "$WORKER_PID" > "$WORKER_PID_FILE"

cleanup_on_failure() {
  echo "启动失败，正在清理已启动的进程…" >&2
  bash "$SCRIPT_DIR/stop.sh" >/dev/null 2>&1 || true
}

# APP_HOST 为 0.0.0.0 / :: 时通过回环地址探测。
PROBE_HOST="$API_HOST"
case "$PROBE_HOST" in
  0.0.0.0) PROBE_HOST="127.0.0.1" ;;
  ::) PROBE_HOST="::1" ;;
esac
HOST_FOR_URL="$PROBE_HOST"
if [[ "$PROBE_HOST" == *:* ]]; then
  HOST_FOR_URL="[${PROBE_HOST}]"
fi
BASE_URL="http://${HOST_FOR_URL}:${API_PORT}"
# 就绪探测只检查轻量的 /api/config：Milvus/Neo4j 等基础设施短暂不可用时应返回
# degraded 而不是让应用启动被 restart.sh 误判为失败；/api/health 仍可在页面上查看。
READY_URL="${BASE_URL}/api/config"
HEALTH_URL="${BASE_URL}/api/health"

API_READY=0
# 首次启动会初始化 MinIO/Milvus/Neo4j 客户端，基础设施较慢时可能超过 20 秒，这里最多等待 60 秒。
for _ in $(seq 1 120); do
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "FastAPI 进程已提前退出，最近日志：" >&2
    tail -n 30 "$API_LOG" >&2 || true
    cleanup_on_failure
    exit 1
  fi
  if curl --noproxy '*' -fsS --max-time 2 "$READY_URL" >/dev/null 2>&1; then
    API_READY=1
    break
  fi
  sleep 0.5
done

if ((API_READY == 0)); then
  echo "FastAPI 在 60 秒内未就绪，最近日志：" >&2
  tail -n 30 "$API_LOG" >&2 || true
  cleanup_on_failure
  exit 1
fi

# 给 Celery 留出初始化时间，并确认没有立即退出。
sleep 2
if ! kill -0 "$WORKER_PID" 2>/dev/null; then
  echo "Celery worker 已提前退出，最近日志：" >&2
  tail -n 30 "$WORKER_LOG" >&2 || true
  cleanup_on_failure
  exit 1
fi

echo "AHub 重启完成。"
echo "  FastAPI PID : $API_PID  -> ${BASE_URL}/"
echo "  Celery  PID : $WORKER_PID  (queue=$CELERY_QUEUE)"
echo "  API 日志    : $API_LOG"
echo "  Worker 日志 : $WORKER_LOG"
if ! curl --noproxy '*' -fsS --max-time 5 "$HEALTH_URL" >/dev/null 2>&1; then
  echo "  提示：/api/health 深度检查暂未通过（应用已启动，可稍后在页面右下角查看具体服务状态）。"
fi
exit 0
