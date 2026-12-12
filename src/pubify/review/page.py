"""The review page: plain HTML, CSS and JavaScript (no external resources).

__TOKEN__ and __TITLE__ are filled in by the server. Block boxes are drawn from the
blocks' canonical bboxes (points, top-left origin) scaled to the shown page image.
In region mode a dragged rectangle is turned back into canonical points and saved as a
``set_region`` correction (figure, table or code).
"""

PAGE_HTML = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>검토 — __TITLE__</title>
<style>
  :root { --line:#d0d4da; --ink:#1d2329; --muted:#5d6670; --accent:#1f6feb; --warn:#b35900; --bg:#f6f7f9; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.5 system-ui, "Malgun Gothic", sans-serif; color:var(--ink); background:var(--bg); }
  header { position:sticky; top:0; z-index:5; display:flex; gap:12px; align-items:center; padding:8px 14px; background:#fff; border-bottom:1px solid var(--line); flex-wrap:wrap; }
  header h1 { font-size:15px; margin:0 12px 0 0; font-weight:600; }
  button, select, input { font:inherit; }
  button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:4px 10px; cursor:pointer; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
  button:disabled { opacity:.5; cursor:default; }
  #status { color:var(--muted); }
  main { display:grid; grid-template-columns:minmax(320px, 1fr) minmax(320px, 1fr); gap:14px; padding:14px; }
  #stage { position:relative; background:#fff; border:1px solid var(--line); align-self:start; }
  #stage img { display:block; width:100%; height:auto; }
  .box { position:absolute; border:1.5px solid rgba(31,111,235,.55); background:rgba(31,111,235,.06); cursor:pointer; }
  .box.review { border-color:rgba(179,89,0,.75); }
  .box.sel { border:2.5px solid var(--accent); background:rgba(31,111,235,.18); }
  .box span { position:absolute; left:0; top:-15px; font-size:10px; background:#fff; padding:0 3px; color:var(--muted); white-space:nowrap; }
  #side { display:flex; flex-direction:column; gap:14px; }
  section { background:#fff; border:1px solid var(--line); border-radius:8px; padding:10px 12px; }
  section h2 { font-size:13px; margin:0 0 8px; color:var(--muted); font-weight:600; }
  .blk { border-top:1px solid var(--line); padding:8px 0; }
  .blk:first-of-type { border-top:none; }
  .blk.sel { background:#eef4ff; margin:0 -12px; padding:8px 12px; }
  .blk .head { display:flex; gap:8px; align-items:center; }
  .blk .id { color:var(--muted); font-size:12px; }
  .blk .text { white-space:pre-wrap; word-break:break-all; margin-top:4px; max-height:8.5em; overflow:hidden; }
  .blk.sel .text { max-height:none; }
  .flag { color:var(--warn); font-size:12px; }
  textarea { width:100%; min-height:7em; font:13px/1.5 ui-monospace, Consolas, monospace; margin-top:6px; }
  .actions { display:flex; gap:6px; flex-wrap:wrap; margin-top:6px; }
  .ov { display:flex; gap:8px; align-items:baseline; padding:3px 0; border-top:1px dashed var(--line); font-size:13px; }
  .ov:first-of-type { border-top:none; }
  .ov code { color:var(--muted); }
  #err { color:#b3261e; }
  #stage.drawing { cursor:crosshair; }
  #stage.drawing .box { pointer-events:none; }
  .region { position:absolute; border:2px dashed var(--warn); background:rgba(179,89,0,.08); pointer-events:none; }
  .region span { position:absolute; right:0; top:-16px; font-size:10px; background:#fff; padding:0 3px; color:var(--warn); white-space:nowrap; }
  .region.new { border-style:solid; }
  .region.flagbox { border:2px solid #b3261e; background:rgba(179,38,30,.07); }
  .region.flagbox span { color:#b3261e; }
  button.on { background:var(--warn); border-color:var(--warn); color:#fff; }
  #regionform[hidden] { display:none; }
  #regionform .actions { align-items:center; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <button id="prev" title="이전 쪽">◀</button>
  <label>쪽 <input id="pageno" type="number" min="1" style="width:5em"></label>
  <span id="pagecount"></span>
  <button id="next" title="다음 쪽">▶</button>
  <button id="draw" title="원본 쪽에 사각형을 끌어 그림·표·코드로 지정합니다">영역 지정</button>
  <button id="reparse" title="이 쪽 블록을 Docling 결과로 바꿉니다">이 쪽 Docling으로 재처리</button>
  <button id="rebuild" class="primary">다시 만들기</button>
  <span id="status"></span>
  <span id="err"></span>
</header>
<main>
  <div id="stage"><img id="pageimg" alt="원본 쪽"></div>
  <div id="side">
    <section id="regionform" hidden><h2>그린 영역을 무엇으로 볼까요?</h2>
      <div class="actions">
        <select id="regionkind"><option value="figure">그림</option><option value="table">표</option><option value="code">코드</option></select>
        <input id="regionreason" placeholder="이유 (예: 도표가 글자로 흩어짐)" style="flex:1; min-width:12em">
        <button id="regionsave" class="primary">저장</button>
        <button id="regioncancel">취소</button>
      </div>
      <div class="id" id="regioninfo"></div>
    </section>
    <section><h2>보존 검사가 표시한 쪽 <span id="flagcount"></span></h2>
      <div class="actions"><select id="flags" style="flex:1; min-width:14em"></select><button id="flagnext">다음 표시</button></div>
      <div id="pageflags" class="id"></div>
    </section>
    <section id="unresolvedbox" hidden><h2>검수 모델이 고치지 못한 곳 <span id="unresolvedcount"></span></h2>
      <div id="unresolved"></div>
    </section>
    <section><h2>이 쪽의 블록</h2><div id="blocks"></div></section>
    <section><h2>교정 목록 (다시 만들기 때 적용)</h2><div id="ovs"></div></section>
  </div>
</main>
<script>
const TOKEN = "__TOKEN__";
const KINDS = ["heading","paragraph","list","code","caption","footnote","page_artifact"];
const ACTION_LABEL = {replace_text:"글 고침", replace_code:"코드 고침", set_kind:"종류 바꿈", drop:"지움",
                      merge_next:"다음과 합침", split:"나눔", reparse_page:"쪽 재처리", set_region:"영역 지정"};
const REGION_LABEL = {figure:"그림", table:"표", code:"코드"};
let book = null, pageIdx = 0, selected = null, drawing = false, drag = null, pending = null;
const $ = (id) => document.getElementById(id);

async function api(path, body) {
  const opt = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json", "X-Review-Token":TOKEN}, body:JSON.stringify(body)};
  const r = await fetch(path, opt);
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.status);
  return data;
}
function showError(e) { $("err").textContent = e ? String(e.message || e) : ""; }

async function load(keepPage) {
  book = await api("/api/book");
  if (!keepPage) pageIdx = 0;
  const last = book.pages.length ? book.pages[book.pages.length - 1].index + 1 : 0;  // pages are shown counted from 1 (ADR-058)
  $("pageno").max = last;
  $("pagecount").textContent = `/ ${last}`;
  renderStatus(book.status);
  renderOverrides();
  renderFlags();
  renderUnresolved();
  showPage(pageIdx);
}
function currentPage() { return book.pages[pageIdx]; }
function blocksOnPage(p) { return book.blocks.filter(b => b.spans.some(s => s.page === p.index)); }

function showPage(i) {
  pageIdx = Math.max(0, Math.min(book.pages.length - 1, i));
  const p = currentPage();
  $("pageno").value = p.index + 1;
  const img = $("pageimg");
  img.onload = drawBoxes;
  img.src = `/api/page/${p.index}.png`;
  renderBlocks();
}
function drawBoxes() {
  if (!book) return;  // a resize before the book is loaded
  const stage = $("stage"), img = $("pageimg"), p = currentPage();
  stage.querySelectorAll(".box").forEach(n => n.remove());
  const k = img.clientWidth / p.width;
  for (const b of blocksOnPage(p)) {
    for (const s of b.spans.filter(s => s.page === p.index)) {
      const d = document.createElement("div");
      d.className = "box" + (b.review ? " review" : "") + (b.id === selected ? " sel" : "");
      d.dataset.id = b.id;
      Object.assign(d.style, {left:`${s.bbox[0]*k}px`, top:`${s.bbox[1]*k}px`, width:`${(s.bbox[2]-s.bbox[0])*k}px`, height:`${(s.bbox[3]-s.bbox[1])*k}px`});
      const tag = document.createElement("span"); tag.textContent = b.kind; d.appendChild(tag);
      d.onclick = () => select(b.id, true);
      stage.appendChild(d);
    }
  }
  drawRegions();
  renderPageFlags();
}
function regionBox(bbox, cls, label) {
  const k = $("pageimg").clientWidth / currentPage().width;
  const d = document.createElement("div"); d.className = cls;
  Object.assign(d.style, {left:`${bbox[0]*k}px`, top:`${bbox[1]*k}px`, width:`${(bbox[2]-bbox[0])*k}px`, height:`${(bbox[3]-bbox[1])*k}px`});
  if (label) { const t = document.createElement("span"); t.textContent = label; d.append(t); }
  $("stage").append(d);
  return d;
}
function drawRegions() {
  $("stage").querySelectorAll(".region").forEach(n => n.remove());
  const p = currentPage();
  for (const ov of book.overrides.filter(o => o.action === "set_region" && o.page_index === p.index))
    regionBox(ov.bbox, "region", `영역: ${REGION_LABEL[ov.region_kind]} (${ov.id})`);
  if (pending && pending.page === p.index) regionBox(pending.bbox, "region new", "새 영역");
}
function toPoints(ev) {
  const r = $("pageimg").getBoundingClientRect(), p = currentPage(), k = r.width / p.width;
  const clamp = (v, hi) => Math.max(0, Math.min(hi, v));
  return [clamp((ev.clientX - r.left) / k, p.width), clamp((ev.clientY - r.top) / k, p.height)];
}
function setDrawing(on) {
  drawing = on;
  $("draw").classList.toggle("on", on);
  $("stage").classList.toggle("drawing", on);
  if (!on) { pending = null; $("regionform").hidden = true; drawRegions(); }
}
function startDrag(ev) {
  if (!drawing || ev.button !== 0) return;
  ev.preventDefault();
  drag = {from: toPoints(ev), el: null};
}
function moveDrag(ev) {
  if (!drag) return;
  const [x, y] = toPoints(ev), [x0, y0] = drag.from;
  const bbox = [Math.min(x0, x), Math.min(y0, y), Math.max(x0, x), Math.max(y0, y)];
  if (drag.el) drag.el.remove();
  drag.el = regionBox(bbox, "region new", ""); drag.bbox = bbox;
}
function endDrag() {
  if (!drag) return;
  const d = drag; drag = null;
  if (d.el) d.el.remove();
  if (!d.bbox || d.bbox[2] - d.bbox[0] < 4 || d.bbox[3] - d.bbox[1] < 4) return;
  pending = {page: currentPage().index, bbox: d.bbox.map(v => Math.round(v * 100) / 100)};
  $("regioninfo").textContent = `쪽 ${pending.page + 1}, [${pending.bbox.map(v => v.toFixed(0)).join(", ")}] pt`;
  $("regionform").hidden = false;
  drawRegions();
}
async function saveRegion() {
  if (!pending) return;
  await correct({action:"set_region", page_index:pending.page, bbox:pending.bbox, region_kind:$("regionkind").value,
                 reason:$("regionreason").value});
  if (!$("err").textContent) { $("regionreason").value = ""; setDrawing(false); }
}
function select(id, scroll) {
  selected = id;
  document.querySelectorAll(".box").forEach(n => n.classList.toggle("sel", n.dataset.id === id));
  renderBlocks();
  if (scroll) { const el = document.querySelector(`.blk[data-id="${CSS.escape(id)}"]`); if (el) el.scrollIntoView({block:"center"}); }
}
function renderBlocks() {
  const box = $("blocks"); box.textContent = "";
  for (const b of blocksOnPage(currentPage())) {
    const el = document.createElement("div");
    el.className = "blk" + (b.id === selected ? " sel" : ""); el.dataset.id = b.id;
    const head = document.createElement("div"); head.className = "head";
    const kind = document.createElement("select");
    for (const k of (KINDS.includes(b.kind) ? KINDS : [b.kind, ...KINDS])) { const o = document.createElement("option"); o.value = o.textContent = k; kind.appendChild(o); }
    kind.value = b.kind;
    kind.disabled = !KINDS.includes(b.kind) && !b.editable;
    kind.onchange = () => correct({action:"set_kind", block_id:b.id, kind:kind.value});
    const id = document.createElement("span"); id.className = "id"; id.textContent = b.id;
    head.append(kind, id);
    if (b.review) { const f = document.createElement("span"); f.className = "flag"; f.textContent = "검토 필요"; head.append(f); }
    el.append(head);
    const text = document.createElement("div"); text.className = "text"; text.textContent = b.text; el.append(text);
    if (b.id === selected) el.append(editor(b));
    el.onclick = (ev) => { if (ev.target === el || ev.target === text) select(b.id, false), drawBoxes(); };
    box.append(el);
  }
}
function editor(b) {
  const wrap = document.createElement("div");
  const ta = document.createElement("textarea"); ta.value = b.text; ta.disabled = !b.editable;
  const act = document.createElement("div"); act.className = "actions";
  const btn = (label, fn) => { const x = document.createElement("button"); x.textContent = label; x.onclick = (e) => { e.stopPropagation(); fn(); }; act.append(x); return x; };
  btn("글 저장", () => correct(b.kind === "code" ? {action:"replace_code", block_id:b.id, logical_text:ta.value}
                                                : {action:"replace_text", block_id:b.id, text:ta.value})).disabled = !b.editable;
  btn("커서 위치에서 나누기", () => {
    const at = ta.selectionStart;
    if (at <= 0 || at >= ta.value.length) return showError("나눌 위치에 커서를 두세요");
    correct({action:"split", block_id:b.id, at});
  }).disabled = !b.editable || b.kind === "code";
  btn("다음 블록과 합치기", () => correct({action:"merge_next", block_id:b.id})).disabled = !b.editable || b.kind === "code";
  btn("지우기", () => correct({action:"drop", block_id:b.id}));
  wrap.append(ta, act);
  return wrap;
}
const FLAG_LABEL = {"preserve.text_missing":"글자 누락", "preserve.code_dropped":"코드 글자 빠짐", "preserve.graphic_uncovered":"그림 미표시","preserve.running_header":"쪽 머리글",
                    "preserve.heading_repeats_title":"제목 반복", "preserve.link_target":"목차 링크"};
function flagPages() { return [...new Set((book.flags || []).map(f => f.page))].sort((a, b) => a - b); }
function renderFlags() {
  const sel = $("flags"); sel.textContent = "";
  const pages = flagPages();
  $("flagcount").textContent = `(${pages.length}쪽, ${(book.flags || []).length}건)`;
  const first = document.createElement("option"); first.value = ""; first.textContent = pages.length ? "쪽 고르기" : "표시된 쪽 없음"; sel.append(first);
  for (const p of pages) {
    const kinds = [...new Set(book.flags.filter(f => f.page === p).map(f => FLAG_LABEL[f.rule] || f.rule))];
    const o = document.createElement("option"); o.value = p; o.textContent = `쪽 ${p + 1}: ${kinds.join(", ")}`; sel.append(o);
  }
}
function renderUnresolved() {
  const list = book.unresolved || [], box = $("unresolved");
  $("unresolvedbox").hidden = !list.length;
  $("unresolvedcount").textContent = `(${list.length}건)`;
  box.textContent = "";
  for (const u of list) {
    const row = document.createElement("div"); row.className = "ov";
    const go = document.createElement("button"); go.textContent = `쪽 ${u.page + 1}`;
    const inBook = book.pages.some(x => x.index === u.page);
    go.disabled = !inBook;
    go.onclick = () => { gotoIndex(u.page); if (u.block_id && book.blocks.some(b => b.id === u.block_id)) { select(u.block_id, true); drawBoxes(); } };
    const what = document.createElement("span"); what.textContent = u.problem;
    row.append(go, what);
    box.append(row);
  }
}
function gotoIndex(p) { const i = book.pages.findIndex(x => x.index === p); if (i >= 0) { setDrawing(false); showPage(i); } }
function renderPageFlags() {
  const p = currentPage(), mine = (book.flags || []).filter(f => f.page === p.index);
  $("pageflags").textContent = mine.map(f => `${FLAG_LABEL[f.rule] || f.rule}: ${f.message}`).join(" / ");
  $("stage").querySelectorAll(".flagbox").forEach(n => n.remove());
  for (const f of mine) if (f.bbox) regionBox(f.bbox, "region flagbox", FLAG_LABEL[f.rule] || "");
}
function renderOverrides() {
  const box = $("ovs"); box.textContent = "";
  if (!book.overrides.length) { box.textContent = "아직 없음"; return; }
  for (const ov of book.overrides) {
    const row = document.createElement("div"); row.className = "ov";
    const what = document.createElement("span");
    what.textContent = `${ACTION_LABEL[ov.action] || ov.action} `;
    const target = document.createElement("code");
    target.textContent = ov.block_id || (ov.action === "set_region" ? `쪽 ${ov.page_index + 1} ${REGION_LABEL[ov.region_kind]}` : `쪽 ${ov.page_index + 1}`);
    const held = (book.held || []).find(h => h.override_id === ov.id);
    const mark = document.createElement("span"); mark.className = "flag";
    if (held) { mark.textContent = "보류: 블록이 달라져 적용하지 않음"; mark.title = held.reason; }
    const undo = document.createElement("button"); undo.textContent = "되돌리기";
    undo.onclick = async () => { try { await api(`/api/overrides/${ov.id}/delete`, {}); await load(true); } catch (e) { showError(e); } };
    row.append(what, target, mark, undo);
    box.append(row);
  }
}
async function correct(entry) {
  showError("");
  try { await api("/api/overrides", entry); await load(true); } catch (e) { showError(e); }
}
function renderStatus(s) {
  const label = {idle:"", running:"다시 만드는 중…", done:`다시 만들었음 (종료 코드 ${s.exit_code})`, failed:`실패: ${s.message}`};
  $("status").textContent = label[s.state] ?? s.state;
  $("rebuild").disabled = s.state === "running";
}
async function rebuild() {
  showError("");
  try {
    renderStatus(await api("/api/rebuild", {}));
    while (true) {
      await new Promise(r => setTimeout(r, 1500));
      const s = await api("/api/status"); renderStatus(s);
      if (s.state !== "running") { if (s.state === "done") await load(true); break; }
    }
  } catch (e) { showError(e); }
}
$("prev").onclick = () => { setDrawing(false); showPage(pageIdx - 1); };
$("next").onclick = () => { setDrawing(false); showPage(pageIdx + 1); };
$("draw").onclick = () => setDrawing(!drawing);
$("stage").addEventListener("mousedown", startDrag);
window.addEventListener("mousemove", moveDrag);
window.addEventListener("mouseup", endDrag);
$("regionsave").onclick = saveRegion;
$("flags").onchange = () => { if ($("flags").value !== "") gotoIndex(Number($("flags").value)); };
$("flagnext").onclick = () => { const cur = currentPage().index, nxt = flagPages().find(p => p > cur); if (nxt !== undefined) gotoIndex(nxt); };
$("regioncancel").onclick = () => setDrawing(false);
$("pageno").onchange = () => gotoIndex(Number($("pageno").value) - 1);
$("rebuild").onclick = rebuild;
$("reparse").onclick = () => correct({action:"reparse_page", page_index:currentPage().index, engine:"docling"});
window.onresize = drawBoxes;
load(false).catch(showError);
</script>
</body>
</html>
"""
