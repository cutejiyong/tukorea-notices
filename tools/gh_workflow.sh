#!/usr/bin/env bash
# GitHub Actions 워크플로를 실행하거나 기다린다. 아침 예약 세션(docs/ai-daily.md)이 쓴다.
#
#   tools/gh_workflow.sh run  crawl.yml        # 수동 실행(workflow_dispatch) 후 끝날 때까지 기다림
#   tools/gh_workflow.sh wait ai-merge.yml     # 방금 생긴 실행을 찾아 끝날 때까지 기다림
#
# 끝나면 "결과: success" 같은 줄을 출력하고, success가 아니면 종료 코드 1을 돌려준다.
# 최대 대기: 실행이 나타나기까지 3분, 끝나기까지 20분.
set -euo pipefail

REPO="${GH_REPO:-cutejiyong/tukorea-notices}"
MODE="${1:?run 또는 wait}"
WF="${2:?워크플로 파일 이름}"
SINCE="${3:-$(date -u -d '-2 min' +%Y-%m-%dT%H:%M:%SZ)}"

if [ "$MODE" = run ]; then
  SINCE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  gh api -X POST "repos/$REPO/actions/workflows/$WF/dispatches" -f ref=main
  EVENT_FILTER='workflow_dispatch'
else
  EVENT_FILTER=''
fi

latest_run() {
  gh api "repos/$REPO/actions/workflows/$WF/runs?per_page=10" --jq \
    "[.workflow_runs[] | select(.created_at >= \"$SINCE\")
      | select(\"$EVENT_FILTER\" == \"\" or .event == \"$EVENT_FILTER\")][0]
     | select(. != null) | \"\(.id) \(.status) \(.conclusion // \"-\")\""
}

RUN=""
for _ in $(seq 36); do               # 5초 x 36 = 3분
  RUN="$(latest_run || true)"
  [ -n "$RUN" ] && break
  sleep 5
done
if [ -z "$RUN" ]; then
  echo "결과: not_found ($WF 실행을 찾지 못함)"; exit 1
fi
ID="${RUN%% *}"
echo "실행 $ID: https://github.com/$REPO/actions/runs/$ID"

for _ in $(seq 80); do               # 15초 x 80 = 20분
  read -r STATUS CONCLUSION < <(gh api "repos/$REPO/actions/runs/$ID" --jq '"\(.status) \(.conclusion // "-")"')
  if [ "$STATUS" = completed ]; then
    echo "결과: $CONCLUSION"
    [ "$CONCLUSION" = success ] && exit 0 || exit 1
  fi
  sleep 15
done
echo "결과: timeout (아직 $STATUS)"; exit 1
