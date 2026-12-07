// 지일 제안서 가져오기 — 디자인 평가서 웹앱의 '피그마용 파일'(JSON)로 쪽마다 프레임을 만듦.
figma.showUI(__html__, { width: 300, height: 140 });

const GAP = 80;
const FAMILIES = ['Malgun Gothic', '맑은 고딕', 'Pretendard', 'Noto Sans KR', 'Nanum Gothic', 'NanumGothic'];
const REGULAR = ['Regular', 'Normal', 'Medium', 'Book'];
const BOLD = ['Bold', 'SemiBold', 'Semi Bold', 'ExtraBold', 'Extra Bold', 'Black'];

async function pickFonts(want) {
  const fams = new Map();
  for (const f of await figma.listAvailableFontsAsync()) {
    if (!fams.has(f.fontName.family)) fams.set(f.fontName.family, new Set());
    fams.get(f.fontName.family).add(f.fontName.style);
  }
  const family = [want, ...FAMILIES].filter(Boolean).find(x => fams.has(x)) || 'Inter';
  const styles = fams.get(family) || new Set(['Regular', 'Bold']);
  const reg = REGULAR.find(s => styles.has(s)) || [...styles][0];
  const bold = BOLD.find(s => styles.has(s)) || reg;
  const fonts = { regular: { family, style: reg }, bold: { family, style: bold } };
  await figma.loadFontAsync(fonts.regular);
  await figma.loadFontAsync(fonts.bold);
  return fonts;
}

const paint = c => ({ type: 'SOLID', color: { r: c.r, g: c.g, b: c.b }, opacity: c.a == null ? 1 : c.a });
const same = (a, b) => a && b && a.w === b.w && a.dashed === b.dashed && a.c.r === b.c.r && a.c.g === b.c.g && a.c.b === b.c.b;

function addRect(frame, r) {
  const b = r.borders || [];
  const all = b.length === 4 && b.every(x => same(x, b[0]));
  if (r.fill || all) {
    const n = figma.createRectangle();
    n.name = all && b[0].dashed ? '이미지 자리' : '상자';
    frame.appendChild(n);
    n.x = r.x; n.y = r.y; n.resize(Math.max(r.w, 0.01), Math.max(r.h, 0.01));
    n.fills = r.fill ? [paint(r.fill)] : [];
    if (all) {
      n.strokes = [paint(b[0].c)]; n.strokeWeight = b[0].w; n.strokeAlign = 'INSIDE';
      if (b[0].dashed) n.dashPattern = [4, 3];
    }
  }
  if (all) return;
  // 변마다 다른 테두리는 얇은 선 상자로
  const side = [
    s => [r.x, r.y, r.w, s.w], s => [r.x + r.w - s.w, r.y, s.w, r.h],
    s => [r.x, r.y + r.h - s.w, r.w, s.w], s => [r.x, r.y, s.w, r.h]];
  b.forEach((s, i) => {
    if (!s) return;
    const [x, y, w, h] = side[i](s);
    const n = figma.createRectangle();
    n.name = '선'; frame.appendChild(n);
    n.x = x; n.y = y; n.resize(Math.max(w, 0.01), Math.max(h, 0.01)); n.fills = [paint(s.c)];
  });
}

function addText(frame, t, fonts) {
  const n = figma.createText();
  frame.appendChild(n);
  n.fontName = fonts.regular;
  n.characters = t.text;
  n.lineHeight = { unit: 'PIXELS', value: t.lineHeight };
  for (const r of t.runs) {
    if (r.end <= r.start) continue;
    n.setRangeFontName(r.start, r.end, r.bold ? fonts.bold : fonts.regular);
    n.setRangeFontSize(r.start, r.end, Math.max(r.size, 1));
    if (r.color) n.setRangeFills(r.start, r.end, [paint(r.color)]);
  }
  const align = t.align === 'center' ? 'CENTER' : (t.align === 'right' || t.align === 'end') ? 'RIGHT' : 'LEFT';
  n.textAlignHorizontal = align;
  if (t.single) {
    // 한 줄 글은 글꼴 폭이 조금 달라도 줄이 안 바뀌게 — 정렬 기준(왼쪽·가운데·오른쪽)은 그대로
    n.textAutoResize = 'WIDTH_AND_HEIGHT';
    const dx = align === 'CENTER' ? (t.w - n.width) / 2 : align === 'RIGHT' ? t.w - n.width : 0;
    n.x = t.x + dx; n.y = t.y;
  } else {
    n.textAutoResize = 'HEIGHT';
    n.resize(Math.max(t.w + 2, 4), Math.max(t.h, 1));
    n.x = t.x; n.y = t.y;
  }
  n.name = t.text.replace(/\s+/g, ' ').slice(0, 30);
}

figma.ui.onmessage = async msg => {
  if (msg.type !== 'build') return;
  try {
    const data = msg.data;
    const fonts = await pickFonts(data.font);
    const page = figma.createPage();
    page.name = data.title || '제안서';
    await figma.setCurrentPageAsync(page);
    const frames = [];
    let x = 0;
    for (const p of data.pages) {
      const f = figma.createFrame();
      page.appendChild(f);
      f.name = p.name; f.resize(p.w, p.h); f.x = x; f.y = 0; f.clipsContent = true;
      f.fills = [{ type: 'SOLID', color: { r: 1, g: 1, b: 1 } }];
      for (const r of p.rects) addRect(f, r);
      for (const t of p.texts) addText(f, t, fonts);
      frames.push(f); x += p.w + GAP;
    }
    figma.viewport.scrollAndZoomIntoView(frames);
    figma.ui.postMessage({ text: `${frames.length}쪽을 만들었습니다 (글꼴 ${fonts.regular.family})` });
  } catch (e) {
    figma.ui.postMessage({ text: '오류: ' + (e && e.message || e) });
  }
};
