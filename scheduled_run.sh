#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/Users/wangyuan/.nvm/versions/node/v24.13.0/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="en_US.UTF-8"
export TZ="Asia/Shanghai"

REPO_ROOT="/Users/wangyuan/Developer/daily-biomed-news"
STATE_ROOT="${HOME}/.local/state/daily-biomed-news"
LOG_DIR="${STATE_ROOT}/logs"
mkdir -p "${LOG_DIR}"

DRY_RUN=0
DATE_STR="$(date +%Y-%m-%d)"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --date) DATE_STR="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

# Weekday guard (Mon=1 .. Fri=5); skip weekends cleanly unless explicitly forced
DOW="$(date -j -f '%Y-%m-%d' "${DATE_STR}" '+%u')"
YM="${DATE_STR:0:7}"
DRAFT_DIR="${STATE_ROOT}/${DATE_STR}"
LOG_FILE="${LOG_DIR}/${DATE_STR}.log"

notify() {
  local title="$1"
  local body="$2"
  osascript -e "display notification \"${body}\" with title \"${title}\"" >/dev/null 2>&1 || true
}

{
  echo "=========================================="
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] Daily Biomed News scheduled run start (date=${DATE_STR}, dow=${DOW}, dry_run=${DRY_RUN})"

  if [[ "${DOW}" -ge 6 ]]; then
    echo "[SKIP] ${DATE_STR} 为周末，工作日刊跳过运行。"
    exit 0
  fi

  # 1. Refresh origin/main and check idempotency
  if ! git -C "${REPO_ROOT}" fetch origin main; then
    echo "[ERROR] 拉取远端 origin/main 失败（网络或凭据异常）。"
    notify "每日新药与医学进展" "${DATE_STR} 拉取远端失败，请检查网络与日志"
    exit 1
  fi
  if git -C "${REPO_ROOT}" cat-file -e "origin/main:archive/${YM}/daily-biomed-briefing-${DATE_STR}.md" 2>/dev/null; then
    echo "[SKIP] ${DATE_STR} 已存在于 origin/main 归档中，跳过重复生产。"
    exit 0
  fi

  # 2. Generate + offline medical red-line audit + update long-term tracking ledger
  if ! python3 "${REPO_ROOT}/run_biomed.py" --date "${DATE_STR}" --out-dir "${DRAFT_DIR}" --state-root "${STATE_ROOT}"; then
    echo "[ERROR] 医药早报生成阶段失败。"
    notify "每日新药与医学进展" "${DATE_STR} 自动生成失败，请查看日志"
    exit 1
  fi

  # 3. Atomic 7-file worktree publish
  PUB_ARGS=(--date "${DATE_STR}" --draft-dir "${DRAFT_DIR}" --fetch)
  if [[ "${DRY_RUN}" -eq 0 ]]; then
    PUB_ARGS+=(--push)
  fi

  if ! python3 "${REPO_ROOT}/publish.py" "${PUB_ARGS[@]}"; then
    echo "[ERROR] 医药早报发布阶段失败（草稿已保留在 ${DRAFT_DIR}）。"
    notify "每日新药与医学进展" "${DATE_STR} 草稿已就绪但推送失败，请查看日志"
    exit 1
  fi

  if [[ "${DRY_RUN}" -eq 0 ]]; then
    echo "[OK] ${DATE_STR} 全自动发布完成。"
    notify "每日新药与医学进展" "${DATE_STR} 已全自动发布至试刊页面"
  else
    echo "[OK] ${DATE_STR} dry-run 全链路验证完成（未推送）。"
  fi
} >>"${LOG_FILE}" 2>&1
