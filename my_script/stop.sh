#!/usr/bin/env bash
# 停止 AHub 的应用进程：FastAPI (uvicorn) 与 Celery worker。
# 不停止 PostgreSQL / Redis / Milvus / Neo4j / MinIO，避免影响共享基础设施或其他项目。
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
RUNTIME_DIR="$PROJECT_DIR/logs"
API_PID_FILE="$RUNTIME_DIR/ahub-api.pid"
WORKER_PID_FILE="$RUNTIME_DIR/ahub-celery.pid"
LEGACY_API_PID_FILE="/tmp/ahub-api.pid"
LEGACY_WORKER_PID_FILE="/tmp/ahub-celery.pid"

process_matches() {
  local pid="$1"
  local kind="$2"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  [[ -r "/proc/$pid/cmdline" ]] || return 1

  local cwd cmdline
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  [[ "$cwd" == "$(readlink -f "$PROJECT_DIR")" ]] || return 1
  cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"

  case "$kind" in
    api)
      [[ "$cmdline" == *"uvicorn"* && "$cmdline" == *"app.main:app"* ]]
      ;;
    worker)
      [[ "$cmdline" == *"celery"* && "$cmdline" == *"app.tasks.celery_app:celery_app"* ]]
      ;;
    *)
      return 1
      ;;
  esac
}

collect_pids() {
  local kind="$1"
  local pid_file="$2"
  local legacy_pid_file="$3"
  local pattern="$4"
  local -A seen=()

  for file in "$pid_file" "$legacy_pid_file"; do
    [[ -f "$file" ]] || continue
    local pid
    pid="$(tr -dc '0-9' < "$file" 2>/dev/null || true)"
    if process_matches "$pid" "$kind"; then
      seen["$pid"]=1
    fi
  done

  while IFS= read -r pid; do
    [[ -n "$pid" ]] || continue
    if process_matches "$pid" "$kind"; then
      seen["$pid"]=1
    fi
  done < <(pgrep -f "$pattern" 2>/dev/null || true)

  if ((${#seen[@]} > 0)); then
    printf '%s\n' "${!seen[@]}" | sort -n
  fi
}

stop_kind() {
  local kind="$1"
  local label="$2"
  local pid_file="$3"
  local legacy_pid_file="$4"
  local pattern="$5"

  mapfile -t pids < <(collect_pids "$kind" "$pid_file" "$legacy_pid_file" "$pattern")
  if ((${#pids[@]} == 0)); then
    rm -f "$pid_file"
    echo "[$label] 未运行"
    return 0
  fi

  local pid
  for pid in "${pids[@]}"; do
    if process_matches "$pid" "$kind"; then
      echo "[$label] 停止 PID $pid（SIGTERM）"
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done

  local attempt alive
  for attempt in $(seq 1 50); do
    alive=0
    for pid in "${pids[@]}"; do
      if process_matches "$pid" "$kind"; then
        alive=1
        break
      fi
    done
    ((alive == 0)) && break
    sleep 0.2
  done

  for pid in "${pids[@]}"; do
    if process_matches "$pid" "$kind"; then
      echo "[$label] PID $pid 未在 10 秒内退出，发送 SIGKILL"
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
  sleep 0.2

  for pid in "${pids[@]}"; do
    if process_matches "$pid" "$kind"; then
      echo "[$label] 无法停止 PID $pid，请检查权限或进程状态" >&2
      return 1
    fi
  done

  rm -f "$pid_file"
  echo "[$label] 已停止"
  return 0
}

cd "$PROJECT_DIR"
echo "停止 AHub 应用进程（不停止数据库与消息中间件）..."
status=0

stop_kind \
  "api" \
  "FastAPI" \
  "$API_PID_FILE" \
  "$LEGACY_API_PID_FILE" \
  'uvicorn.*app\.main:app' || status=1

stop_kind \
  "worker" \
  "Celery" \
  "$WORKER_PID_FILE" \
  "$LEGACY_WORKER_PID_FILE" \
  'celery.*app\.tasks\.celery_app:celery_app' || status=1

rm -f "$LEGACY_API_PID_FILE" "$LEGACY_WORKER_PID_FILE"

if ((status == 0)); then
  echo "AHub 应用已停止。"
else
  echo "部分 AHub 进程未能停止，请查看上方日志。" >&2
fi
exit "$status"
