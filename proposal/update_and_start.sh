#!/usr/bin/env bash
# 서버 PC: 최신 코드 받기 → (requirements.txt가 바뀌었으면 패키지 설치) → 디자인 평가서 웹앱 다시 켜기.
# 바탕화면 '지일 디자인 평가서' 아이콘이 이 파일을 실행한다(scripts/windows/setup_proposal_shortcut.ps1) — --open이면 켜진 뒤 브라우저도 엶.
# 지금 받아 둔 브랜치 그대로 최신으로 받음(main으로 바꾸지 않음). Ctrl+C로 끄면 창은 남고 명령을 칠 수 있음.

cd "$(dirname "$0")/.." || exit 1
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
[ -f proposal/web.py ] || fail "이 폴더에 디자인 평가서 웹앱이 없습니다 — 지금 브랜치: $(git branch --show-current)"
before="$(git rev-parse HEAD 2>/dev/null)"
git pull || fail "최신 코드를 받지 못했습니다 — 인터넷 연결이나 위 메시지를 확인하세요."
if [ -n "$before" ] && ! git diff --quiet "$before" HEAD -- requirements.txt; then
  echo "requirements.txt가 바뀌어 패키지를 설치합니다."
  "$PY" -m pip install -r requirements.txt || fail "패키지 설치에 실패했습니다."
fi
[ "${1:-}" = "--open" ] && export OPEN_BROWSER=1
trap ':' INT
bash proposal/start.sh
code=$?
trap - INT
[ "$code" = 130 ] || exit "$code"
echo
echo "디자인 평가서 웹앱을 껐습니다."
unset OPEN_BROWSER
exec bash --login -i
