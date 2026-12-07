#!/usr/bin/env bash
# 디자인 평가서 제작 웹앱 — 서버 PC에서 한 줄로 켠다 (Git Bash). 수집 웹앱(8765)과 따로 8770 포트.
#
#   bash proposal/start.sh
#
# - 저장소 루트 .env를 같이 씀: APP_TOKEN(접속 토큰), NARA_SERVICE_KEY(공고번호로 첨부 받기).
#   Claude는 서버 PC Claude Code(구독 로그인)를 먼저, 없으면 ANTHROPIC_API_KEY.
#   포트는 PROPOSAL_PORT(없으면 8770).
# - 8770 포트에 예전 서버가 남아 있으면 정리하고 켠다. 오류로 꺼지면 5초 뒤 다시 켠다. 끝낼 때는 Ctrl+C.

cd "$(dirname "$0")/.." || exit 1
ENV_FILE=".env"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v py >/dev/null 2>&1; then PY=py; else PY=python; fi
fi
if [ ! -f "$ENV_FILE" ]; then
  echo "$ENV_FILE 가 없습니다 — 먼저 bash webapp/start.sh 를 한 번 실행하세요."; exit 1
fi
set -a
# shellcheck disable=SC1090
. "./$ENV_FILE"
set +a
export PYTHONUTF8=1
HOST="${HOST:-0.0.0.0}"; PORT="${PROPOSAL_PORT:-8770}"
export HOST PROPOSAL_PORT="$PORT" APP_TOKEN
# Claude: 서버 PC Claude Code(구독 로그인)가 있으면 그것, 없으면 .env ANTHROPIC_API_KEY. PROPOSAL_AI=api|claude-code로 고정.
if [ "${PROPOSAL_AI:-}" != "api" ] && command -v "${PROPOSAL_CLAUDE:-claude}" >/dev/null 2>&1; then
  echo "Claude: 서버 PC Claude Code(구독 계정) — 로그인이 안 돼 있으면 먼저 claude 실행 후 /login"
else
  [ -z "$ANTHROPIC_API_KEY" ] && echo "경고: Claude Code도 ANTHROPIC_API_KEY도 없습니다 — 분석·작성 단계가 실패합니다."
  "$PY" -c "import anthropic" 2>/dev/null || echo "경고: anthropic 패키지가 없습니다 — $PY -m pip install -r requirements.txt"
fi
"$PY" -c "import playwright" 2>/dev/null || echo "경고: playwright가 없습니다 — PDF 대신 HTML만 ($PY -m pip install playwright && $PY -m playwright install chromium)"

for pid in $(netstat -ano 2>/dev/null | grep -E "[:.]$PORT[[:space:]].*LISTEN" | awk '{print $NF}' | sort -u); do
  [ -n "$pid" ] && [ "$pid" != "0" ] || continue
  echo "$PORT 포트를 쓰던 예전 서버(PID $pid)를 정리합니다."
  if command -v taskkill >/dev/null 2>&1; then taskkill //PID "$pid" //F >/dev/null 2>&1; else kill "$pid" 2>/dev/null; fi
done

IP="$("$PY" -c "import socket;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.connect(('192.168.0.1',80));print(s.getsockname()[0])" 2>/dev/null || echo 이PC의IP)"
echo "디자인 평가서 웹앱: http://$IP:$PORT/?t=$APP_TOKEN"
trap 'echo; echo "디자인 평가서 웹앱을 껐습니다."; exit 130' INT
while true; do
  "$PY" -m proposal.web --host "$HOST" --port "$PORT"
  code=$?
  [ "$code" = "0" ] || [ "$code" = "130" ] && break
  echo "서버가 꺼졌습니다(종료코드 $code). 5초 뒤 다시 켭니다."
  sleep 5
done
