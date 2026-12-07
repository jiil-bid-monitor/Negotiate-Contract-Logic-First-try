#!/usr/bin/env bash
# 디자인 평가서 제작 웹앱 — 서버 PC에서 한 줄로 켠다 (Git Bash). 수집 웹앱(8765)과 따로 8770 포트.
#
#   bash proposal/start.sh            바탕화면 '지일 디자인 평가서' 아이콘은 proposal/update_and_start.sh --open을 실행
#
# - 저장소 루트 .env를 같이 씀: APP_TOKEN(접속 토큰), NARA_SERVICE_KEY(공고번호로 첨부 받기). 포트는 PROPOSAL_PORT(없으면 8770).
#   Claude는 서버 PC Claude Code(구독 로그인)를 먼저, 없으면 ANTHROPIC_API_KEY.
# - 먼저 켜 둔 이 창이 있으면 닫고, 8770 포트에 남은 서버도 정리하고 켠다. 오류로 꺼지면 5초 뒤 다시 켠다. 끝낼 때는 Ctrl+C.
# - OPEN_BROWSER=1이면 켜진 뒤 브라우저로 엶.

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

if [ "${PROPOSAL_AI:-}" != "api" ] && { [ -n "${PROPOSAL_CLAUDE:-}" ] || command -v claude >/dev/null 2>&1 || [ -e "$HOME/.local/bin/claude.exe" ]; }; then
  echo "Claude: 서버 PC Claude Code(구독 계정) — 로그인이 안 돼 있으면 먼저 claude 실행 후 /login"
else
  [ -z "$ANTHROPIC_API_KEY" ] && echo "경고: Claude Code도 ANTHROPIC_API_KEY도 없습니다 — 분석·작성 단계가 실패합니다."
  "$PY" -c "import anthropic" 2>/dev/null || echo "경고: anthropic 패키지가 없습니다 — $PY -m pip install -r requirements.txt"
fi
"$PY" -c "import playwright" 2>/dev/null || echo "경고: playwright가 없습니다 — PDF 대신 HTML만 ($PY -m pip install playwright && $PY -m playwright install chromium)"

port_pids() {
  netstat -ano 2>/dev/null | grep -E "[:.]$PORT[[:space:]].*LISTEN" | awk '{print $NF}' | sort -u
}
stop_old() {
  for pid in $(port_pids); do
    [ -n "$pid" ] && [ "$pid" != "0" ] || continue
    WAS_RUNNING=1
    if command -v taskkill >/dev/null 2>&1; then taskkill //PID "$pid" //F >/dev/null 2>&1; else kill "$pid" 2>/dev/null; fi
  done
}

# 먼저 켜 둔 이 스크립트 창이 있으면 닫음 — 두 창이 서로 상대 서버를 끄고 다시 켜는 일을 막음
PID_FILE=".proposal_start.pid"
if [ -f "$PID_FILE" ]; then
  old_pid="$(cat "$PID_FILE" 2>/dev/null)"
  if [ -n "$old_pid" ] && [ "$old_pid" != "$$" ] && kill -0 "$old_pid" 2>/dev/null; then
    echo "먼저 켜 둔 디자인 평가서 창을 닫습니다."
    WAS_RUNNING=1
    kill "$old_pid" 2>/dev/null
    sleep 2
  fi
fi
echo "$$" > "$PID_FILE"

STOPPING=0
on_stop() {
  STOPPING=1
  echo
  echo "디자인 평가서 웹앱을 끕니다."
  kill "$SERVER_PID" 2>/dev/null
  stop_old
  [ "$(cat "$PID_FILE" 2>/dev/null)" = "$$" ] && rm -f "$PID_FILE"
  exit "${1:-0}"
}
trap 'on_stop 130' INT
trap 'on_stop 0' TERM HUP

stop_old
[ "${WAS_RUNNING:-0}" = 1 ] && OPEN_BROWSER=0
IP="$("$PY" -c "import socket;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.connect(('192.168.0.1',80));print(s.getsockname()[0])" 2>/dev/null || echo 이PC의IP)"

while true; do
  "$PY" -u -m proposal.web --host "$HOST" --port "$PORT" &
  SERVER_PID=$!
  up=0
  for _ in $(seq 1 40); do
    kill -0 "$SERVER_PID" 2>/dev/null || break
    if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/?t=$APP_TOKEN"; then up=1; break; fi
    sleep 0.5
  done
  if [ "$up" = 1 ]; then
    echo
    echo "=================================================================="
    echo "  디자인 평가서 웹앱 접속 확인됨"
    echo "  이 PC:   http://localhost:$PORT/?t=$APP_TOKEN"
    echo "  팀원:    http://$IP:$PORT/?t=$APP_TOKEN"
    echo "=================================================================="
    if [ "${OPEN_BROWSER:-}" = 1 ]; then
      OPEN_BROWSER=0
      url="http://localhost:$PORT/?t=$APP_TOKEN"
      if command -v cmd.exe >/dev/null 2>&1; then cmd.exe //c start "" "$url" >/dev/null 2>&1
      elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$url" >/dev/null 2>&1 &
      fi
    fi
  else
    echo "!! 서버가 응답하지 않습니다 — 위의 오류 메시지를 확인하세요."
  fi
  wait "$SERVER_PID"
  code=$?
  [ "$STOPPING" = 1 ] && exit 0
  echo "!! $(date '+%H:%M:%S') 서버가 꺼졌습니다(종료코드 $code). 5초 뒤 다시 켭니다... (그만두려면 Ctrl+C)"
  sleep 5
  stop_old
done
