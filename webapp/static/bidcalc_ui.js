"use strict";
// 투찰 계산기 탭 화면 — 21라인 "복수예가산출프로그램 v0.1" 모양. 계산은 bidcalc.js(BidCalc),
// 공고 값 불러오기는 서버 /api/bidcalc. 화면(index.html) 본 스크립트와 이름이 겹치지 않게 쓰는 도구를 여기 안에 둔다
// (2026-10-19 화면 이식 — 본 스크립트의 $는 getElementById라 모양이 다르다).

(function () {
  const C = window.BidCalc;
  // 고른 회사 이름(index.html 회사 고르기 — 2026-11-24 그리다도 투찰 계산기). 투찰 기록·개찰 결과의 '우리 회사' 표시
  const OWN = (typeof CO_NAME === "string" && CO_NAME) || "지일";
  const $ = (sel) => document.querySelector(sel);
  const esc = (v) => String(v ?? "").replace(/([다요])\s+—\s+/g, "$1. ").replace(/\s+—\s+/g, ": ").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // 접속 토큰은 쿠키로 간다(처음 ?t= 주소로 들어올 때 서버가 심음)
  const api = async (path) => {
    const res = await fetch(path, { credentials: "same-origin" });
    const data = await res.json().catch(() => ({ error: `서버 응답을 읽지 못했습니다 (HTTP ${res.status})` }));
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  };
  // 금액 — 단가(소수점) 계산이면 소수점 둘째 자리까지 보임
  const won = (v) => (v == null || Number.isNaN(v) ? "-" : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 2 }));
  // 소수 넷째 자리까지 늘 표시(21라인 표기 — 97.0000 · -3.0000 · 100.4286, 10/22 캡처), -0은 0.0000
  const p4 = (v) => (v == null || Number.isNaN(v) ? "-" : (Number(v.toFixed(4)) || 0).toFixed(4));
  // 번호 동그라미 — ①② 같은 글자는 글꼴에 따라 너무 작게 나와(10/15 제보) 숫자에 원 테두리를 그린다
  // 가운데 정렬은 글자 폭 기준이라 "1"처럼 잉크가 한쪽에 쏠린 숫자는 치우쳐 보임(10/22 제보) — 실제 글꼴로 잉크 중심을 재서 그만큼 옮김
  const NUM_SHIFT = {};
  const numShift = (n) => {
    if (n in NUM_SHIFT) return NUM_SHIFT[n];
    let shift = 0;
    try {
      const ctx = document.createElement("canvas").getContext("2d");
      ctx.font = "700 105px Arial, Helvetica, sans-serif"; // .calc-num 글자의 10배 — 소수점 정밀도
      const m = ctx.measureText(String(n));
      shift = ((m.actualBoundingBoxRight - m.actualBoundingBoxLeft) / 2 - m.width / 2) / 10;
    } catch (e) { /* 못 재면 그대로 */ }
    return (NUM_SHIFT[n] = Math.round(shift * 100) / 100);
  };
  const circled = (n) => `<span class="calc-num"><span style="transform:translateX(${-numShift(n)}px)">${n}</span></span>`;
  const numIn = (id) => {
    const v = parseFloat(String($(id).value).replace(/[,\s원%+]/g, ""));
    return Number.isFinite(v) ? v : null;
  };
  const setNum = (id, v) => { $(id).value = v == null ? "" : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 4 }); };
  const radio = (name) => parseInt(document.querySelector(`input[name="${name}"]:checked`).value, 10);

  // SLOTS[i] = i+1번 칸의 예비가격(배치 순서). SORTED = 금액순
  let SLOTS = [], AUTO = [], SHOW_SORTED = false;
  const SELECTED = new Set();

  // 추출범위(기초금액 아래 -N개 / 위 +N개) — 합이 예가개수가 되게 서로 맞춘다
  function fillRange(down) {
    const n = radio("cN");
    const d = Math.max(0, Math.min(n, down));
    $("#cDown").innerHTML = Array.from({ length: n + 1 }, (_, i) => `<option value="${i}"${i === d ? " selected" : ""}>-${i}개</option>`).join("");
    $("#cUp").innerHTML = Array.from({ length: n + 1 }, (_, i) => `<option value="${i}"${i === n - d ? " selected" : ""}>+${i}개</option>`).join("");
  }
  const defaultDown = () => (radio("cN") === 15 ? 8 : 5);  // 행자부: 아래 8 · 위 7
  fillRange(defaultDown());
  $("#cDown").addEventListener("change", () => fillRange(parseInt($("#cDown").value, 10)));
  $("#cUp").addEventListener("change", () => fillRange(radio("cN") - parseInt($("#cUp").value, 10)));
  document.querySelectorAll('input[name="cN"]').forEach((r) => r.addEventListener("change", () => {
    fillRange(defaultDown());
    SLOTS = []; SELECTED.clear(); render();
  }));
  document.querySelectorAll('input[name="cTake"]').forEach((r) => r.addEventListener("change", () => { SELECTED.clear(); AUTO = []; render(); }));

  const aValue = () => ($("#cAOn").checked ? numIn("#cA") || 0 : 0);
  // 기타설정(21라인과 같은 세 상자): 소수점 종류 · 예정가격/투찰금액 절상·절사·사사오입 · 끝자리 단위
  // 단위는 예정가격·투찰금액 둘 다에 적용. 단가도 "원미만" = 1원(10/22 21라인 대조 — ④⑧⑩⑬ 예정가격 123,853,611, 총액과 같음)
  function rounding() {
    const [planned, bid] = $("#cRoundMode").value.split("/");
    const unit = parseInt($("#cRoundUnit").value, 10);
    return { planned, bid, unit };
  }

  function generate(method) {
    $("#cMsg").textContent = "";
    try {
      // 21라인은 행자부·조달청 버튼을 누르면 변동폭을 표 범위로 바꿈(행자부 −3~3, 조달청 −2~2 — 10/22 캡처). 15개만(표가 15구간)
      if (radio("cN") === 15 && (method === "mois" || method === "pps")) {
        const w = method === "mois" ? 3 : 2;
        $("#cLo").value = -w; $("#cHi").value = w;
      }
      const prices = C.makePrices({
        basis: numIn("#cBasis"), lo: numIn("#cLo"), hi: numIn("#cHi"), n: radio("cN"), method,
        down: parseInt($("#cDown").value, 10), up: parseInt($("#cUp").value, 10), decimal: $("#cDecimal").value,
      });
      SLOTS = prices;  // 21라인처럼 만든 순서 그대로 번호(섞지 않음 — 10/22 캡처 대조). 섞기는 랜덤배치 버튼
      SELECTED.clear(); AUTO = []; SHOW_SORTED = false;
      render();
    } catch (err) { $("#cMsg").textContent = err.message; }
  }
  document.querySelectorAll(".calc-btns [data-method]").forEach((b) => b.addEventListener("click", () => generate(b.dataset.method)));

  // 반전배치(21라인 버튼, 10/22 캡처): 지금 번호 순서를 거꾸로 — ①↔⑮. 21라인은 반전 직후 백분율 칸만 예전 순서로 남는데
  // (번호를 고르면 다시 맞춰짐) 그건 따라 하지 않는다
  $("#cReverse").addEventListener("click", () => {
    if (!SLOTS.length) return;
    SLOTS = SLOTS.slice().reverse();
    SELECTED.clear(); AUTO = [];
    render();
  });
  $("#cRandom").addEventListener("click", () => {
    if (!SLOTS.length) return;
    SLOTS = C.shuffle(SLOTS);
    SELECTED.clear(); AUTO = [];
    render();
  });
  $("#cShowAll").addEventListener("click", () => { SHOW_SORTED = !SHOW_SORTED; render(); });
  $("#cPrint").addEventListener("click", () => window.print());

  function select(nos) {
    const n = SLOTS.length, take = radio("cTake");
    const valid = [...new Set(nos.filter((x) => x >= 1 && x <= n))];
    if (valid.length !== take) { $("#cMsg").textContent = `1~${n} 사이 서로 다른 번호 ${take}개를 넣으세요`; return; }
    $("#cMsg").textContent = "";
    SELECTED.clear(); valid.forEach((x) => SELECTED.add(x));
    render();
  }
  $("#cAnalyze").addEventListener("click", () => {
    if (!SLOTS.length) { $("#cMsg").textContent = "예비가격을 먼저 만드세요"; return; }
    select(["#cA1", "#cA2", "#cA3", "#cA4"].map((id) => parseInt($(id).value, 10)).filter(Number.isFinite));
  });
  $("#cAutoStart").addEventListener("click", () => {
    if (!SLOTS.length) { $("#cMsg").textContent = "예비가격을 먼저 만드세요"; return; }
    AUTO = C.pickRandom(SLOTS.length, radio("cTake"));
    $("#cAuto").innerHTML = AUTO.map(circled).join("");
  });
  $("#cAutoApply").addEventListener("click", () => { if (AUTO.length) select(AUTO); });

  $("#cPrices").addEventListener("change", (e) => {
    const box = e.target.closest("input[data-no]");
    if (!box) return;
    const no = Number(box.dataset.no), take = radio("cTake");
    if (box.checked && SELECTED.size >= take) {
      box.checked = false;
      $("#cMsg").textContent = `선택개수(${take}개)만큼 골랐습니다. 하나를 빼고 고르세요`;
      return;
    }
    $("#cMsg").textContent = "";
    if (box.checked) SELECTED.add(no); else SELECTED.delete(no);
    render();
  });

  function renderGrid() {
    const box = $("#cPrices");
    // 예비가격을 만들기 전에도 빈 표(번호만)를 보여 준다 — 21라인처럼
    const empty = !SLOTS.length;
    const slots = empty ? new Array(radio("cN")).fill(null) : SLOTS;
    const basis = numIn("#cBasis");
    const rows = Math.ceil(slots.length / 3);
    const cell = (price, no) => {
      if (price == null) {
        return `<div class="calc-price blank"><span class="no">${circled(no)}</span><span></span><span></span><span></span>
          <input type="checkbox" disabled aria-label="${no}번 (예비가격 없음)"></div>`;
      }
      const pct = basis ? (price / basis) * 100 : null;
      const on = no != null && SELECTED.has(no);
      return `<div class="calc-price${on ? " on" : ""}">
        <span class="no">${no != null ? circled(no) : ""}</span><span class="amt">${won(price)}</span>
        <span>${p4(pct)}</span><span>${pct == null ? "-" : p4(pct - 100)}</span>
        ${no != null ? `<input type="checkbox" data-no="${no}" aria-label="${no}번 선택"${on ? " checked" : ""}>` : "<span></span>"}</div>`;
    };
    const head = `<div class="calc-phead"><span>NO</span><span>예비가격</span><span>백분율</span><span>변동률</span><span>선택</span></div>`;
    let html = "";
    for (let c = 0; c < 3; c++) {
      html += `<div class="calc-pcol">${head}`;
      for (let r = 0; r < rows; r++) {
        const i = c * rows + r;
        if (i < slots.length) html += cell(slots[i], i + 1);
      }
      html += "</div>";
    }
    if (SHOW_SORTED && !empty) {
      const sorted = SLOTS.map((p, i) => ({ p, no: i + 1 })).sort((a, b) => a.p - b.p);
      html += `<div class="calc-sorted"><h4 class="calc-h">전체 예가 (금액순)</h4><ol>${sorted.map((s) =>
        `<li><span>${circled(s.no)}</span><span>${won(s.p)}</span><span>${basis ? p4((s.p / basis) * 100) : "-"}</span></li>`).join("")}</ol></div>`;
    }
    box.innerHTML = html;
  }

  // ── 최저가낙찰제(12/23 사용자 요청) — 낙찰하한율이 없어 추천 대신 '원가·이익률 → 투찰금액'. 하한율 칸에 50 이상을 넣으면 평소 계산
  let LOWEST = false, LOW_RANGE_OK = true;  // 불러온 공고가 최저가낙찰제인가 · 복수예가(예정가격 범위를 말할 수 있는가)
  const lowestMode = () => LOWEST && !(numIn("#cRate") >= 50);
  const REC_TITLE = "추천 투찰금액: 비슷한 과거 공고의 개찰 결과 기준";
  function syncLowest() {
    const on = lowestMode();
    $("#cLow").hidden = !on;
    $("#cRec").hidden = on;
    if (NEGO) return;  // 협상 공고의 제목·추천 줄은 lookup이 정함
    document.querySelector(".calc-rec-bar").hidden = on;
    document.querySelector(".calc-rec .calc-h").textContent = on ? "최저가낙찰제" : REC_TITLE;
  }
  // 패널 값을 채우고 원가 기준 투찰금액을 돌려줌
  function renderLowest() {
    const bid = C.lowestBid({ cost: numIn("#cLowCost"), margin: numIn("#cLowMargin"), addVat: $("#cLowVat").checked, unit: rounding().unit });
    const range = LOW_RANGE_OK ? C.lowestRange({ basis: numIn("#cBasis"), lo: numIn("#cLo"), hi: numIn("#cHi") }) : null;
    $("#cLowBid").textContent = bid != null ? `${won(bid)}원` : "-";
    $("#cLowSafe").textContent = range ? `${won(range.safe)}원 이하` : "-";
    $("#cLowMax").textContent = range ? `${won(range.max)}원` : "-";
    const warn = !range || bid == null ? "" : bid > range.max ? "예정가격 초과" : bid > range.safe ? "예정가격 초과 가능" : "";
    $("#cLowWarn").textContent = warn;
    $("#cLowWarn").hidden = !warn;
    return bid;
  }

  function renderResult() {
    syncLowest();
    const take = radio("cTake");
    const basis = numIn("#cBasis");
    const nos = [...SELECTED].sort((a, b) => a - b);
    $("#cPicked").innerHTML = nos.length ? nos.map(circled).join("") : "-";
    $("#cAuto").innerHTML = AUTO.length ? AUTO.map(circled).join("") : "-";
    const done = SLOTS.length && nos.length === take;
    const r = rounding();
    const picks = nos.map((no) => SLOTS[no - 1]);
    const planned = done ? C.plannedPrice(picks, r.planned, r.unit) : null;
    // 투찰금액은 화면 단위(백원·천원…)로 자른 예정가격이 아니라 **원 단위 예정가격**(같은 절상·절사)에 하한율을 곱한 뒤 단위 처리 —
    // 21라인 캡처(10/22): 절사·천원 123,853,000 → 투찰 108,675,000, 절상·백원 123,853,700 → 108,675,400 (자른 값이면 108,674,000·108,675,500)
    const plannedWon = done ? C.plannedPrice(picks, r.planned, 1) : null;
    // floor = 모의 예정가격의 하한선에 붙인 금액(21라인과 같은 계산) — 10/29 사용자 결정: 이건 '하한선 조건'으로만 보고,
    // 투찰금액은 아래 추천 칸(투찰 경향)이 고른 금액으로. 추천이 없을 때만 예전처럼 하한선 금액을 투찰금액으로 씀
    const floor = planned ? C.bidAmount({ planned: plannedWon, lowerRate: numIn("#cRate"), a: aValue(), how: r.bid, unit: r.unit }) : null;
    const average = done ? nos.reduce((sum, no) => sum + SLOTS[no - 1], 0) / nos.length : null;  // 끝자리 처리 전 평균
    const netBid = planned ? C.netCostBid({ average, basis, netCost: numIn("#cNet"), rate: NET_RULE ? NET_RULE.rate : 98 }) : null;
    // 공고문에 순공사원가 조건이 있고(예정가격 상한이 있으면 모의 예정가격이 그 아래일 때) 그 선이 하한선보다 높으면 그 선이 조건
    const netApplies = netBid != null && NET_RULE && !(NET_RULE.limit && planned >= NET_RULE.limit);
    const gate = floor != null && netApplies ? Math.max(floor, netBid) : floor;
    const gateName = netApplies && netBid > floor ? `순공사원가 ${NET_RULE.rate}% 선` : "하한선";
    if (lowestMode()) {
      const low = renderLowest();
      CURRENT = low == null ? null : { bid: low, rate: null, method: "최저가 원가 기준", planned: planned || null };
      fillRecordBid();
      const under = netApplies && low != null && low < netBid;
      $("#cBid").innerHTML = low != null ? `<span class="calc-final">${won(low)}</span>${under ? `<div class="calc-sub ng">순공사원가 ${NET_RULE.rate}% 선 아래</div>` : ""}` : "원가·이익률 필요";
      $("#cNetBid").innerHTML = netBid != null ? `<span>${won(netBid)}</span>` : "-";
      const lowRows = [["기초금액", basis, basis ? "100.0000" : "-"], ["예정가격 (모의 추첨 1회)", planned, basis && planned ? p4((planned / basis) * 100) : "-"], ["투찰금액", low, ""]]
        .filter(([, v]) => v != null);
      $("#cSummary").innerHTML = lowRows.map(([k, v, rate]) => `<tr><td>${esc(k)}</td><td class="num">${won(v)}</td><td class="num">${rate}</td></tr>`).join("");
      return;
    }
    // 하한선 조건(10/29 사용자 결정): 추천 순서(REC_PICK.order — 고른 방식 → 통과 조건을 만족하는 나머지 → 그 밖)대로 보며
    // 모의 예정가격 하한선 이상인 첫 방식의 금액을 투찰금액으로. 모두 아래면 고른 방식 그대로 두고 미달로 표시
    let used = REC_PICK, fallback = false, allBelow = false;
    if (REC_PICK && gate != null && recBid(REC_PICK.rate) != null) {
      const byName = Object.fromEntries(REC_OPTIONS.map((o) => [o.name, o]));
      const first = (REC_PICK.order || [REC_PICK.name]).map((n) => byName[n]).find((o) => o && recBid(o.rate) != null && recBid(o.rate) >= gate);
      if (!first) { used = null; allBelow = true; }  // 모든 방식이 하한선 아래 — 하한선 금액을 씀
      else if (first.name !== REC_PICK.name) { used = first; fallback = true; }
    }
    const rec = used ? recBid(used.rate) : null;
    const bid = rec != null ? rec : gate;
    // 투찰 기록 칸(2026-11-06)에 넘길 지금 금액·근거
    // 투찰 기록 칸 = 추천 칸이 고른 금액 그대로(11/06 사용자 결정 — 모의 하한선은 난수표의 모의 값이라 기록 금액을 바꾸지 않음, 경고 문구도 안 붙임).
    // 추천이 없을 때만 난수표 투찰금액(모의 하한선)
    const pickBid = REC_PICK ? recBid(REC_PICK.rate) : null;
    CURRENT = REC_LOADING ? null
      : pickBid != null ? { bid: pickBid, rate: REC_PICK.rate, method: label(REC_PICK.name) + shiftTag(), planned: planned || null }
      : bid != null ? { bid, rate: null, method: "모의 추첨 하한선 금액", planned: planned || null } : null;
    fillRecordBid();
    const higher = bid != null && netBid != null && netBid > bid;
    $("#cPlanned").textContent = planned ? won(planned) : "-";
    const recNote = rec != null
      ? `<div class="calc-sub">위 추천 칸의 '${esc(label(used.name))}' 금액 · 기준 사정률 ${pct(used.rate)}${used.track && used.track.tried
        ? ` · 비슷한 과거 공고에서 하한선 통과 ${Math.round((used.track.valid / used.track.tried) * 100)}%` : ""}</div>`
        + (fallback ? `<div class="calc-sub">'${esc(label(REC_PICK.name))}' 금액은 이번 모의 추첨 ${gateName}보다 낮아, 다음 순위 방식 금액으로 바꿨어요</div>` : "")
      : allBelow ? `<div class="calc-sub ng">추천 방식 금액이 모두 이번 모의 추첨 ${gateName}보다 낮아, 그 선의 금액을 썼어요</div>`
      : `<div class="calc-sub">추천이 없어 모의 추첨 하한선 금액을 썼어요</div>`;
    const floorCheck = rec != null && gate != null
      ? `<div class="calc-sub ${rec >= gate ? "ok" : "ng"}">이번 모의 추첨 ${gateName} ${won(gate)} 대비 ${rec >= gate ? `✓ ${won(rec - gate)}원 위` : `✗ ${won(gate - rec)}원 아래`}
        ${tip(`위 표에서 고른 번호로 계산한 <b>모의</b> 예정가격 기준이에요. 실제 예정가격은 개찰 때 업체들이 고른 번호로 정해져 이 값과 달라요. 실제로 통과할 가능성은 위 추천 칸의 '하한선 통과' 비율을 보세요.${NET_RULE
          ? `<br><br>공고문 순공사원가 조건: ${NET_RULE.limit ? `예정가격 ${NET_RULE.limit / 1e8}억 원 미만이면 ` : ""}순공사원가의 ${NET_RULE.rate}% 미만 투찰은 제외: 하한선과 이 선 중 높은 쪽을 넘어야 해요.<br><span class="calc-sub">${esc(NET_RULE.quote || "")}</span>`
          : ""}`)}</div>`
      : "";
    if (REC_LOADING) {
      $("#cBid").innerHTML = `<span class="calc-sub">추천 계산 중…</span>`;
    } else $("#cBid").innerHTML = bid != null ? `<span${higher ? "" : ' class="calc-final"'}>${won(bid)}</span>${recNote}${floorCheck}`
      : (REC_PICK && !(numIn("#cBasis") > 0) ? "기초금액 필요" : planned ? "하한율 필요" : "-");
    $("#cNetBid").innerHTML = netBid != null ? `<span${higher ? ' class="calc-final"' : ""}>${won(netBid)}</span>` : "-";
    if (!planned && rec == null) {
      $("#cSummary").innerHTML = `<tr><td colspan="3" class="why">${SLOTS.length ? `번호를 ${take}개 고르세요 (${nos.length}/${take})` : "예비가격을 만들고 번호를 고르면 나옵니다."}</td></tr>`;
      return;
    }
    const rows = [
      ["기초금액", basis, basis ? "100.0000" : "-"],
      ["예정가격 (모의 추첨 1회)", planned, basis && planned ? p4((planned / basis) * 100) : "-"],
      ["하한선 (모의 추첨 기준)", floor, ""],
      ...(netApplies ? [[`순공사원가 ${NET_RULE.rate}% 선 (모의 추첨 기준, 공고문 조건)`, netBid, ""]] : []),
      [rec != null ? "투찰금액 (추천)" : "투찰금액", REC_LOADING ? null : bid, rec != null ? `${p4(used.rate)} (기준 사정률)` : ""],
    ].filter(([, v]) => v != null);
    if (netBid != null && !netApplies) rows.push(["순공사원가 투찰가격", netBid, ""]);
    $("#cSummary").innerHTML = rows.map(([k, v, rate]) => `<tr><td>${esc(k)}</td><td class="num">${won(v)}</td><td class="num">${rate}</td></tr>`).join("");
  }

  function render() { renderGrid(); renderResult(); }

  // 금액 칸(기초금액·A값·순공사원가)은 칠 때마다 천 단위 쉼표(10/22 요청 — 21라인 "30,000,000"처럼). 커서는 같은 숫자 뒤에 둔다
  function commaInput(el) {
    const caret = el.selectionStart ?? el.value.length;
    const digitsBefore = el.value.slice(0, caret).replace(/[^\d.]/g, "").length;
    const raw = el.value.replace(/[^\d.]/g, "");
    if (!raw) { el.value = ""; return; }
    const [int, frac] = raw.split(".");
    const out = Number(int || 0).toLocaleString("ko-KR") + (frac != null ? "." + frac : "");
    el.value = out;
    let seen = 0, pos = 0;
    while (pos < out.length && seen < digitsBefore) { if (/[\d.]/.test(out[pos])) seen++; pos++; }
    el.setSelectionRange(pos, pos);
  }
  ["#cBasis", "#cA", "#cNet", "#cLowCost"].forEach((id) => $(id).addEventListener("input", (e) => commaInput(e.target)));
  ["#cRate", "#cA", "#cNet", "#cLo", "#cHi", "#cLowCost", "#cLowMargin"].forEach((id) => $(id).addEventListener("input", renderResult));
  $("#cLowVat").addEventListener("change", renderResult);
  ["#cAOn", "#cDecimal", "#cRoundMode", "#cRoundUnit"].forEach((id) => $(id).addEventListener("change", renderResult));
  $("#cBasis").addEventListener("input", render);

  // 공고번호로 불러오기
  const lookupMsg = (msg, err = false) => { $("#cLookupMsg").textContent = msg; $("#cLookupMsg").classList.toggle("err", err); };
  // 공고번호 모양(R26BK01778736, 차수 "-000"이 붙어도 됨) — 글자 수·문자가 틀리면 나라장터에 묻기 전에 다시 입력하게
  const NOTICE_NO_RE = /^[A-Z0-9]{10,14}(-\d{1,3})?$/;
  const badNo = (msg) => { lookupMsg(msg, true); $("#cNo").focus(); $("#cNo").select(); };
  // 못 찾은 공고면 앞 공고 값이 남지 않게 위 표·입력칸을 비움
  const clearForm = () => {
    ["#cTitle", "#cInst", "#cNoShow", "#cLicense", "#cEst", "#cStd", "#cContract"].forEach((id) => { $(id).textContent = "-"; });
    ["#cBasis", "#cRate", "#cA", "#cNet", "#cLowCost", "#cLowMargin"].forEach((id) => { $(id).value = ""; });
    $("#cLowVat").checked = false; LOWEST = false;
    $("#cAOn").checked = false;
    $("#cAItems").innerHTML = "";
    $("#cNotes").innerHTML = "";
    SLOTS = []; SELECTED.clear(); AUTO = []; $("#cAuto").textContent = "-";
    REC_TICKET++;  // 앞 공고 추천이 늦게 와도 버림
    LAST_NOTICE = null; REC_BID_EDITED = false; $("#cRecOut").value = ""; syncRecActual();
    WORK = ""; REC_METHOD = ""; NET_RULE = null; REGION_LIMITED = null; REC_PICK = null; REC_OPTIONS = []; REC_LAST = null; NEGO = null; $("#cRec").textContent = "";
    render();
  };
  async function lookup() {
    const no = $("#cNo").value.replace(/\s/g, "").toUpperCase();
    if (!no) { badNo("공고번호를 입력하세요"); return; }
    if (!NOTICE_NO_RE.test(no)) { badNo(`공고번호 "${no}" 형식이 맞지 않습니다. 다시 입력하세요 (예: R26BK01778736)`); return; }
    $("#cNo").value = no;
    lookupMsg("불러오는 중…");
    $("#cLookup").disabled = true;
    let d = null;
    try {
      d = await api(`/api/bidcalc?no=${encodeURIComponent(no)}`);
      // 조회 실패면 앞 공고 값이 남아 추천·투찰 기록이 앞 공고 기준이 됐음(11/30 교차 검증) — 비움
      if (d.lookup_error) { clearForm(); lookupMsg("나라장터 조회 실패: 잠시 뒤 다시 불러오세요", true); return; }
      if (d.found === false) { clearForm(); badNo(`공고번호 ${d.notice_no || no}를 나라장터에서 찾지 못했습니다. 공고번호를 확인해 다시 입력하세요`); return; }
      const text = (id, v) => { $(id).textContent = v || "-"; };
      LAST_NOTICE = { noticeNo: d.notice_no || no.replace(/-\d+$/, ""), noticeOrd: d.notice_ord || "", title: d.title || "",
        institution: d.institution || "", workType: d.work_type || "", contractMethod: d.contract_method || "", awardMethod: [d.award_method, d.standard].filter((v) => v && v.includes("최저가"))[0] || d.award_method || "", openingAt: d.opening_at || "", closingAt: d.closing_at || "" };
      REC_BID_EDITED = false; recordMsg("");
      $("#cRecBid").value = ""; CURRENT = null;
      // 제한적최저가는 하한율이 있는 방식이라 여기 아님(하한율을 못 읽었으면 평소처럼 경고)
      LOWEST = !d.nego && /최저가/.test(`${d.award_method || ""} ${d.standard || ""}`.replace(/\s/g, "").replaceAll("제한적최저가", ""));
      REC_TICKET++; REC_LOADING = false; REC_LAST = null; $("#cRecMsg").textContent = ""; $("#cRecBtn").disabled = false;  // 앞 공고 추천이 늦게 와도 버림
      LOW_RANGE_OK = !d.price_method || /복수/.test(d.price_method);
      $("#cLowCost").value = ""; $("#cLowMargin").value = ""; $("#cLowVat").checked = false;
      NEGO = null;
      REC_PICK = null; REC_OPTIONS = [];  // 앞 공고의 추천 사정률이 하한율 없는 공고 금액에 남지 않게(11/25)
      text("#cTitle", d.title);
      text("#cInst", d.institution);
      text("#cNoShow", d.notice_no ? `${d.notice_no}${d.notice_ord ? "-" + d.notice_ord : ""}` : "");
      text("#cLicense", (d.licenses || []).join(", "));
      text("#cEst", d.est_price ? `${won(d.est_price)}원` : "");
      text("#cStd", d.award_method);
      text("#cContract", d.contract_method);
      // 못 찾은 값은 비움 — 앞 공고 값이 남으면 그 값으로 계산됨(10/22 휘문고: 제천 하한율 85.495가 남음)
      setNum("#cBasis", d.basis);
      // 나라장터·공고문 어디에도 없는 값은 비워서 "-"로 보임(21라인과 같게, 10/23 사용자 요청 — 10/22의 "방식 기본값으로 채움"을 대체)
      $("#cLo").value = d.range_lo ?? "";
      $("#cHi").value = d.range_hi ?? "";
      $("#cRate").value = d.lower_rate ?? "";
      // 예비가격 소수점 처리기준(기본서): 시설공사·감리/설계 용역은 100원 미만 올림, 그 밖은 총액(1원 미만 올림)
      $("#cDecimal").value = d.work_type === "공사" || /감리|설계\s*용역/.test(d.title || "") ? "cnst" : "total";
      setNum("#cA", d.a_value || null);
      $("#cAOn").checked = !!d.a_applies && (d.a_value || 0) > 0;
      setNum("#cNet", d.net_cost || null);
      NET_RULE = d.net_rule || null;
      REGION_LIMITED = typeof d.region_limited === "boolean" ? d.region_limited : null;
      if (d.price_count === 10 || d.price_count === 15) {
        document.querySelector(`input[name="cN"][value="${d.price_count}"]`).checked = true;
        fillRange(defaultDown());
      }
      const items = d.a_items || [];
      $("#cAItems").innerHTML = items.length
        ? `${items.map((i) => `${esc(i.name)} ${won(i.amount)}`).join(" + ")}${d.a_applies ? "" : ": A값 적용 표시가 없는 공고"}`
        : "";
      // 발주기관·기초금액 출처·예비가격 방식·예가방법 안내 줄은 안 씀(11/26 사용자) — 복수예가가 아닌 공고 경고와 서버 경고만
      const notes = [];
      REC_METHOD = d.method === "mois" ? "행자부" : d.method ? "조달청" : "";
      if (d.price_method && !/복수/.test(d.price_method)) notes.push(`예가방법: ${d.price_method}: 복수예비가격 추첨이 없는 공고, 계산기 결과는 참고만`);
      notes.push(...(d.notes || []));
      $("#cNotes").innerHTML = notes.map((n) => `<div>${esc(n)}</div>`).join("");
      lookupMsg(d.basis != null ? "불러옴" : "일부만 불러옴");
      SLOTS = []; SELECTED.clear(); AUTO = []; $("#cAuto").textContent = "-";
      render();
      const auto = autoRun(d.method);
      if (auto) $("#cNotes").insertAdjacentHTML("beforeend", `<div class="calc-auto">${esc(auto)}</div>`);
      WORK = d.work_type || "";
      NEGO = d.nego || null;
      $("#cRec").textContent = "";  // 앞 공고의 기준 금액 칸이 남지 않게
      // 협상 공고면 사정률 추천 줄(경쟁 규모·추천 보기)을 숨기고 제목도 바꿈
      document.querySelector(".calc-rec-bar").hidden = !!NEGO;
      document.querySelector(".calc-rec .calc-h").textContent = NEGO
        ? "가격 점수표: 협상에 의한 계약(제안요청서 입찰가격 평정산식)" : REC_TITLE;
      renderResult();  // 협상·최저가 여부가 정해진 뒤 패널·제목을 맞춤
      if (NEGO) renderNego();  // 협상 공고 — 하한율이 없어 사정률 추천 대신 가격 점수표(11/12)
      else if (!lowestMode() && d.basis != null && d.lower_rate != null) recommend();
    } catch (err) {
      if (!d) clearForm();  // 웹앱에 못 닿음 — 앞 공고 값이 남지 않게
      lookupMsg(`실패: ${err.message}`, true);
    } finally {
      $("#cLookup").disabled = false;
    }
  }
  // 불러온 뒤 자동 계산(2026-10-23 사용자 요청): 발주기관 판단에 맞는 추출 버튼 → 무작위 번호(선택개수만큼) → 예정가격·투찰금액.
  // 모의 추첨 1회일 뿐 — 실제 예정가격은 개찰 때 업체들이 고른 번호로 정해짐. 기초금액이 없으면 하지 않음
  function autoRun(method) {
    const missing = [["기초금액", "#cBasis"], ["변동폭", "#cLo"], ["변동폭", "#cHi"]].filter(([, id]) => numIn(id) == null).map(([n]) => n);
    if (missing.length) return `자동 계산 안 함: ${[...new Set(missing)].join("·")} 정보 없음(-)`;
    const plan = C.autoPlan({ method, lo: numIn("#cLo"), hi: numIn("#cHi"), n: radio("cN") });
    generate(plan.method);
    if (!SLOTS.length) return "";
    AUTO = C.pickRandom(SLOTS.length, radio("cTake"));
    select(AUTO);
    return "";  // 자동 계산 안내 줄은 안 씀(11/26 사용자)
  }

  // ── 협상에 의한 계약 — 가격 점수표(11/12 사용자 요청) ──
  // 협상 공고는 낙찰하한율이 없어 사정률 추천이 맞지 않음. 제안요청서의 입찰가격 평정산식(서버 nego/negoprice가 읽음)으로
  // '내 제안가격 × 다른 업체 최저가' 점수표를 그림. 기준 금액(예정가격 — 기초금액, 없으면 추정가격 × 1.1)은 고칠 수 있음
  let NEGO = null;
  const NEGO_MINE = [100, 98, 95, 93, 90, 88, 85, 83, 80, 78, 75, 72, 70, 69];
  const NEGO_RIVALS = [95, 90, 85, 80, 75];
  function renderNego() {
    const r = NEGO.rule, f = (v) => Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 2 });
    const base = ($("#cNegoBase") && numIn("#cNegoBase")) || NEGO.base;
    const formula = `가격 배점 <b>${f(r.weight)}점</b> · 내 가격이 ${r.base} ${f(r.upper)}% 이상: 배점 × (최저가 ÷ 내 가격)
      · ${f(r.upper)}% 미만: 배점 × (최저가 ÷ ${f(r.upper)}% 금액) + ${f(r.bonus)} × (${f(r.upper)}% 금액 − 내 가격) ÷ (${f(r.upper)}% − ${f(r.lower)}% 금액)
      · ${f(r.lower)}% 미만: 배점의 ${f(r.under)}% · 최저가가 ${f(r.floor)}% 미만이면 ${f(r.floor)}%로 계산`;
    const src = NEGO.rule_found
      ? `제안요청서 '${esc(r.file || "")}'의 입찰가격 평정산식${r.kind ? `(${r.kind}계약)` : ""}`
      : "제안요청서에서 식을 못 찾음: 지방계약 기본 식으로 계산";
    let over = false;
    const rows = base > 0 ? NEGO_MINE.map((m) => {
      const price = (base * m) / 100;
      const cells = NEGO_RIVALS.map((x) => {
        const v = C.negoScore(price, (base * x) / 100, base, r);
        if (v != null && v > r.weight + 1e-9) over = true;
        const cls = v == null ? "" : m < r.lower ? " class=\"nego-low\"" : v > r.weight + 1e-9 ? " class=\"nego-over\"" : "";
        return `<td${cls}>${v == null ? "-" : v.toFixed(2)}</td>`;
      }).join("");
      return `<tr><th>${m}%</th><td class="num">${won(Math.round(price))}</td>${cells}</tr>`;
    }).join("") : "";
    $("#cRec").innerHTML = `<div class="rec-flag">협상에 의한 계약 공고: <b>가격 점수표</b></div>
      <div class="nego-bar"><label>기준 금액(${esc(r.base)}) <input id="cNegoBase" inputmode="numeric" value="${base ? won(base) : ""}"> 원</label>
        <span class="why">${base ? `처음 값: ${esc(NEGO.base_source || "")}` : "기준 금액을 넣어 주세요"}: 실제 ${esc(r.base)}과 다를 수 있음</span></div>
      <div class="why nego-formula">${formula} ${tip(`${esc(src)}${r.quote ? `<br><br>원문: ${esc(r.quote)}` : ""}`)}</div>
      ${rows ? `<table class="nego-table"><thead><tr><th>내 제안가격</th><th>금액</th>
          <th colspan="${NEGO_RIVALS.length}">다른 업체 최저가(${esc(r.base)} 대비)에 따른 내 가격 점수</th></tr>
          <tr><th></th><th></th>${NEGO_RIVALS.map((x) => `<th>${x}%</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table>` : ""}
      ${over ? `<div class="rec-warn">식대로 계산하면 ${f(r.upper)}% 미만 가격에서 배점(${f(r.weight)}점)을 넘는 칸이 있음</div>` : ""}
      <div class="why">${f(r.lower)}% 미만: 배점의 ${f(r.under)}%(${f((r.weight * r.under) / 100)}점)</div>`;
    const inp = $("#cNegoBase");
    inp.addEventListener("input", (e) => commaInput(e.target));
    inp.addEventListener("change", renderNego);
  }

  // 추천 사정률(2026-10-28) — 위 입력칸(기초금액·하한율·변동폭·A값)과 불러온 공고의 업무로 서버에 묻는다.
  // 투찰금액은 계산기와 같은 기타설정(절상·절사·단위)으로 자름: 원 단위 예정가격(기초금액 × 사정률) → 하한율 → 끝자리
  let WORK = "";
  let LAST_NOTICE = null;  // 불러온 공고(투찰 기록용) — 공고번호·차수·공고명·발주처·업무
  let CURRENT = null;      // 지금 계산된 투찰금액과 근거(방식·기준 사정률)
  let REC_BID_EDITED = false;  // 투찰 기록 칸 금액을 사람이 고쳤나 — 고쳤으면 다시 계산돼도 덮지 않음
  // 공고문의 순공사원가 조건({rate, limit, quote, file}) — 있을 때만 투찰금액 조건으로 씀(10/29 사용자 결정: 98% 고정 조건 아님)
  let NET_RULE = null;
  let REGION_LIMITED = null;  // 지역제한 입찰인가(불러온 공고) — 추천 칸 경쟁 규모 가늠에 넘김(10/29)
  let REC_METHOD = "";  // 낙찰자 결정 기준(행자부/조달청) — 추천의 가중 KNN·간격 예측이 비슷한 공고 무게에 씀
  let REC_PICK = null;  // 추천 칸이 고른 방식(rate·name·track·order) — 위 계산기 '투찰금액'이 이걸로 정해짐(10/29)
  let REC_OPTIONS = [];  // 추천 칸 방식들 — 고른 방식이 모의 예정가격 하한선 아래면 order 순으로 다음 방식
  let REC_TICKET = 0;  // 추천 요청 번호 — 늦게 도착한 예전 요청 결과가 새 화면을 덮지 않게
  let REC_LOADING = false;  // 추천 계산 중 — 계산기 투찰금액 칸도 비워 둠
  // 소규모 공고 기준 사정률 낮추기(2026-11-30 사용자 결정): 추천이 '100곳 미만' 공고끼리 비교했을 때만 모든 방식의 기준 사정률에서 뺌.
  // 값은 이 브라우저에 기억(기본 0). 근거는 개발자 탭 '분석하기'의 기준 사정률 폭(소규모)
  let REC_LAST = null, REC_SHIFT = 0;
  const SMALL_KEY = "bidcalc-small-offset";
  const smallOff = () => { const v = parseFloat($("#cSmallOff").value); return Number.isFinite(v) && v > 0 ? Math.min(2, v) : 0; };
  try { const v = localStorage.getItem(SMALL_KEY); if (v != null) $("#cSmallOff").value = v; } catch (e) { /* 저장소 못 씀 */ }
  const shiftTag = () => (REC_SHIFT ? ` −${REC_SHIFT.toFixed(2)}%p` : "");
  const pct = (v, d = 3) => (v == null ? "-" : `${Number(v).toFixed(d)}%`);
  async function recommend() {
    const title = $("#cTitle").textContent.trim();
    const inst = $("#cInst").textContent.trim();
    const qs = new URLSearchParams({ scale: $("#cRecScale").value, work: WORK, title: title === "-" ? "" : title,
      inst: inst === "-" ? "" : inst, method: REC_METHOD });
    [["basis", "#cBasis"], ["lower", "#cRate"], ["lo", "#cLo"], ["hi", "#cHi"]].forEach(([k, id]) => {
      const v = numIn(id); if (v != null) qs.set(k, v);
    });
    if (NET_RULE && numIn("#cNet") > 0) { qs.set("net", numIn("#cNet")); qs.set("netrate", NET_RULE.rate); }
    if (REGION_LIMITED !== null) qs.set("rl", REGION_LIMITED ? "1" : "0");
    qs.set("a", aValue());
    // 계산 중엔 이전 추천을 지운 화면으로(10/29 사용자 요청 — 예전 공고의 추천 금액이 남아 헷갈림). 계산기 투찰금액도 추천 없이
    const ticket = ++REC_TICKET;
    REC_PICK = null; REC_OPTIONS = []; REC_LOADING = true; REC_LAST = null;
    renderResult();
    $("#cRec").innerHTML = "";
    $("#cRecMsg").textContent = "계산 중…";
    $("#cRecBtn").disabled = true;
    try {
      const d = await api(`/api/bidrecommend?${qs}`);
      if (ticket !== REC_TICKET) return;  // 그 사이 새로 요청했으면 늦게 온 이 결과는 버림
      REC_LOADING = false;
      renderRecommend(d);
      $("#cRecMsg").textContent = "";
    } catch (err) {
      if (ticket !== REC_TICKET) return;
      REC_PICK = null; REC_LOADING = false;
      renderResult();
      $("#cRec").innerHTML = "";
      $("#cRecMsg").textContent = `실패: ${err.message}`;
    } finally {
      if (ticket === REC_TICKET) $("#cRecBtn").disabled = false;
    }
  }
  function recBid(rate) {
    const basis = numIn("#cBasis"), lower = numIn("#cRate");
    if (!(basis > 0) || !(lower > 0)) return null;
    const r = rounding();
    const plannedWon = C.roundAmount((basis * rate) / 100, r.planned, 1);
    const bid = C.bidAmount({ planned: plannedWon, lowerRate: lower, a: aValue(), how: r.bid, unit: r.unit });
    // 공고문에 순공사원가 조건이 있으면 그 사정률의 순공사원가 선과 높은 쪽(10/29 — 하한선만 넘고 순공사원가 미달로 무효되는 금액을 추천하지 않게)
    const net = NET_RULE ? C.netCostBid({ average: (basis * rate) / 100, basis, netCost: numIn("#cNet"), rate: NET_RULE.rate }) : null;
    return net != null && net > bid && !(NET_RULE.limit && (basis * rate) / 100 >= NET_RULE.limit) ? net : bid;
  }
  // ── 추천 칸 화면(10/29 사용자 요청: 보기 쉽게 — 긴 설명은 ? 팝업으로) ──
  // 팝업은 공고 카드와 같은 .qual/.qtip(마우스를 대거나 누르면 열림, index.html placeTip이 위·아래 자리를 잡음)
  const tip = (html, right = false) =>
    `<span class="qual rec-i" tabindex="0" aria-label="설명"><span class="ico">?</span><span class="qtip${right ? " right" : ""}">${html}</span></span>`;
  // 서버 방식 이름 → 화면 이름·설명(다른 부서 사람도 읽게 쉬운 말로)
  const METHOD = {
    "추천(과거 1순위 최다)": ["과거 1순위 최다", "비슷한 과거 공고마다 '이 사정률이었으면 1순위'인 구간을 겹쳐 보고, 가장 많이 겹친 값이에요."],
    "추천(과거 5위 안 최다)": ["과거 5위 안 최다", "비슷한 과거 공고에서 5위 안에 가장 많이 들었을 값 중 가장 싼 값이에요."],
    "사정률 중앙값": ["과거 사정률 가운데값", "비슷한 과거 공고의 실제 사정률(예정가격 ÷ 기초금액)을 줄 세웠을 때 한가운데 값이에요. 그래서 하한선 통과는 절반쯤이에요."],
    "유효 70%": ["하한선 통과 70% 선", "과거 비슷한 공고 10건 중 7건에서 하한선을 넘었을 값이에요."],
    "유효 90%": ["하한선 통과 90% 선", "과거 비슷한 공고 10건 중 9건에서 하한선을 넘었을 값이에요. 대신 금액이 높아 순위는 밀려요."],
    "경향 추천(사정률 중앙 + 1~5위 간격)": ["경향 추천", "과거 사정률 가운데값에, 1~5위 업체들이 실제 사정률보다 얼마나 위로 썼는지(가운데 값)를 더한 값이에요."],
    "대규모 추천(사정률 분포 ÷ 경쟁 밀집)": ["대규모 경쟁 추천", "참가 업체가 많은 공고용이에요. 과거에 예정가격이 자주 나온 범위 안에서, 다른 업체들이 덜 몰린 금액을 골랐어요."],
    "추첨 모형 추천(번호 선택 경향 → 모의 추첨)": ["추첨 모형 추천", "과거 공고에서 업체들이 어느 번호를 많이 골랐는지 배워, 예정가격이 정해지는 추첨(업체마다 번호 2개 → 많이 뽑힌 4개 평균)을 여러 번 흉내 내고, 1순위가 될 가능성이 가장 높은 금액을 골랐어요."],
    "가중 KNN 추천(닮은 공고에 무게)": ["닮은 공고 가중 추천", "과거 공고를 넣고 빼는 대신, 이 공고와 닮은 정도(분야·업무·변동폭·하한율·발주 방식·지역·금액 규모·최근일수록)만큼 무게를 주고 1순위가 될 가능성이 가장 높은 금액을 골랐어요."],
    "간격 예측 추천(1순위 간격 부스팅)": ["1순위 간격 예측 추천", "공고 특성으로 '1순위 업체가 하한선보다 얼마나 위에 쓸지'를 학습 모델로 예측하고, 하한선과 1순위 사이에 들 가능성이 가장 높은 금액을 골랐어요."],
    "지일 실제 투찰(외주)": [`${OWN} 실제 투찰(참고)`, `비슷한 과거 공고에 ${OWN}이 실제로 낸 금액의 나라장터 결과예요${OWN === "지일" ? "(외주 추천값)" : ""}. 기준 사정률 칸은 그 공고들의 가운데 값이에요. 비교용 참고 줄이에요.`],
  };
  // 기준 사정률 — 이 금액을 정할 때 "예정가격 = 기초금액 × 이 값"으로 본 값(10/29: '가정 사정률'이 무슨 뜻인지 헷갈려 이름·설명을 바꿈)
  const RATE_HELP = "이 금액을 정할 때 '예정가격이 기초금액의 몇 %로 나올지'를 이 값으로 보고 계산했어요. 실제 사정률이 이 값보다 낮게 나오면 하한선을 넘고(통과), 높게 나오면 미달이에요. 높게 잡을수록 통과는 쉬워지지만 금액이 올라가 순위는 밀려요.";
  const label = (name) => (METHOD[name] ? METHOD[name][0] : name.startsWith("고정") ? name : name);
  const about = (name) => (METHOD[name] ? METHOD[name][1] : name.startsWith("고정")
    ? "공고와 상관없이 늘 같은 사정률로 쓰는 값이에요. 2020~24년 지일 이력으로 고른 값이고, 2025~26년 개찰 514건 검증에서 다른 방식들과 비슷하거나 조금 나은 성적이었어요." : "");
  const rate = (t, key) => (t && t.tried ? t[key] / t.tried : null);
  const pctOf = (v) => (v == null ? "-" : `${Math.round(v * 100)}%`);
  // 평균 순위(상위 몇 %, 하한선 미달은 꼴찌로 셈) — 1순위가 거의 안 나오는 공고에서 방식을 고르는 기준(10/29 사용자 결정 2안)
  const rankOf = (t) => (t && t.rank != null ? `${(t.rank * 100).toFixed(t.rank < 0.1 ? 1 : 0)}%` : "-");
  const cnt = (t, key) => (t && t.tried ? `${t[key]}/${t.tried}건` : "");

  function renderRecommend(raw) {
    REC_LAST = raw;
    REC_SHIFT = raw && raw.scale === "100곳 미만" ? smallOff() : 0;
    const d = REC_SHIFT ? structuredClone(raw) : raw;
    if (REC_SHIFT) {
      const down = (o) => { if (o && o.rate != null) o.rate = Math.round((o.rate - REC_SHIFT) * 1000) / 1000; };
      (d.options || []).forEach(down); down(d.pick);
    }
    const notes = (d.notes || []);
    if (!d.samples) {
      REC_PICK = null;
      renderResult();
      $("#cRec").innerHTML = notes.length ? notes.map((n) => `<div class="rec-warn">${esc(n)}</div>`).join("") : "비슷한 과거 공고가 없습니다.";
      return;
    }
    const p = d.pick, a = d.assessment, b = d.bidders;
    REC_PICK = p || null;
    REC_OPTIONS = d.options || [];
    renderResult();  // 위 계산기의 투찰금액을 추천 금액으로
    const large = b && b.median >= 100;
    // ① 추천 투찰금액 카드 — 금액 · 방식 · 핵심 숫자 3개(하한선 통과 / 5위 안 / 1순위), 설명은 ? 팝업
    let card = "";
    if (p) {
      const bid = recBid(p.rate), t = p.track;
      const how = p.mode === "crowd"
        ? `${about(p.name)}<br><br>· 하한선을 넘을 가능성(계산): 약 ${pctOf(p.valid_p)}<br>· 1순위가 될 가능성(계산): 약 ${(p.win_p * 100).toFixed(2)}%`
          + (p.crowd_bidders ? `: 아무 금액이나 썼을 때의 평균(1 ÷ ${Math.round(p.crowd_bidders)}곳)은 ${(100 / p.crowd_bidders).toFixed(2)}%` : "")
        : p.mode === "trend"
          ? `과거 예정가격 가운데 값 ${pct(p.base)}에, 1~5위 업체들이 실제보다 위에 쓴 정도(가운데 값) ${p.gap >= 0 ? "+" : ""}${Number(p.gap).toFixed(3)}%p를 더했어요.<br><br>방식별 성적에 뚜렷한 차이가 없을 때 쓰는 기본 추천이에요.`
          : p.mode === "fixed"
            ? `비슷한 과거 공고가 적어 기준값(${esc(p.name)})으로 두었어요.`
            : p.mode === "valid"
              ? `${about(p.name)}<br><br>하한선 통과 ${pctOf(p.min_valid)} 이상인 방식이 없어, 통과 비율이 가장 높은 방식으로 골랐어요.`
              : p.mode === "rank"
                ? `${about(p.name)}<br><br>과거 비슷한 공고에서 어느 방식도 1순위가 ${pctOf(p.min_win)}를 넘지 못해(1순위는 운의 비중이 큼),
                   <b>평균 순위가 가장 앞섰던</b> 방식으로 골랐어요(상위 ${rankOf(p.track)}, 하한선 미달은 꼴찌로 셈).`
                : `${about(p.name)}<br><br>비슷한 과거 공고에 적용해 봤을 때 1순위가 가장 많았던 방식이에요.`;
      // 하한선 통과는 조건(10/29 사용자 결정) — 조건을 만족하는 방식 중에서 고름
      const rule = p.min_valid != null && p.mode !== "valid" && p.mode !== "fixed"
        ? `<br><br>조건: 과거 비슷한 공고에서 하한선 통과 ${pctOf(p.min_valid)} 이상인 방식 중에서 골랐어요.` : "";
      const stat = (name, value, sub, help) => `<div class="rec-stat"><div class="rec-stat-k">${name} ${tip(help)}</div>
        <div class="rec-stat-v">${value}</div><div class="rec-stat-s">${sub}</div></div>`;
      const stats = t && t.tried ? `<div class="rec-stats">
          ${stat(`하한선 통과`, pctOf(rate(t, "valid")), cnt(t, "valid"), "과거 비슷한 공고에 이 방법을 그대로 썼다면 하한선을 넘었을(탈락하지 않았을) 비율이에요. 그 공고 개찰 전 자료만으로 계산했어요.")}
          ${stat("5위 안", pctOf(rate(t, "top")), cnt(t, "top"), "같은 방법으로 금액 기준 5위 안에 들었을 비율이에요.")}
          ${stat("1순위", pctOf(rate(t, "win")), cnt(t, "win"), "같은 방법으로 금액 기준 1순위였을 비율이에요(적격심사 서류 심사 전 순위).")}
          ${stat("평균 순위", rankOf(t), t.ranked ? `상위 · ${t.ranked}건` : "-", "과거 비슷한 공고에서 참가 업체 중 평균 몇 % 안에 들었는지예요(작을수록 앞). 하한선 미달은 꼴찌(100%)로 쳐요. 1순위가 거의 안 나오는 공고에서 방식을 고르는 기준이에요.")}
        </div>` : "";
      const luck = large ? `<div class="rec-flag">참가 업체 많음(약 ${Math.round(b.median)}곳) ${tip(
        "업체가 수백 곳이면 1순위는 하한선 바로 위(금액으로 몇천~몇만 원 차이)에서 갈려서, 어떤 방법도 1순위 비율이 1~2% 안팎이에요. 하한선 통과와 5위 안을 함께 보세요.")}</div>` : "";
      // 순공사원가 조건(공고문에서 읽음) — 적용 여부를 카드에 바로 보임
      const netOn = NET_RULE && numIn("#cNet") > 0;
      const netFlag = netOn
        ? `<div class="rec-flag">순공사원가 조건 반영: 공고문: ${NET_RULE.limit ? `예정가격 ${NET_RULE.limit / 1e8}억 원 미만이면 ` : ""}순공사원가의 ${NET_RULE.rate}% 미만 투찰은 제외.
            금액 = 이 사정률의 하한선과 순공사원가 선 중 높은 쪽 ${tip(esc(NET_RULE.quote || ""))}</div>`
        : numIn("#cNet") > 0 ? `<div class="rec-flag">순공사원가 조건 문장 못 찾음: 금액에 반영 안 함</div>` : "";
      card = `<div class="rec-pick${p.mode === "fixed" ? " weak" : ""}">
        <div class="rec-pick-top">
          <div><div class="rec-pick-label">추천 투찰금액</div>
            <div class="rec-pick-amt">${bid != null ? `${won(bid)}<span class="rec-unit">원</span>` : "기초금액·하한율을 넣어 주세요"}</div>
            <div class="rec-pick-sub">기준 사정률 ${pct(p.rate)}${REC_SHIFT ? ` (소규모 −${REC_SHIFT.toFixed(2)}%p)` : ""} ${tip(RATE_HELP)}</div></div>
          <div class="rec-method">${esc(label(p.name))} ${tip(`<h4>어떻게 골랐나</h4>${how}${rule}`, true)}</div>
        </div>
        ${stats}${luck}${netFlag}
      </div>`;
    }
    // ② 비슷한 과거 공고 한 줄 + ? 팝업(범위·조건)
    const cond = (d.conditions || []).map((c) => `<span class="rec-chip">${esc(c)}</span>`).join("");
    const basis = `<div class="rec-basis">비슷한 과거 공고 <b>${d.samples}건</b> 기준 ${cond} ${tip(`<h4>비슷한 과거 공고</h4>
      과거 개찰 자료 ${d.total}건 중 분야·업무·변동폭·경쟁 규모가 같은 공고예요. 모자라면 조건을 하나씩 풀어요.
      <ul><li>실제 사정률(예정가격 ÷ 기초금액): 10% ${pct(a.p10)} · 가운데 ${pct(a.p50)} · 90% ${pct(a.p90)}</li>
      <li>1순위 업체 투찰률 − 하한율: 가운데 ${d.winner_gap >= 0 ? "+" : ""}${Number(d.winner_gap).toFixed(3)}%p</li>
      <li>참가 업체: 가운데 ${b.median}곳 · 최대 ${b.max}곳</li></ul>${d.auto_scale ? `<p>${esc(d.auto_scale)}</p>` : ""}`, true)}</div>`;
    // ③ 방식별 비교 — 퍼센트를 크게, 건수는 작게. 추천으로 고른 줄 표시
    const opts = d.options || [];
    const cell = (t, key) => (t && t.tried ? `<b>${pctOf(rate(t, key))}</b><small>${t[key]}건</small>` : "-");
    const row = (o, own = false) => {
      const bid = own ? null : recBid(o.rate);
      const chosen = p && !own && o.name === p.name;
      // 하한선 통과 조건에 못 미치는 방식은 흐리게 — 추천 후보에서 빠짐
      const below = !own && p && p.min_valid != null && o.track && o.track.tried && o.track.valid / o.track.tried < p.min_valid;
      return `<tr class="${chosen ? "chosen" : ""}${own ? " own" : ""}${below ? " below" : ""}">
        <td>${esc(label(o.name))}${chosen ? '<span class="rec-tag">추천</span>' : ""}${below ? `<span class="rec-tag off">통과 ${pctOf(p.min_valid)} 미만</span>` : ""} ${tip(about(o.name))}</td>
        <td>${own ? "-" : bid != null ? won(bid) : "-"}</td><td>${pct(o.rate)}${own ? "<small>과거 가운데값</small>" : ""}</td>
        <td>${cell(o.track, "valid")}</td><td>${cell(o.track, "top")}</td><td>${cell(o.track, "win")}</td>
        <td>${o.track && o.track.ranked ? `<b>${rankOf(o.track)}</b><small>${o.track.ranked}건</small>` : "-"}</td></tr>`;
    };
    const tried = opts.map((o) => o.track && o.track.tried).find(Boolean);
    const table = `<details class="rec-more"><summary>방식별 비교${tried ? `: 과거 비슷한 공고 ${tried}건에 적용해 봤다면` : ""}
        ${tip(`<h4>방식별 비교 읽는 법</h4>과거 비슷한 공고마다 <b>그 공고 개찰 전 자료만으로</b> 이 방법대로 금액을 정했다면 어땠을지 센 결과예요.
        <ul><li>하한선 통과: 탈락하지 않았을 비율</li><li>5위 안·1순위: 금액 기준 개찰 순위(적격심사 서류 심사 전)</li>
        <li>평균 순위: 참가 업체 중 평균 상위 몇 %(하한선 미달은 꼴찌 100%로 셈)</li></ul>
        <p>건수가 수십 건 이하면 우연일 수 있어요. 투찰금액 끝자리는 위 기타설정대로 잘라요.</p>`, true)}</summary>
      <div class="rec-scroll"><table class="rec-table"><thead><tr><th>방식</th><th>투찰금액</th><th>기준 사정률 ${tip(RATE_HELP)}</th><th>하한선 통과</th><th>5위 안</th><th>1순위</th><th>평균 순위</th></tr></thead>
      <tbody>${opts.map((o) => row(o)).join("")}${d.outsourced ? row(d.outsourced, true) : ""}</tbody></table></div></details>`;
    const warn = notes.filter((n) => !/대규모 경쟁이 많습니다/.test(n)).map((n) => `<div class="rec-warn">${esc(n)}</div>`).join("");
    $("#cRec").innerHTML = `${card}${basis}${table}${trendHtml(d)}${warn}`;
  }
  // 투찰 경향(같은 분야 과거 1~5위 업체·지일) — 접어 두고 한 줄 요약만
  function trendHtml(d) {
    const t = d.trend;
    if (!t || !t.n) return "";
    const g = (s, k = "p50") => (s && s.n ? `${s[k] >= 0 ? "+" : ""}${Number(s[k]).toFixed(3)}%p` : "-");
    const range = (s) => (s && s.n ? `${g(s, "p25")} ~ ${g(s, "p75")}` : "-");
    const ranked = t.ranks.filter((r) => r.gap && r.gap.n);
    const sum = ranked.length ? `1~${ranked[ranked.length - 1].rank}위 업체는 실제 사정률보다 ${g(ranked[0].gap)} ~ ${g(ranked[ranked.length - 1].gap)} 위에 썼어요` : "";
    const rows = t.ranks.map((r) => `<tr><td>${r.rank}위 업체</td><td>${g(r.gap)}</td><td>${range(r.gap)}</td><td>${r.gap.n || 0}건</td></tr>`).join("");
    const o = t.own;
    const ownRow = o ? `<tr class="own"><td>${OWN}(참고)</td><td>${g(o.gap)}</td><td>${range(o.gap)}</td><td>${o.tried}건</td></tr>` : "";
    return `<details class="rec-more"><summary>투찰 경향: ${esc(d.field || "비슷한 공고")} ${t.n}건${sum ? ` · ${sum}` : ""}
        ${tip(`<h4>투찰 경향 읽는 법</h4>각 순위 업체가 쓴 금액을 사정률로 바꿨을 때, 실제 사정률보다 얼마나 위였는지예요.
        <ul><li>0에 가까울수록 하한선에 바짝 붙은 금액</li><li>음수면 하한선 아래(탈락)</li></ul>
        <p>새 공고에선 "예상 사정률 + 이 값"이 그 순위대 금액이에요. 분야는 공고명 키워드로 나눠요.</p>`, true)}</summary>
      <div class="rec-scroll"><table class="rec-table"><thead><tr><th>구분</th><th>실제보다 위(가운데)</th><th>가운데 절반 범위</th><th>건수</th></tr></thead>
      <tbody>${rows}${ownRow}</tbody></table></div></details>`;
  }
  $("#cRecBtn").addEventListener("click", recommend);
  $("#cRecScale").addEventListener("change", recommend);
  $("#cSmallOff").addEventListener("input", () => {
    try { localStorage.setItem(SMALL_KEY, String(smallOff())); } catch (e) { /* 저장소 못 씀 */ }
    if (REC_LAST && !REC_LOADING) renderRecommend(REC_LAST);
  });

  $("#cLookup").addEventListener("click", lookup);
  $("#cNo").addEventListener("keydown", (e) => { if (e.key === "Enter") lookup(); });

  // ── 투찰 기록 · 투찰내역(2026-11-06 사용자 요청) ─────────────────────────
  // 투찰 계산 화면에서 '투찰 내역에 기록' → 서버 data/bid_log.json. '투찰내역' 쪽이 그 목록을 보여 줌
  const post = async (path, body) => {
    const res = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({ error: `서버 응답을 읽지 못했습니다 (HTTP ${res.status})` }));
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  };
  const recordMsg = (msg, cls = "") => { const el = $("#cRecordMsg"); el.textContent = msg; el.className = `job ${cls}`; };
  function fillRecordBid() {
    if (REC_BID_EDITED) return;  // 사람이 고친 금액은 덮지 않음
    $("#cRecBid").value = CURRENT ? Number(CURRENT.bid).toLocaleString("ko-KR") : "";
  }
  $("#cRecBid").addEventListener("input", (e) => { REC_BID_EDITED = true; commaInput(e.target); });
  // 실제 투찰 고르기(11/16 사용자 요청 — 개찰 전에도 어느 금액으로 냈는지 투찰내역에 보이게): 외주 금액이 있어야 '외주 금액'을 고를 수 있음
  const recActual = () => (document.querySelector('input[name="cRecActual"]:checked') || {}).value || "web";
  function syncRecActual() {
    const has = numIn("#cRecOut") > 0;
    $("#cRecActualOut").disabled = !has;
    if (!has) document.querySelector('input[name="cRecActual"][value="web"]').checked = true;
  }
  $("#cRecOut").addEventListener("input", (e) => { commaInput(e.target); syncRecActual(); });
  $("#cRecord").addEventListener("click", async () => {
    if (!LAST_NOTICE) { recordMsg("먼저 공고번호로 공고를 불러오세요", "err"); return; }
    const bid = numIn("#cRecBid");
    if (!(bid > 0)) { recordMsg("투찰금액을 넣으세요", "err"); return; }
    const same = CURRENT && Math.round(CURRENT.bid) === Math.round(bid);
    $("#cRecord").disabled = true;
    try {
      const d = await post("/api/bidlog", {
        ...LAST_NOTICE, basis: numIn("#cBasis"), lowerRate: numIn("#cRate"), rangeLo: numIn("#cLo"), rangeHi: numIn("#cHi"),
        aValue: aValue() || null, netCost: numIn("#cNet"), bid, outsource: numIn("#cRecOut") || null, actual: recActual(),
        // 금액을 손으로 바꿨으면 추천 방식·기준 사정률은 그 금액의 근거가 아니라서 '직접 입력'으로
        rate: same ? CURRENT.rate : null, method: same ? CURRENT.method : "직접 입력", planned: same ? CURRENT.planned : null,
      });
      LOG = d.entries || [];
      renderLog();
      recordMsg(`기록했습니다. ${LAST_NOTICE.noticeNo} · ${won(bid)}원${numIn("#cRecOut") > 0 ? ` · 외주 ${won(numIn("#cRecOut"))}원` : ""} ('투찰내역'에서 확인)`, "ok");
      $("#cRecOut").value = ""; syncRecActual();
    } catch (err) {
      recordMsg(`기록 실패: ${err.message}`, "err");
    } finally {
      $("#cRecord").disabled = false;
    }
  });

  let LOG = [], EDITING = null;
  const day = (iso) => (iso ? iso.slice(0, 16).replace("T", " ") : "-");
  // 표의 기록일은 날짜만 '11/24'(11/26 사용자 — 펼친 칸 '기록 시각'은 12/04 사용자 요청으로 뺌)
  const shortDay = (iso) => (iso ? `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))}` : "-");
  const logMatch = (r, q) => !q || [r.noticeNo, r.title, r.institution].join(" ").toLowerCase().includes(q);
  // 개찰 결과 칸(11/06) — 순위/참가 · 실제 사정률, 줄을 펼치면 1순위 업체·금액·차이
  const pct3 = (v) => (v == null ? "-" : `${Number(v).toFixed(3)}%`);
  const signed = (v, unit, d = 3) => (v == null ? "" : `${v > 0 ? "+" : v < 0 ? "−" : "±"}${unit === "원" ? won(Math.abs(v)) : Math.abs(v).toFixed(d)}${unit}`);
  // 선 아래 이유 — 순공사원가 선 아래(비고 '순공사원가98%미만')도 하한선 미달처럼 -N등(12/28)
  const underName = (x) => (x && (x.net || /순공사원가/.test(x.remark || "")) ? "순공사원가 미달" : "하한선 미달");
  const webRank = (res) => { const o = webOwn(res); return o ? (o.rank != null ? o.rank : o.underRank) : null; };
  const shortPlace = (rank, over, x) => (over ? "예가초과" : rank == null ? "순위 모름" : rank > 0 ? `${rank}등` : `${underName(x)} (${rank}등)`);
  // 외주 금액이 하한선이 되는 사정률(투찰 업체 표 '사정률'과 같은 식) — 개찰 전엔 어림으로 보여 줌
  function outRate(r) {
    const a = r.aValue || 0, lower = r.lowerRate, basis = r.basis, amt = r.outsource;
    return amt && lower && basis ? (a + (amt - a) / (lower / 100)) / basis * 100 : null;
  }
  // 실제로 어느 금액으로 투찰했나(11/16 사용자 요청) — 개찰 뒤 나라장터 결과의 지일 실제 금액을 웹앱·외주 금액과 맞춰 봄, 개찰 전엔 모름(null)
  // 개찰 전엔 기록할 때 고른 쪽(점선 칩 — 예정), 개찰 뒤엔 나라장터 실제 금액으로 확인 — 고른 쪽과 다르면 '기록과 다름'
  function actualSide(r) {
    const res = r.result, chosen = r.actual || "web";
    // 개찰 전 — 외주 금액이 있는 기록만(금액이 하나뿐이면 고를 것이 없음)
    if (!res || res.status !== "완료") return r.outsource ? { kind: chosen, plan: true } : null;
    const own = res.own;
    let a;
    if (!own || own.amount == null) a = { kind: "none" };
    else {
      const same = (v) => v != null && Math.abs(Number(v) - Number(own.amount)) < 1;
      a = same(r.bid) ? { kind: "web" } : same(r.outsource) ? { kind: "out" } : { kind: "other", amount: own.amount };
    }
    a.differs = !!r.actual && a.kind !== r.actual;
    return a;
  }
  function actualChip(r) {
    const a = actualSide(r);
    if (!a) return "";
    // '투찰금액·외주 금액으로 투찰' 칩은 뺌(11/16 사용자 요청) — 어느 쪽인지는 안 낸 쪽 금액을 흐리게 해서 보임.
    // '다른 금액으로 투찰' 칩도 뺌(11/17 사용자 요청) — 투찰 안 함·기록과 다름만
    if (a.kind === "web" || a.kind === "out" || a.kind === "other") return a.differs ? ` <span class="actual-warn">기록과 다름</span>` : "";
    const lab = a.plan ? { web: "투찰금액으로 투찰", out: "외주 금액으로 투찰" }[a.kind]
      : { web: "투찰금액으로 투찰", out: "외주 금액으로 투찰", none: "투찰 안 함", other: `다른 금액으로 투찰 (${won(a.amount || 0)}원)` }[a.kind];
    const tip = a.plan ? "기록할 때 고른 금액: 개찰 뒤 나라장터 실제 금액으로 확인" : `나라장터 개찰 결과의 ${OWN} 실제 금액으로 확인`;
    return ` <span class="cm actual actual-${a.kind}${a.plan ? " plan" : ""}">${esc(lab)}</span>${a.differs ? `<span class="actual-warn">기록과 다름</span>` : ""}`;
  }
  // 실제로 낸 쪽 금액은 그대로, 다른 쪽은 흐리게
  const dimClass = (r, side) => { const a = actualSide(r); return a && a.kind !== side && (a.kind === "web" || a.kind === "out") ? " dim" : ""; };
  function outsourceCell(r, edit) {
    if (edit) return `<input class="edit" data-f="outsource" value="${r.outsource ? esc(Number(r.outsource).toLocaleString("ko-KR")) : ""}" placeholder="외주 금액">`
      + `<select class="edit" data-f="actual" aria-label="실제 투찰"><option value="web"${(r.actual || "web") === "web" ? " selected" : ""}>실제: 투찰금액</option><option value="out"${r.actual === "out" ? " selected" : ""}>실제: 외주 금액</option></select>`;
    if (!r.outsource) return `<span class="res-wait">-</span>`;
    return won(r.outsource);  // '사정률 약 N%'는 펼친 칸으로(11/26 사용자)
  }
  function versusLines(r) {
    const res = r.result || {};
    if (!res || res.status !== "완료") return "";
    const s = res.outsource;
    // 웹앱 줄은 지일 결과(실제 또는 비교 기록)가 있는 모든 기록에, 외주 줄은 외주 금액이 있을 때만(11/20 사용자 요청 — '탈락 / 웹앱 N등 / 외주 M등'으로 통일,
    // 외주 금액이 없는 기록도 '탈락'만 남지 않게 — 실제 투찰 = 웹앱 금액이면 웹앱 등수 = 지일 등수)
    if (!mine(res)) return "";
    const w = webRank(res);
    const cls = (k) => (k == null ? "" : k > 0 ? "rank" : "res-bad");
    // 실제로 낸 쪽(투찰금액·외주 금액) 등수는 오른쪽 '지일 등수' 칸에만 — 왼쪽엔 안 낸 쪽 줄만(11/20 사용자 요청 — 같은 등수가 두 번 보였음)
    const a = actualSide(r), sent = a && !a.plan ? a.kind : null;
    const lines = (sent !== "web" ? `<span class="sub nowrap">웹앱 <b class="${cls(w)}">${shortPlace(w, false, webOwn(res))}</b></span>` : "")
      + (s && sent !== "out" ? `<span class="sub nowrap">외주 <b class="${cls(s.rank)}">${shortPlace(s.rank, s.over, s)}</b></span>` : "");
    // '▶ 웹앱이 나음·외주가 나음·같음' 줄은 뺌(11/18 사용자 요청)
    return lines ? `<span class="vs-lines">${lines}</span>` : "";
  }
  // 펼친 결과 — 외주 금액으로 투찰했다면(11/16)
  // 비교 상자는 접어 두고(11/26 사용자 요청 — 상자가 너무 큼), 연 상자는 표를 다시 그려도 열린 채
  const CMP_OPEN = new Set();
  const cmpTag = (key) => `data-cmp="${key}"${CMP_OPEN.has(key) ? " open" : ""}`;
  document.addEventListener("toggle", (e) => {
    const k = e.target && e.target.dataset && e.target.dataset.cmp;
    if (k) (e.target.open ? CMP_OPEN.add(k) : CMP_OPEN.delete(k));
  }, true);
  function outsourceBlock(r) {
    const res = r.result || {}, s = res.status === "완료" ? res.outsource : null;
    if (!s) return "";
    const money = (v) => (v == null ? "-" : `${v >= 0 ? "+" : "−"}${won(Math.abs(v))}원`);
    return `<details class="res-compare" ${cmpTag(r.id + ":out")}><summary class="res-compare-head">외주 금액(${won(s.amount)}원)으로 투찰 시</summary>
      <div class="res-grid">
        <div><span>외주 금액 순위</span><b>${s.over ? "예가초과" : s.rank == null ? "순위 모름" : s.rank > 0 ? `${s.rank}위 / ${s.total}곳` : `${underName(s)} (${s.rank}등)`}</b></div>
        <div><span>외주 금액 − 낙찰하한가</span><b>${money(s.gapToFloor)}</b></div>
        <div><span>외주 금액 − 실제 1순위</span><b>${money(s.gapToWinner)}</b></div>
        <div><span>외주 금액 사정률</span><b>${s.rate != null ? pct3(s.rate) : "-"}</b></div>
        <div><span>외주 금액 투찰률</span><b>${s.bidRate != null ? pct3(s.bidRate) : "-"}</b></div>
      </div></details>`;
  }
  function resultCell(r) {
    const res = r.result;
    if (FETCHING.has(r.id)) return `<span class="res-wait">결과 받는 중…</span>`;
    if (!res) return `<span class="res-wait">아직 안 받음</span>`;
    // 개찰 전이면 개찰 시각만 붉게(11/10 사용자 요청) — 모르면 예전처럼 '개찰 전' + 확인 시각
    if (res.status === "개찰 전") return r.openingAt
      ? `<span class="res-open nowrap">개찰 ${esc(day(r.openingAt))}</span>`
      : `<span class="res-wait">개찰 전</span><span class="sub">${esc(day(res.fetchedAt))} 확인</span>`;
    if (res.status === "오류") return `<span class="res-bad">받지 못함</span><span class="sub">${esc((res.error || "").slice(0, 40))}</span>`;
    // 개찰 결과 칸은 늘 '낙찰'(지일 실제 1순위) / '탈락'만, 등수는 옆 '지일 등수' 칸, 그 아래 웹앱·외주 등수 줄(11/20 사용자 요청 — 비교 기록도 같은 모양으로 통일,
    // 11/13 '비교 기록은 웹앱 금액 기준 N등 + 실제 투찰 N등 / M곳'과 '탈락 아래 하한선 미달' 줄을 대체)
    const real = res.own;
    if (!real) return `<span class="res-none">참가 기록 없음</span><span class="sub">참가 ${res.bidderCount}곳</span>`;
    // 개찰 결과와 지일 등수는 한 칸 '11등 · 탈락'(11/26 사용자 — 예전 오른쪽 '지일 등수' 칸을 합침), 하한선 아래는 '하한선 미달 (-N등)'(12/29 사용자 — 접힌 줄에도 등수)
    const why = (real.remark || "").replace("낙찰하한선미달", "하한선 미달").trim();
    const place = real.rank != null ? `${real.rank}등` : real.underRank != null ? `${underName(real)} (${real.underRank}등)` : (why && why.length <= 10 ? why : "순위 없음");
    return `<span class="res-line nowrap"><b class="res-place">${esc(place)}</b> · ${real.rank === 1 ? `<b class="res-win">낙찰</b>` : `<b class="res-bad">탈락</b>`}</span>`;
  }
  // 웹앱 기록 금액 기준 '지일' 줄 — 비교 기록이면 웹앱 금액으로 셈한 등수·투찰률, 아니면 실제 투찰(= 웹앱 금액)
  function webOwn(res) {
    const s = res && res.recorded;
    if (!s) return res && res.own;
    return { rank: s.rank > 0 ? s.rank : null, underRank: s.rank < 0 ? s.rank : null, amount: s.amount, rate: s.bidRate,
      remark: s.over ? "예가초과" : s.net ? "순공사원가미만" : s.rank < 0 ? "낙찰하한선미달" : "", recorded: true };
  }
  // 표·펼침 칸의 '지일' 숫자(등수·투찰금액·투찰률) = 지일이 실제로 투찰한 금액 기준(11/20 사용자 요청 — 11/13 '비교 기록은 웹앱 금액 기준'을 대체),
  // 지일이 참가하지 않은 공고만 웹앱 기록 금액 기준(웹앱 금액은 비교 상자·'웹앱 N등' 줄에)
  const mine = (res) => (res && res.own) || webOwn(res);
  const simPlace = (s) => (s.over ? "예가초과" : s.rank == null ? "순위 모름" : s.rank > 0 ? `${s.rank}등` : `${underName(s)}(${s.rank}등)`);
  // 비교 기록 펼침 칸 — 기록 금액으로 투찰했다면 순위·낙찰하한가와 차이·1순위와 차이(11/13)
  function compareBlock(r) {
    const res = r.result || {}, s = res.recorded;
    if (!s) return "";
    const gap = (v, lab) => (v == null ? "" : `<div><span>${lab}</span><b>${v >= 0 ? "+" : "−"}${won(Math.abs(v))}원</b></div>`);
    const real = res.own, fl = s.floor;
    if (real) return `<details class="res-compare" ${cmpTag(r.id + ":web")}><summary class="res-compare-head">웹앱 금액(${won(s.amount)}원)으로 투찰 시</summary>
      <div class="res-grid">
        <div><span>웹앱 금액 순위</span><b>${s.over ? "예가초과" : s.rank == null ? "순위 모름" : s.rank > 0 ? `${s.rank}위 / ${res.bidderCount}곳` : `${underName(s)} (${s.rank}등)`}</b></div>
        <div><span>웹앱 금액 − 낙찰하한가</span><b>${s.gapToFloor != null ? `${s.gapToFloor >= 0 ? "+" : "−"}${won(Math.abs(s.gapToFloor))}원` : "-"}</b></div>
        ${gap(s.gapToWinner, "웹앱 금액 − 실제 1순위")}
        <div><span>웹앱 금액 투찰률</span><b>${s.bidRate != null ? pct3(s.bidRate) : "-"}</b></div>
      </div></details>`;
    return `<details class="res-compare" ${cmpTag(r.id + ":web")}><summary class="res-compare-head">웹앱 금액(${won(s.amount)}원)으로 투찰 시</summary>
      <div class="res-grid">
        <div><span>웹앱 금액 − 낙찰하한가</span><b>${s.gapToFloor != null ? `${s.gapToFloor >= 0 ? "+" : "−"}${won(Math.abs(s.gapToFloor))}원` : "-"}</b></div>
        ${gap(s.gapToWinner, "웹앱 금액 − 실제 1순위")}
      </div></details>`;
  }
  function rateCell(r) {
    const res = r.result;
    if (!res || res.status !== "완료" || res.assessmentRate == null) return "-";
    // 지일 등수·하한선 통과/미달을 먼저, 실제 사정률은 부가 정보로(11/10 사용자 요청) — 등수는 하한선 위면 N등, 미달이면 -N등
    // 오른쪽 칸 = 지일 실제 투찰 등수(11/20 — 비교 기록도 '웹앱' 대신 실제 등수, 웹앱 등수는 개찰 결과 칸 '웹앱 N등' 줄)
    const o = res.own, place = o ? (o.rank != null ? `${o.rank}등` : o.underRank != null ? `${o.underRank}등` : "") : "";
    // 하한선 통과/미달은 옆 개찰 결과 칸(낙찰·탈락 아래)과 겹쳐 등수만(11/10) — 지일이 참가 안 한 공고만 기준 대비 통과/미달
    // 오른쪽 칸은 등수만(11/13 사용자 요청 — 참가 수는 개찰 결과 칸 '실제 투찰 N등 / M곳'에만)
    // 오른쪽 칸은 늘 등수만(11/20 사용자 요청 — '하한선 통과·미달' 글은 안 씀), 나라장터 결과에 지일 순위가 없으면 '순위 없음'(이유는 커서를 대면)
    const main = place ? `<span class="rank-who">${OWN}</span><span class="nowrap">${place}</span>` :  // 웹앱·지일은 등수 바로 위 작은 글씨(11/13 사용자 요청)
      o ? (() => {  // 등수가 없으면 그 이유(나라장터 비고 — 오기입으로 '예가초과' 등, 11/20 사용자 확인)를 짧게, 비고도 없으면 '순위 없음'
        const why = (o.remark || "").replace("낙찰하한선미달", "하한선 미달").trim();
        return `<span class="rank-who">${OWN}</span><span class="nowrap res-none">${esc(why && why.length <= 10 ? why : "순위 없음")}</span>`;
      })() : "";
    // 아래 줄의 실제·웹앱 사정률·기준 차이는 뺌(11/13 사용자 요청 — 펼친 결과 칸에 있음, 표가 좌우로 넘침)
    // 지일 등수는 진한 검은 글씨 하나로(11/11 사용자 요청 — 옆 칸에 '탈락'·'낙찰'이 이미 있음), 지일이 참가 안 한 공고의 통과/미달만 색
    return main ? `<span class="rate-main rank">${main}</span>` : "-";
  }
  // 낙찰하한가 = A값 + (실제 예정가격 − A값) × 하한율, 원 미만 올림(11/11 사용자 요청 — 투찰 계산기 하한선 금액과 같은 식)
  function floorPrice(r) {
    const res = r.result || {};
    return C.bidAmount({ planned: res.plannedPrice, lowerRate: r.lowerRate, a: res.aValue ?? r.aValue ?? 0, how: "ceil", unit: 1 });
  }
  function detailRow(r) {
    const res = r.result || {}, o = mine(res), w = res.winner, lab = o && o.recorded ? "웹앱" : OWN;
    const item = (k, v) => `<div><span>${k}</span><b>${v}</b></div>`;
    return `<tr class="bidlog-detail" data-id="${esc(r.id)}"><td colspan="7"><div class="res-grid">
      ${item("1순위 업체", w ? esc(w.name) : "-")}
      ${item("1순위 투찰금액", w && w.amount != null ? `${won(w.amount)}원` : "-")}
      ${item("1순위 투찰률", w && w.rate != null ? pct3(w.rate) : "-")}
      ${(() => {  // 지일 투찰금액 칸 아래에 낙찰하한가와 하한가 대비 차이(11/11 사용자 요청), 외주 금액으로 냈어도 지일 금액·투찰률·순위는 늘 보임(12/04 사용자 요청)
        const amt = o && o.amount != null ? o.amount : r.bid, fl = floorPrice(r);
        const sub = fl != null ? `<em class="res-floor">낙찰하한가 ${won(fl)}원 (${amt - fl >= 0 ? "+" : "−"}${won(Math.abs(amt - fl))})</em>` : "";
        return `<div><span>${lab} 투찰금액</span><b>${won(amt)}원${o && o.amount != null ? "" : " (기록)"}</b>${sub}</div>`;
      })()}
      ${item(`${lab} 투찰률`, o && o.rate != null ? pct3(o.rate) : "-")}
      ${item(`${lab} 순위`, o ? (o.rank != null ? `${o.rank}위 / ${res.bidderCount}곳` : o.underRank != null ? `${underName(o)} (${o.underRank}등)` : esc(o.remark || "순위 없음")) : "참가 기록 없음")}
      ${item("예정가격 (실제)", res.plannedPrice != null ? `${won(res.plannedPrice)}원` : "-")}
      ${item("실제 사정률", pct3(res.assessmentRate))}
      ${item("기초금액", r.basis != null ? `${won(r.basis)}원` : "-")}
      ${item("하한율", r.lowerRate != null ? `${r.lowerRate}%` : "-")}
      ${!(res.status === "완료" && res.outsource) && r.outsource && outRate(r) != null ? item("외주 금액 사정률 (어림)", `약 ${outRate(r).toFixed(2)}%`) : ""}
      ${item("기준 사정률 (기록)", r.rate != null ? `${pct3(r.rate)}${res.rateDiff != null ? ` (${signed(res.rateDiff, "%p")})` : ""}` : "-")}
      </div>${compareBlock(r)}${outsourceBlock(r)}${res.status === "완료" ? biddersBlock(r) : ""}<div class="res-foot"><button type="button" data-act="refetch">결과 다시 받기</button> <button type="button" data-act="edit">고치기</button> <button type="button" data-act="del" class="del">삭제</button></div></td></tr>`;
  }
  // 투찰 업체 전부(11/10 사용자 요청) — 개찰 완료 줄의 '결과 ▼'를 펼치면 결과 아래에 보임, 펼칠 때만 서버에서 받음
  const BIDDERS = new Map();   // id → 목록 | "loading" | {error}
  function biddersBlock(r) {
    const got = BIDDERS.get(r.id);
    let body;
    if (!got || got === "loading") body = `<p class="why">투찰 업체를 불러오는 중…</p>`;
    else if (got.error) body = `<p class="why">투찰 업체를 불러오지 못했습니다: ${esc(got.error)}</p>`;
    else if (!got.length) body = `<p class="why">투찰 업체 정보가 없습니다.</p>`;
    else {
      // 낙찰하한선 미달 업체는 하한선에 가까운(금액이 큰) 업체부터 -1, -2, …(11/10 사용자 요청)
      // 비교 기록이면 웹앱 기록 금액을 가상의 줄로 끼워 넣음(11/13 — 등수를 웹앱 금액 기준으로 봄)
      const sim = (r.result || {}).recorded;
      const ghost = sim ? { name: "▶ 웹앱 기록 금액", amount: sim.amount, rank: sim.rank > 0 ? sim.rank : null,
        remark: sim.net ? "순공사원가미만 (가정)" : sim.rank < 0 ? "낙찰하한선미달 (가정)" : "가정", ghost: true } : null;
      const list = ghost ? [...got, ghost] : got;
      // 미달 줄(금액 큰 순) — 비교 기록이면 실제 지일 줄은 번호 없이 '실제'로, 번호는 웹앱 금액(가상 줄) 기준
      const under = list.filter((b) => b.rank == null && /미달|순공사원가/.test(b.remark || "") && b.amount != null)
        .sort((a, b) => b.amount - a.amount);
      const neg = new Map();
      let k = 0;
      const realOwn = got.some((b) => b.own);   // 지일이 실제로 냈으면 번호는 실제 금액 기준, 웹앱 줄은 '웹앱'(11/20)
      under.forEach((b) => neg.set(b, sim && (realOwn ? b.ghost : b.own) ? (realOwn ? "웹앱" : "실제") : -(++k)));
      const top3 = list.filter((b) => !neg.has(b)).sort((a, b) =>   // 순위 있는 줄(가상 줄 포함)은 금액 순, 그 밖(순위·미달 아님)은 뒤
        (a.rank == null) - (b.rank == null) || (a.rank == null ? 0 : a.amount - b.amount));
      const shown = [...top3, ...under];   // 순위 있는 업체 → 그 밖 → 미달(-1부터)
      // 칸은 21라인 경쟁업체 표와 같게(11/10 사용자 요청): 금액 아래 1순위와 차이, 사정률 = 이 금액이 하한선이 되는 사정률(아래 −100),
      // 기초금액 대비 투찰률(붉게), 사업자번호, 비고, A값을 뺀 투찰률((금액 − A) ÷ (예정가격 − A) — 하한율과 견주는 값)
      const res = r.result || {};
      const basis = res.basisAmount || r.basis, planned = res.plannedPrice, lower = r.lowerRate;
      const a = res.aValue ?? r.aValue ?? 0;
      const top = (got.find((b) => b.rank === 1) || {}).amount;
      const fx = (v, d) => (v == null || !Number.isFinite(v) ? "-" : v.toFixed(d));
      const comma = (v) => (v < 0 ? "-" : "") + Math.abs(Math.round(v)).toLocaleString("ko-KR");
      const rateAt = (amt) => (basis && lower ? (a + (amt - a) / (lower / 100)) / basis * 100 : null);
      const row = (b) => {
        const amt = b.amount, rt = amt != null ? rateAt(amt) : null;
        const rank = b.ghost && realOwn ? "웹앱" : b.rank ?? neg.get(b) ?? "-";   // 실제 투찰 기준이면 웹앱 가상 줄은 번호 대신 '웹앱'
        return `<tr class="${b.own ? "own" : ""}${b.ghost ? " ghost" : ""}${b.rank == null ? " unranked" : ""}">`
          + `<td class="${neg.has(b) ? "under" : ""}">${rank}</td>`
          + `<td class="name">${esc(b.name || "-")}</td>`
          + `<td class="num">${amt != null ? won(amt) : "-"}${amt != null && top != null ? `<span class="paren">(${comma(amt - top)})</span>` : ""}</td>`
          + `<td class="num">${fx(b.rate, 5)}</td>`
          // 21라인과 같게: 사정률은 소수 다섯째 자리까지(끝 0 뺌), 괄호는 −100을 셋째 자리로 반올림해 다섯 자리로 적음
          + `<td class="num">${rt != null ? String(Number(rt.toFixed(5))) : "-"}${rt != null ? `<span class="paren">(${(rt - 100).toFixed(3)}00)</span>` : ""}</td>`
          + `<td class="num basis-rate">${amt != null && basis ? fx(amt / basis * 100, 4) : "-"}</td>`
          + `<td>${esc(String(b.bizno || "").replace(/\D/g, "") || "-")}</td>`
          + `<td class="remark">${esc((b.remark || "").replace("낙찰하한선미달", "낙찰하한선 미달"))}</td>`
          + `<td class="num">${amt != null && planned && planned > a ? fx((amt - a) / (planned - a) * 100, 4) : "-"}</td></tr>`;
      };
      body = `<div class="bidders-wrap"><table class="bidders"><colgroup>${[5, 22, 13, 8, 10, 8, 12, 12, 10].map((w) => `<col style="width:${w}%">`).join("")}</colgroup><thead><tr><th>순위</th><th>업체명</th>`
        + `<th>투찰금액<br><small>(1순위와 차이)</small></th><th>투찰률</th>`
        + `<th>사정률<br><small>(−100)</small></th>`
        + `<th>기초금액<br>대비</th><th>사업자번호</th><th>비고</th>`
        + `<th>A값 제외<br>투찰률</th></tr></thead><tbody>${
          shown.map(row).join("")}</tbody></table></div>`;
    }
    return `<div class="bidders-box"><div class="bidders-head">투찰 업체 ${got && got.length ? `${got.length}곳` : ""}</div>${body}</div>`;
  }
  async function loadBidders(id) {
    BIDDERS.set(id, "loading"); renderLog();
    try {
      let d = await api(`/api/bidlog/bidders?id=${encodeURIComponent(id)}`);
      if (d.bidders == null) {   // 11/10 전에 받은 결과엔 업체 목록이 없음 — 결과를 다시 받아 채움
        await fetchResults([id], true);
        d = await api(`/api/bidlog/bidders?id=${encodeURIComponent(id)}`);
      }
      BIDDERS.set(id, d.bidders || []);
    } catch (err) {
      BIDDERS.set(id, { error: err.message });
    }
    renderLog();
  }
  // 실제 투찰 / 분석용 웹앱(비교 기록) 고르기(11/13 사용자 요청) — 비교 기록 = 개찰 결과에서 기록 금액이 실제 투찰 금액과 다른 기록,
  // 개찰 전이라 아직 모르는 기록은 실제 투찰 쪽
  let LOG_KIND = "all";
  const isWebRecord = (r) => !!(r.result && r.result.recorded);
  function renderKindChips(base) {
    const n = { all: base.length, real: base.filter((r) => !isWebRecord(r)).length, web: base.filter(isWebRecord).length };
    const lab = { all: "전체", real: "실제 투찰", web: "분석용 웹앱" };
    $("#bidlogKind").innerHTML = Object.keys(lab).map((k) =>
      `<button type="button" class="kind-chip${LOG_KIND === k ? " on" : ""}" data-kind="${k}">${lab[k]} <span>${n[k]}</span></button>`).join("");
  }
  function renderLog() {
    $("#bidlogCount").textContent = LOG.length ? String(LOG.length) : "";
    const q = ($("#bidlogQ").value || "").trim().toLowerCase();
    const found = LOG.filter((r) => logMatch(r, q));
    renderKindChips(found);
    // 순서는 개찰일 최신순(개찰일 모르면 기록일), 기록일 칸과 별개(12/18 사용자 요청)
    const openKey = (r) => String(r.openingAt || r.recordedAt || "");
    const rows = found.filter((r) => LOG_KIND === "all" || (LOG_KIND === "web") === isWebRecord(r))
      .map((r, i) => ({ r, i })).sort((a, b) => openKey(b.r).localeCompare(openKey(a.r)) || a.i - b.i).map((x) => x.r);
    const total = rows.reduce((s, r) => s + (r.bid || 0), 0);
    // 등수는 지일 실제 투찰 기준(11/20), 지일이 참가하지 않은 기록만 웹앱 기록 금액 기준
    const ranks = rows.filter((r) => r.result && r.result.status === "완료" && mine(r.result) && mine(r.result).rank != null).map((r) => mine(r.result).rank);
    $("#bidlogSummary").textContent = LOG.length
      ? `${rows.length}건${q || LOG_KIND !== "all" ? ` (전체 ${LOG.length}건 중)` : ""} · 투찰금액 합계 ${won(total)}원`
        + (ranks.length ? ` · 개찰 ${ranks.length}건 중 1순위 ${ranks.filter((k) => k === 1).length} · 5위 안 ${ranks.filter((k) => k <= 5).length}` : "")
      : "";
    // 위 '외주 vs 웹앱 — 웹앱이 더 좋은 등수 …' 요약 줄은 뺌(11/20 사용자 요청 — 줄마다 웹앱·외주 등수가 있음)
    if (!rows.length) {
      $("#bidlogRows").innerHTML = `<tr><td colspan="7" class="why">${LOG.length ? "찾는 기록이 없습니다." : "아직 기록이 없습니다."}</td></tr>`;
      return;
    }
    $("#bidlogRows").innerHTML = rows.map((r) => {
      const edit = EDITING === r.id;
      const link = `https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=${encodeURIComponent(r.noticeNo)}&bidPbancOrd=${encodeURIComponent(r.noticeOrd || "000")}`;
      const open = OPEN_ROWS.has(r.id);
      return `<tr data-id="${esc(r.id)}" class="${open ? "is-open" : ""}">
        <td class="when" data-l="기록일">${esc(shortDay(r.recordedAt))}</td>
        <td class="title" data-l="공고">${esc(r.title || "-")}<span class="sub nowrap"><a href="${esc(link)}" target="_blank" rel="noopener">${esc(r.noticeNo)}${r.noticeOrd ? `-${esc(r.noticeOrd)}` : ""}</a></span>${r.institution || r.workType || r.contractMethod ? `<span class="sub">${[r.institution, r.workType].filter(Boolean).map(esc).join(" · ")}${r.contractMethod ? ` <span class="cm${/지명/.test(r.contractMethod) ? " designated" : ""}"${/지명/.test(r.contractMethod) ? '' : ""}>${esc(r.contractMethod)}</span>` : ""}${actualChip(r)}</span>` : actualChip(r) ? `<span class="sub">${actualChip(r)}</span>` : ""}</td>
        <td class="num bid${dimClass(r, "web")}" data-l="투찰금액">${edit ? `<input class="edit" data-f="bid" value="${esc(Number(r.bid).toLocaleString("ko-KR"))}">` : won(r.bid)}</td>
        <td class="num out${dimClass(r, "out")}" data-l="외주 금액">${outsourceCell(r, edit)}</td>
        <td class="num" data-l="기준 사정률">${pct3(r.rate)}</td>
        <td class="res" data-l="개찰 결과"><div>${resultCell(r)}${versusLines(r)}</div></td>
        <td class="act">${edit
          ? `<button type="button" data-act="save">저장</button> <button type="button" data-act="cancel">취소</button>`
          : `<button type="button" data-act="toggle" class="more">${open ? "접기 ▲" : "결과 ▼"}</button>`}</td>
      </tr>${open ? detailRow(r) : ""}`;
    }).join("");
  }
  // 투찰내역을 열면 결과가 없는 기록만 서버가 나라장터에서 받아 채움(한 번에 몇 건씩 — 남으면 이어서)
  const FETCHING = new Set(), OPEN_ROWS = new Set();
  async function fetchResults(ids = null, force = false) {
    const want = ids || LOG.filter((r) => !r.result || (r.result.status !== "완료")).map((r) => r.id);
    if (!want.length) return;
    want.forEach((id) => FETCHING.add(id)); renderLog();
    try {
      const d = await post("/api/bidlog/results", ids ? { ids, force } : {});
      LOG = d.entries || LOG;
      want.forEach((id) => FETCHING.delete(id)); renderLog();
      if (!ids && d.left > 0 && d.fetched > 0) fetchResults();
    } catch (err) {
      want.forEach((id) => FETCHING.delete(id)); renderLog();
      $("#bidlogSummary").textContent += ` · 개찰 결과를 받지 못함: ${err.message}`;
    }
  }
  async function loadLog(withResults = false) {
    try {
      LOG = (await api("/api/bidlog")).entries || [];
    } catch (err) {
      $("#bidlogRows").innerHTML = `<tr><td colspan="7" class="why">투찰내역을 불러오지 못했습니다: ${esc(err.message)}</td></tr>`;
      return;
    }
    renderLog();
    if (withResults) fetchResults();
  }
  $("#bidlogRows").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const tr = btn.closest("tr"), id = tr.dataset.id, act = btn.dataset.act;
    const r = LOG.find((x) => x.id === id);
    try {
      if (act === "toggle") {
        if (OPEN_ROWS.has(id)) { OPEN_ROWS.delete(id); renderLog(); return; }
        OPEN_ROWS.add(id);
        // 개찰 완료면 결과 아래 투찰 업체 목록도(처음 펼칠 때 서버에서 받음)
        if (r && r.result && r.result.status === "완료" && !Array.isArray(BIDDERS.get(id))) loadBidders(id); else renderLog();
        return;
      }
      if (act === "refetch") { BIDDERS.delete(id); await fetchResults([id], true); if (OPEN_ROWS.has(id)) loadBidders(id); return; }
      if (act === "edit") { EDITING = id; renderLog(); return; }
      if (act === "cancel") { EDITING = null; renderLog(); return; }
      if (act === "save") {
        const val = (f) => tr.querySelector(`input[data-f="${f}"]`).value;
        LOG = (await post("/api/bidlog/update", { id, bid: val("bid").replace(/[^\d.]/g, ""), outsource: val("outsource").replace(/[^\d.]/g, ""), actual: tr.querySelector('select[data-f="actual"]').value })).entries || [];
        EDITING = null; renderLog(); return;
      }
      if (act === "del") {
        if (!confirm(`이 투찰 기록을 지울까요?\n${r ? `${r.noticeNo} · ${r.title} · ${won(r.bid)}원` : ""}`)) return;
        LOG = (await post("/api/bidlog/delete", { id })).entries || [];
        renderLog();
      }
    } catch (err) {
      alert(err.message);
    }
  });
  $("#bidlogQ").addEventListener("input", renderLog);
  $("#bidlogKind").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-kind]");
    if (!b) return;
    LOG_KIND = b.dataset.kind;
    renderLog();
  });
  // '결과 새로 고침'(11/11 사용자 요청) — 줄마다 있는 '결과 다시 받기'를 모든 기록에: 목록을 다시 받고, 완료된 결과도 나라장터에서 다시 받음.
  // 서버는 한 번에 8건(MAX_PER_CALL)까지라 8건씩 나눠 보냄.
  async function refetchAll() {
    const btn = $("#bidlogReload");
    btn.disabled = true;
    try {
      await loadLog(false);
      const ids = LOG.map((r) => r.id);
      BIDDERS.clear();
      for (let i = 0; i < ids.length; i += 8) await fetchResults(ids.slice(i, i + 8), true);
      OPEN_ROWS.forEach((id) => {
        const r = LOG.find((x) => x.id === id);
        if (r && r.result && r.result.status === "완료") loadBidders(id);
      });
    } finally {
      btn.disabled = false;
    }
  }
  $("#bidlogReload").addEventListener("click", refetchAll);
  // 두 쪽 전환 — 투찰내역 쪽으로 가면 목록을 새로 받음(다른 사람이 기록했을 수 있어서)
  function showPage(page) {
    document.querySelectorAll("[data-calcpage]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.calcpage === page)));
    $("#calcPage").hidden = page !== "calc";
    $("#bidlogPage").hidden = page !== "log";
    if (page === "log") loadLog(true);
  }
  document.querySelectorAll("[data-calcpage]").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.calcpage)));
  loadLog();

  render();
})();
