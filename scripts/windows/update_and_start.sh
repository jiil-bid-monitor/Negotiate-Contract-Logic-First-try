#!/usr/bin/env bash
# 서버 PC: 최신 코드 받기 → (requirements.txt가 바뀌었으면 패키지 설치) → 웹앱 다시 켜기.
# 바탕화면 '지일 입찰 공고' 아이콘이 이 파일을 실행한다(scripts/windows/setup_shortcuts.ps1) — --open이면 켜진 뒤 브라우저도 엶.
# 이미 켜져 있던 웹앱 창은 webapp/start.sh가 알아서 닫는다. Ctrl+C로 끄면 창은 남고 명령을 칠 수 있음.

cd "$(dirname "$0")/../.." || exit 1
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v py >/dev/null 2>&1; then PY=py; else PY=python; fi
fi

fail() {
  echo
  echo "!! $1"
  read -r -p "엔터를 누르면 창을 닫습니다."
  exit 1
}

before="$(git rev-parse HEAD 2>/dev/null)"
git checkout main || fail "main으로 바꾸지 못했습니다 — 고친 파일이 남아 있는지 확인하세요(git status)."
git pull || fail "최신 코드를 받지 못했습니다 — 인터넷 연결이나 위 메시지를 확인하세요."
if [ -n "$before" ] && ! git diff --quiet "$before" HEAD -- requirements.txt; then
  echo "requirements.txt가 바뀌어 패키지를 설치합니다."
  "$PY" -m pip install -r requirements.txt || fail "패키지 설치에 실패했습니다."
fi
[ "${1:-}" = "--open" ] && export OPEN_BROWSER=1
# Ctrl+C로 웹앱을 꺼도 창은 남겨 두고 이 저장소 폴더에서 명령을 칠 수 있게(12/03 사용자 요청).
# 이 셸은 Ctrl+C에 꺼지지 않게 처리만 함('' 무시가 아니라 처리 — 무시는 웹앱까지 물려받아 Ctrl+C가 안 먹음)
trap ':' INT
bash webapp/start.sh
code=$?
trap - INT
[ "$code" = 130 ] || exit "$code"
echo
echo "웹앱을 껐습니다."
# 남은 창에서 웹앱을 다시 켜도 새 브라우저 탭이 열리지 않게(12/04 사용자 — 아이콘이 정한 OPEN_BROWSER가 남아 있었음)
unset OPEN_BROWSER
exec bash --login -i
