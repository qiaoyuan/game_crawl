#!/bin/bash

LOG_DIR="/www/wwwroot/game_crawl/logs"
LOG_FILE="$LOG_DIR/crawl.log"
ENV_FILE="/www/wwwroot/game_crawl/.env.prod"

# 在父进程一次确定分组；只读取指定配置项，不执行 .env.prod。
worker_setting() {
    local key=$1 default=$2
    if [[ ${!key+x} ]]; then
        echo "${!key}"
    elif [[ -f "$ENV_FILE" ]]; then
        awk -v key="$key" -v fallback="$default" '
            $0 ~ "^[[:space:]]*(export[[:space:]]+)?" key "[[:space:]]*=" {
                value = $0
                sub(/^[^=]*=[[:space:]]*/, "", value)
                sub(/\r$/, "", value)
                sub(/[[:space:]]+#.*$/, "", value)
                sub(/[[:space:]]*$/, "", value)
                quote = substr(value, 1, 1)
                if ((quote == "\"" || quote == sprintf("%c", 39)) &&
                    substr(value, length(value), 1) == quote) {
                    value = substr(value, 2, length(value) - 2)
                }
                fallback = value
            }
            END { print fallback }
        ' "$ENV_FILE"
    else
        echo "$default"
    fi
}
WORKER_COUNT=$(worker_setting CRAWL_WORKER_COUNT 1) || exit 2
PURCHASE_WORKERS=$(worker_setting CRAWL_PURCHASE_WORKERS 0) || exit 2
if ! [[ "$WORKER_COUNT" =~ ^[1-9][0-9]*$ ]]; then
    echo "CRAWL_WORKER_COUNT 必须为正整数" >&2
    exit 2
fi
if ! [[ "$PURCHASE_WORKERS" =~ ^(0|[1-9][0-9]*)$ ]] || (( PURCHASE_WORKERS >= WORKER_COUNT )); then
    echo "CRAWL_PURCHASE_WORKERS 必须为小于总进程数的非负整数" >&2
    exit 2
fi
competitor_workers=$((WORKER_COUNT - PURCHASE_WORKERS))

mkdir -p "$LOG_DIR" || exit 1

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG_FILE"
}

# 最多保留一个等待触发，避免重复 cron/手动启动积累排队进程。
exec 8>"$LOG_DIR/crawl_wait.lock" || exit 1
/usr/bin/flock -n 8
waiter_exit=$?
if [ "$waiter_exit" -eq 1 ]; then
    log "已有触发正在等候上一调度窗口，本次触发跳过"
    exit 0
elif [ "$waiter_exit" -ne 0 ]; then
    log "获取爬虫等待锁失败，退出码: $waiter_exit"
    exit "$waiter_exit"
fi

# cron 仅负责启动和退出后的兜底；窗口内由 Python 按到期时间调度任务。
# 先尝试立即执行；撞锁时最多等待上一调度窗口退出，不叠加 workers。
exec 9>"$LOG_DIR/crawl.lock" || exit 1
/usr/bin/flock -n 9
lock_exit=$?
if [ "$lock_exit" -eq 1 ]; then
    log "上一调度窗口仍在运行，本次触发最多等锁 30 秒"
    /usr/bin/flock -w 30 9
    lock_exit=$?
    if [ "$lock_exit" -eq 1 ]; then
        log "等锁超过 30 秒，本次触发跳过"
        exit 0
    fi
fi
if [ "$lock_exit" -ne 0 ]; then
    log "获取爬虫运行锁失败，退出码: $lock_exit"
    exit "$lock_exit"
fi
# 已取得运行锁，释放等待名额；后续子进程只继承运行锁。
exec 8>&-
log "开始爬虫调度窗口，进程数: ${WORKER_COUNT}，收货专用: $PURCHASE_WORKERS"

cd /www/wwwroot/game_crawl || {
    log "进入爬虫目录失败"
    exit 1
}

crawl_started_at=$SECONDS
worker_pids=()
for ((worker_index=0; worker_index<WORKER_COUNT; worker_index++)); do
    group_args=()
    shard_count=$WORKER_COUNT
    shard_index=$worker_index
    if (( PURCHASE_WORKERS > 0 )); then
        if (( worker_index < competitor_workers )); then
            group_args=(--task-type 1)
            shard_count=$competitor_workers
        else
            group_args=(--task-type 2)
            shard_count=$PURCHASE_WORKERS
            shard_index=$((worker_index - competitor_workers))
        fi
    fi
    worker_log="$LOG_DIR/crawl_worker_${worker_index}.log"
    display_number=$((90 + worker_index))
    xvfb_log="$LOG_DIR/xvfb_worker_${worker_index}.log"
    /usr/bin/xvfb-run -a -n "$display_number" -e "$xvfb_log" -s "-screen 0 1280x800x24" \
    /usr/bin/env \
    APP_ENV=prod \
    BROWSER_CHANNEL="" \
    BROWSER_HEADLESS=0 \
    /www/wwwroot/game_crawl/venv/bin/python -u \
    -m tools.crawl_from_db \
    --scheduled \
    --worker-count "$shard_count" --worker-index "$shard_index" "${group_args[@]}" \
    >> "$worker_log" 2>&1 &
    worker_pids+=("$!")
    log "启动 worker=${worker_index}，DISPLAY=自动分配（起始:${display_number}），PID=$!，日志: ${worker_log}，Xvfb日志: ${xvfb_log}"
done

# 即使一个 worker 失败，也等待调度窗口内所有 worker 结束，再汇总退出状态。
crawl_exit=0
for ((worker_index=0; worker_index<WORKER_COUNT; worker_index++)); do
    wait "${worker_pids[$worker_index]}"
    worker_exit=$?
    log "worker=$worker_index 完成，退出码: $worker_exit"
    if [ "$worker_exit" -ne 0 ]; then
        crawl_exit=$worker_exit
    fi
done

# 所有 worker 已退出，仍持有运行锁 fd 9；直接维护日志，避免二次拿锁。
# 使用固定标准库入口，不加载业务环境配置；维护失败不覆盖爬虫退出码。
/www/wwwroot/game_crawl/venv/bin/python -c 'from pathlib import Path; from tools.cleanup_logs import cleanup; cleanup(Path("logs"), 20 * 1024 * 1024, 3, 7, False)' \
    >> "$LOG_FILE" 2>&1
cleanup_exit=$?
if [ "$cleanup_exit" -ne 0 ]; then
    log "调度窗口日志维护失败，退出码: $cleanup_exit"
fi

elapsed=$((SECONDS - crawl_started_at))

if [ "$crawl_exit" -ne 0 ]; then
    log "爬虫调度窗口失败，退出码: ${crawl_exit}，调度窗口耗时: ${elapsed} 秒"
    exit "$crawl_exit"
fi

log "爬虫调度窗口完成，调度窗口耗时: ${elapsed} 秒"
exit 0
