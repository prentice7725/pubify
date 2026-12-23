"""The phone viewer's page (ADR-106): the book's EPUB in a frame the size of a phone
screen, turned page by page like a reading app. Plain HTML, CSS and JavaScript, no
external resources.

The documents come straight from the EPUB (``/book/<id>/<member>``) and are laid out by
the browser with the book's own stylesheet. The viewer adds only what a reading app adds:
the screen size, the text size, the theme, and pages (CSS columns). Beside the screen
it shows the page of the PDF that the text on the screen was read from (ADR-121): the
blocks carry ``data-source-page``, the picture comes from ``/api/books/<id>/source/<n>.jpg``. __ID__ and __NAME__
are filled in by the server. Every text from the server is put in with textContent.
"""

WIDTH = 390  # the default screen, the width the model review's screenshots are taken at (review/epub_shots.py)

VIEWER_HTML = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__NAME__ · Pubify</title>
<style>
  :root { --line:#d0d4da; --ink:#1d2329; --muted:#5d6670; --accent:#1f6feb; --bg:#e9ebee; }
  * { box-sizing:border-box; }
  html, body { height:100%; }
  body { margin:0; font:14px/1.5 system-ui, "Malgun Gothic", "Apple SD Gothic Neo", sans-serif; color:var(--ink); background:var(--bg);
         display:flex; flex-direction:column; }
  #bar { display:flex; gap:14px; align-items:center; flex-wrap:wrap; padding:8px 16px; background:#fff; border-bottom:1px solid var(--line); }
  #bar h1 { font-size:15px; margin:0 8px 0 0; max-width:30ch; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  #bar label { color:var(--muted); font-size:13px; display:flex; gap:6px; align-items:center; }
  button, select, input { font:inherit; }
  button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:3px 10px; cursor:pointer; }
  button:disabled { opacity:.45; cursor:default; }
  select, input[type=number] { border:1px solid var(--line); border-radius:6px; padding:3px 6px; background:#fff; }
  input[type=number] { width:5.5em; }
  #work { flex:1; min-height:0; display:flex; }
  #toc { width:300px; flex:none; overflow:auto; background:#fff; border-right:1px solid var(--line); padding:8px 0; }
  #toc[hidden] { display:none; }
  #toc button { display:block; width:100%; text-align:left; border:0; border-radius:0; padding:4px 12px; background:none; font-size:13px; }
  #toc button:hover { background:#f1f4f8; }
  #toc button.here { color:var(--accent); font-weight:600; }
  #stage { flex:1; min-width:0; display:flex; align-items:center; justify-content:center; gap:28px; padding:0 70px; overflow:hidden; position:relative; }
  #source { flex:0 1 auto; min-width:0; max-width:52%; height:100%; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:6px; }
  #source[hidden] { display:none; }
  #source img { display:block; min-height:0; max-width:100%; max-height:calc(100% - 60px); background:#fff; box-shadow:0 6px 20px rgba(0,0,0,.18); }
  #srcbar { display:flex; gap:8px; align-items:center; color:var(--muted); font-size:13px; white-space:nowrap; }
  #srcwhere { min-width:17em; text-align:center; font-variant-numeric:tabular-nums; }
  #phone { background:#16181b; border-radius:34px; padding:14px 10px; box-shadow:0 10px 30px rgba(0,0,0,.25); transform-origin:center center; flex:none; }
  #screen { background:#fff; border-radius:22px; overflow:hidden; display:flex; flex-direction:column; }
  #screen.dark { background:#111; } #screen.sepia { background:#f6efdc; }
  #head, #foot { flex:none; height:26px; line-height:26px; padding:0 14px; font-size:11px; color:#8a9099; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #foot { text-align:center; }
  #view { border:0; flex:1; min-height:0; width:100%; display:block; background:transparent; }
  .turn { position:absolute; top:50%; transform:translateY(-50%); font-size:22px; padding:10px 12px; border-radius:50%; }
  #prev { left:16px; } #next { right:16px; }
  /* the place changes at every turn ("원본 8쪽", "원본 8–9쪽"): its room is kept, so the bar never wraps
     differently from one page to the next and the screen under it stays where it is */
  #where { color:var(--muted); font-size:13px; margin-left:auto; min-width:25em; text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }
  #docs { width:160px; }
</style>
</head>
<body>
<div id="bar">
  <h1 id="name">__NAME__</h1>
  <button id="tocbtn">목차</button>
  <label>화면 <select id="device">
    <option value="360x740">작은 폰 360×740</option>
    <option value="390x844">폰 390×844</option>
    <option value="430x932">큰 폰 430×932</option>
    <option value="768x1024">태블릿 768×1024</option>
  </select></label>
  <label>글자 <button id="smaller" title="글자 작게">가−</button><span id="font"></span><button id="larger" title="글자 크게">가+</button></label>
  <label>바탕 <select id="theme"><option value="light">밝게</option><option value="sepia">세피아</option><option value="dark">어둡게</option></select></label>
  <label>넘기기 <select id="mode"><option value="page">쪽 넘김</option><option value="scroll">스크롤</option></select></label>
  <label>원본 쪽 <input id="goto" type="number" min="1" step="1"><button id="go">이동</button></label>
  <label><input id="showsrc" type="checkbox"> 원본 나란히</label>
  <input id="docs" type="range" min="0" value="0" step="1" title="문서 이동">
  <span id="where"></span>
</div>
<div id="work">
  <nav id="toc" hidden></nav>
  <div id="stage">
    <button id="prev" class="turn" title="앞 쪽 (←)">‹</button>
    <div id="source" hidden>
      <div id="srcbar"><button id="srcprev" title="앞 원본 쪽">‹</button><span id="srcwhere"></span><button id="srcnext" title="다음 원본 쪽">›</button></div>
      <img id="srcimg" alt="원본 쪽">
    </div>
    <div id="phone"><div id="screen"><div id="head"></div><iframe id="view" title="책"></iframe><div id="foot"></div></div></div>
    <button id="next" class="turn" title="다음 쪽 (→)">›</button>
  </div>
</div>
<script>
"use strict";
const ID = "__ID__", BOOK = `/book/${ID}/`, KEY = `pubify-read-${ID}`;
const PAD_X = 18, PAD_Y = 14, BARS = 52;  // the screen's margins, and the two strips above and under the page
const $ = id => document.getElementById(id);
const view = $("view");
const S = Object.assign({device: "390x844", font: 100, theme: "light", mode: "page", doc: 0, frac: 0, source: true}, JSON.parse(localStorage.getItem(KEY) || "{}"));
let M = null, cur = 0, page = 0, pages = 1, pending = null, lastWheel = 0;
// the source pages on the screen, the one shown beside it (the user may step from it), and the one that takes most of the screen
let src = {first: null, last: null, at: null, most: null};

const size = () => { const [w, h] = S.device.split("x").map(Number); return {w, h: h - BARS}; };
const doc = () => view.contentDocument;
const save = () => { S.doc = cur; S.frac = fraction(); localStorage.setItem(KEY, JSON.stringify(S)); };

function fraction() {
  const d = doc();
  if (!d || !d.documentElement) return 0;
  if (S.mode === "page") return pages > 1 ? page / pages : 0;
  const e = d.scrollingElement || d.documentElement;
  return e.scrollHeight > e.clientHeight ? e.scrollTop / e.scrollHeight : 0;
}

function fit() {
  const [w, h] = S.device.split("x").map(Number);
  $("screen").style.width = w + "px";
  $("screen").style.height = h + "px";
  $("screen").className = S.theme;
  const stage = $("stage");
  $("source").hidden = !S.source;
  // with the source page beside it the phone has half of the stage
  const room = S.source ? (stage.clientWidth - 168) / 2 : stage.clientWidth - 140;
  const scale = Math.min(1, (stage.clientHeight - 24) / (h + 28), room / (w + 20));
  // a scaled phone still takes its full size in the row: give the room back
  $("phone").style.margin = `0 ${-(w + 20) * (1 - Math.max(0.3, scale)) / 2}px`;
  $("phone").style.transform = `scale(${Math.max(0.3, scale)})`;
}

function css() {
  const {w, h} = size();
  let out = `html { font-size: ${S.font}% !important; }\n`;
  if (S.mode === "page")
    out += `html { height: 100% !important; overflow: hidden !important; }
body { margin: 0 !important; padding: ${PAD_Y}px ${PAD_X}px !important; box-sizing: border-box !important; height: 100% !important;
       column-width: ${w - 2 * PAD_X}px; column-gap: ${2 * PAD_X}px; column-fill: auto; }
img, svg { max-height: ${h - 2 * PAD_Y - 30}px; object-fit: contain; }
figure.cover { break-after: column !important; }
div.leaf { break-before: column !important; break-after: column !important; }
div.toc-pages { break-before: column !important; break-after: column !important; }\n`;
  else
    out += `body { margin: 0 !important; padding: ${PAD_Y}px ${PAD_X}px !important; }\n`;
  if (S.theme === "sepia") out += "html { background: #f6efdc !important; }\n";
  if (S.theme === "dark") out += "html { background: #fff !important; filter: invert(1) hue-rotate(180deg); }\nimg, svg { filter: invert(1) hue-rotate(180deg); }\n";
  return out;
}

function layout(where) {
  const d = doc();
  if (!d || !d.documentElement) return;
  let st = d.getElementById("pubify-view");
  if (!st) {
    st = d.createElementNS("http://www.w3.org/1999/xhtml", "style");
    st.id = "pubify-view";
    (d.head || d.documentElement).appendChild(st);
  }
  st.textContent = css();
  const {w} = size();
  d.documentElement.style.minWidth = "";
  pages = S.mode === "page" ? Math.max(1, Math.ceil((d.documentElement.scrollWidth - 2) / w)) : 1;
  // the columns end short of a whole screen: without this the last page cannot be scrolled
  // all the way and shows shifted to the right
  if (S.mode === "page") d.documentElement.style.minWidth = `${pages * w}px`;
  place(where);
}

function target(where) {
  const d = doc();
  if (where.id) return d.getElementById(where.id);
  if (where.source !== undefined) return d.querySelector(`[data-source-page="${where.source}"]`) || d.getElementById(`page-${where.source}`);
  return null;
}

function place(where) {
  const d = doc(), win = view.contentWindow, {w} = size();
  const el = target(where || {});
  if (S.mode === "page") {
    if (el) page = Math.floor((el.getBoundingClientRect().left + win.scrollX + 1) / w);
    else if (where && where.last) page = pages - 1;
    else page = Math.round(((where && where.frac) || 0) * pages);
    page = Math.min(pages - 1, Math.max(0, page));
    win.scrollTo(page * w, 0);
  } else {
    const e = d.scrollingElement || d.documentElement;
    if (el) el.scrollIntoView();
    else e.scrollTop = where && where.last ? e.scrollHeight : ((where && where.frac) || 0) * e.scrollHeight;
  }
  status();
}

function sourcePages() {
  const d = doc(), {w, h} = size();
  let first = null, last = null, before = null;
  const shown = new Map();  // source page -> how much of the screen its blocks take
  for (const e of d.querySelectorAll("[data-source-page]")) {
    const r = e.getBoundingClientRect();
    const n = Number(e.getAttribute("data-source-page"));
    if (S.mode === "page" ? r.right <= 0 : r.bottom <= 0) before = n;  // what the screen goes on from
    if (!(S.mode === "page" ? r.right > 0 && r.left < w : r.bottom > 0 && r.top < h)) continue;
    if (first === null) first = n;
    last = n;
    // a block cut by a page break has a box on each page: only what is on this screen counts
    let area = 0;
    for (const c of e.getClientRects())
      area += Math.max(0, Math.min(c.right, w) - Math.max(c.left, 0)) * Math.max(0, Math.min(c.bottom, h) - Math.max(c.top, 0));
    shown.set(n, (shown.get(n) || 0) + area);
  }
  // a screen in the middle of one long block names no page: it is still the page before
  if (first === null && before !== null) first = last = before;
  // of the pages on the screen the one that takes most of it is shown, not the first: one
  // last line of a page over a screenful of the next kept the page before beside it
  let at = first, most = 0;
  for (const [n, area] of shown) if (area > most) { at = n; most = area; }
  if (first !== src.first || last !== src.last || at !== src.most) { src = {first, last, at, most: at}; showSource(); }
  return first === null ? "" : first === last ? ` · 원본 ${first + 1}쪽` : ` · 원본 ${first + 1}–${last + 1}쪽`;
}

function showSource() {
  if (!S.source || src.at === null) return;
  const range = src.first === src.last ? "" : ` (이 화면: ${src.first + 1}–${src.last + 1}쪽)`;
  $("srcwhere").textContent = `원본 ${src.at + 1}쪽${range}`;
  $("srcprev").disabled = src.at <= 0;
  $("srcnext").disabled = src.at >= Number($("goto").max) - 1;
  const url = `/api/books/${ID}/source/${src.at}.jpg`;
  if ($("srcimg").getAttribute("src") !== url) $("srcimg").src = url;
}

function status() {
  const part = S.mode === "page" ? ` · ${page + 1}/${pages}쪽` : "";
  $("where").textContent = `문서 ${cur + 1}/${M.spine.length}${part}` + sourcePages();
  $("foot").textContent = S.mode === "page" ? `${page + 1} / ${pages}` : "";
  $("docs").value = cur;
  $("prev").disabled = cur === 0 && (S.mode !== "page" || page === 0);
  $("next").disabled = cur === M.spine.length - 1 && (S.mode !== "page" || page === pages - 1);
  let here = -1;
  M.toc.forEach((t, k) => { if (t.doc !== -1 && t.doc <= cur) here = k; });
  [...$("toc").children].forEach((b, k) => b.classList.toggle("here", k === here));
  $("head").textContent = here >= 0 ? M.toc[here].title : M.title;
  save();
}

function open(index, where) {
  cur = Math.min(M.spine.length - 1, Math.max(0, index));
  pending = where || {frac: 0};
  view.src = BOOK + M.spine[cur].split("/").map(encodeURIComponent).join("/");
}

function turn(step) {
  if (S.mode === "page" && page + step >= 0 && page + step < pages) {
    page += step;
    view.contentWindow.scrollTo(page * size().w, 0);
    return status();
  }
  if (cur + step < 0 || cur + step >= M.spine.length) return;
  open(cur + step, step < 0 ? {last: true} : {frac: 0});
}

function follow(a) {
  const url = new URL(a.href, view.contentWindow.location.href);
  if (url.origin !== location.origin || !url.pathname.startsWith(BOOK)) { window.open(url.href, "_blank", "noopener"); return; }
  const name = decodeURIComponent(url.pathname.slice(BOOK.length)), index = M.spine.indexOf(name), id = decodeURIComponent(url.hash.slice(1));
  if (index === -1) return;
  if (index === cur) place(id ? {id} : {frac: 0}); else open(index, id ? {id} : {frac: 0});
}

function keys(e) {
  if (e.target && /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (["ArrowRight", "PageDown", " "].includes(e.key)) { e.preventDefault(); turn(1); }
  else if (["ArrowLeft", "PageUp"].includes(e.key)) { e.preventDefault(); turn(-1); }
}

view.addEventListener("load", () => {
  const d = doc();
  if (!d || !d.documentElement || !M) return;
  d.addEventListener("click", e => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (a) { e.preventDefault(); return follow(a); }
    if (S.mode !== "page" || String(view.contentWindow.getSelection())) return;
    const {w} = size();
    if (e.clientX < w * 0.3) turn(-1); else if (e.clientX > w * 0.7) turn(1);
  });
  d.addEventListener("keydown", keys);
  d.addEventListener("wheel", e => {
    if (S.mode !== "page" || Date.now() - lastWheel < 250 || Math.abs(e.deltaY) < 8) return;
    lastWheel = Date.now();
    turn(e.deltaY > 0 ? 1 : -1);
  }, {passive: true});
  d.addEventListener("scroll", () => { if (S.mode === "scroll") status(); }, {passive: true});
  const where = pending;
  pending = null;
  layout(where);
  // pictures change the height of what comes after them: lay out again once they are in
  Promise.all([...d.images].filter(i => !i.complete).map(i => new Promise(r => { i.onload = i.onerror = r; }))).then(() => layout(where));
});

function relayout() { const f = fraction(); fit(); layout({frac: f}); }

$("device").onchange = e => { S.device = e.target.value; relayout(); };
$("theme").onchange = e => { S.theme = e.target.value; relayout(); };
$("mode").onchange = e => { const f = fraction(); S.mode = e.target.value; fit(); view.contentWindow.scrollTo(0, 0); layout({frac: f}); };
$("smaller").onclick = () => { S.font = Math.max(70, S.font - 10); $("font").textContent = S.font + "%"; relayout(); };
$("larger").onclick = () => { S.font = Math.min(250, S.font + 10); $("font").textContent = S.font + "%"; relayout(); };
$("prev").onclick = () => turn(-1);
$("next").onclick = () => turn(1);
$("tocbtn").onclick = () => { $("toc").hidden = !$("toc").hidden; fit(); };
$("docs").oninput = e => open(Number(e.target.value), {frac: 0});
$("showsrc").onchange = e => { S.source = e.target.checked; relayout(); showSource(); };
// the arrows over the source page look at the pages around it; the book stays where it is
$("srcprev").onclick = () => { if (src.at > 0) { src.at -= 1; showSource(); } };
$("srcnext").onclick = () => { src.at += 1; showSource(); };
function gotoSource(n) {
  const keys = Object.keys(M.pages).map(Number).sort((a, b) => a - b);
  if (!keys.length) return;
  const at = keys.filter(k => k <= n).pop();  // a page without text of its own: the one before it
  const p = at === undefined ? keys[0] : at;
  if (M.pages[p] === cur) place({source: p}); else open(M.pages[p], {source: p});
}
$("go").onclick = () => { const n = Number($("goto").value); if (n >= 1) gotoSource(n - 1); };
$("goto").onkeydown = e => { if (e.key === "Enter") $("go").onclick(); };
document.addEventListener("keydown", keys);
window.addEventListener("resize", fit);
// the stage also changes size when the bar above it wraps: the phone is fitted again
new ResizeObserver(fit).observe($("stage"));

(async () => {
  const r = await fetch(`/api/books/${ID}/reading`);
  if (!r.ok) { $("where").textContent = "이 책의 EPUB을 열 수 없습니다. 서재에서 다시 변환해 주세요."; return; }
  M = await r.json();
  M.toc.forEach(t => { t.doc = M.spine.indexOf(t.href); });
  for (const t of M.toc) {
    const b = document.createElement("button");
    b.textContent = t.title;
    b.style.paddingLeft = 12 + 14 * t.level + "px";
    b.onclick = () => { if (t.doc === -1) return; if (t.doc === cur) place(t.id ? {id: t.id} : {frac: 0}); else open(t.doc, t.id ? {id: t.id} : {frac: 0}); };
    $("toc").append(b);
  }
  if (!M.spine.length) { $("where").textContent = "이 EPUB에는 읽을 문서가 없습니다."; return; }
  $("showsrc").checked = S.source;
  $("device").value = S.device; $("theme").value = S.theme; $("mode").value = S.mode; $("font").textContent = S.font + "%";
  $("docs").max = M.spine.length - 1;
  const last = Math.max(...Object.keys(M.pages).map(Number), 0);
  $("goto").max = last + 1; $("goto").placeholder = `1–${last + 1}`;
  fit();
  const asked = new URLSearchParams(location.hash.slice(1)).get("p");
  if (asked !== null && /^\d+$/.test(asked)) { cur = -1; gotoSource(Number(asked)); }
  else open(S.doc, {frac: S.frac});
})();
</script>
</body>
</html>
"""
