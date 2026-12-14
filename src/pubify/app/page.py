"""The converter app's page: plain HTML, CSS and JavaScript (no external resources).

__TOKEN__ and __LIBRARY__ are filled in by the server. Every text from the server is
put in with textContent, never as HTML.
"""

PAGE_HTML = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pubify</title>
<style>
  :root { --line:#d0d4da; --ink:#1d2329; --muted:#5d6670; --accent:#1f6feb; --warn:#9a4d00; --bad:#b42318; --ok:#1a7f37; --bg:#f6f7f9; }
  * { box-sizing:border-box; }
  body { margin:0; font:15px/1.55 system-ui, "Malgun Gothic", "Apple SD Gothic Neo", sans-serif; color:var(--ink); background:var(--bg); }
  header { padding:18px 24px 6px; max-width:880px; margin:0 auto; }
  header h1 { font-size:20px; margin:0; }
  header p { margin:2px 0 0; color:var(--muted); font-size:13px; }
  main { max-width:880px; margin:0 auto; padding:8px 24px 40px; display:flex; flex-direction:column; gap:14px; }
  #drop { border:2px dashed var(--line); border-radius:10px; background:#fff; padding:28px 20px; text-align:center; }
  #drop.over { border-color:var(--accent); background:#eef4ff; }
  #drop strong { display:block; font-size:16px; margin-bottom:6px; }
  .opts { display:flex; gap:18px; justify-content:center; flex-wrap:wrap; margin-top:14px; color:var(--muted); font-size:13px; }
  button, select { font:inherit; }
  button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:5px 12px; cursor:pointer; }
  button.primary, a.primary { background:var(--accent); border:1px solid var(--accent); color:#fff; border-radius:6px; padding:5px 12px; text-decoration:none; }
  button:disabled { opacity:.5; cursor:default; }
  a.button { border:1px solid var(--line); background:#fff; border-radius:6px; padding:5px 12px; color:inherit; text-decoration:none; }
  #notice { color:var(--warn); font-size:13px; }
  .book { background:#fff; border:1px solid var(--line); border-radius:10px; padding:12px 14px; display:flex; flex-direction:column; gap:6px; }
  .book .top { display:flex; gap:10px; align-items:baseline; justify-content:space-between; flex-wrap:wrap; }
  .book .name { font-weight:600; word-break:break-all; }
  .book .state { font-size:13px; color:var(--muted); }
  .book .state.ok { color:var(--ok); } .book .state.bad { color:var(--bad); } .book .state.warn { color:var(--warn); }
  .book .actions { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .book .detail { font-size:13px; color:var(--muted); }
  dialog { border:1px solid #d5dae1; border-radius:10px; padding:20px 22px; max-width:520px; width:calc(100% - 48px); }
  dialog::backdrop { background:rgba(20,24,32,.35); }
  dialog h2 { margin:0 0 2px; font-size:17px; }
  dialog [hidden] { display:none !important; } dialog .detail { font-size:13px; color:var(--muted); } dialog p.detail { margin:14px 0 4px; }
  dialog .row { display:flex; gap:6px; align-items:center; margin-top:12px; font-size:14px; flex-wrap:wrap; }
  dialog .sub { margin-left:24px; } dialog .row.sub { margin-top:6px; }
  dialog #ai-count { width:64px; } dialog #ai-list { flex:1; min-width:140px; }
  dialog .bad { color:var(--bad); min-height:18px; } dialog .actions { display:flex; gap:8px; justify-content:flex-end; margin-top:8px; }
  .actions a.log { font-size:13px; color:var(--muted); align-self:center; }
  .actions button.remove { margin-left:auto; color:var(--bad); }
  .bar { height:4px; background:#e6e9ee; border-radius:2px; overflow:hidden; }
  .bar div { height:100%; width:30%; background:var(--accent); animation:slide 1.4s infinite ease-in-out; }
  @keyframes slide { 0% { margin-left:-30%; } 100% { margin-left:100%; } }
  #empty { color:var(--muted); text-align:center; font-size:14px; }
</style>
</head>
<body>
<header>
  <h1>Pubify</h1>
  <p>PDF 책을 휴대폰에서 읽기 좋은 EPUB으로 바꿉니다. 'AI 검수'를 시작하지 않는 한 파일은 이 PC 밖으로 나가지 않습니다. 보관 폴더: <span id="lib">__LIBRARY__</span></p>
</header>
<main>
  <div id="drop">
    <strong>PDF를 여기에 끌어다 놓으세요</strong>
    <span>또는</span> <button id="pick" class="primary">파일 고르기</button>
    <input id="file" type="file" accept="application/pdf,.pdf" multiple hidden>
    <div class="opts">
      <label>모양 <select id="profile"><option value="default">기본</option><option value="compact">작은 파일(그림 축소)</option></select></label>
      <label id="tables-opt" hidden><input id="tables" type="checkbox" checked> 어려운 표는 Docling으로 읽기</label>
      <label id="ocr-opt" hidden title="글자 층이 없거나 깨진 쪽을 이 PC에서 글자 인식으로 읽습니다. 쪽당 몇 초가 걸리고 오자가 생길 수 있습니다.">스캔한 쪽 읽기
        <select id="ocr"><option value="">안 함</option><option value="ko">한국어</option><option value="ja">일본어</option><option value="en">영어</option></select></label>
    </div>
  </div>
  <div id="notice"></div>
  <div id="books"></div>
  <div id="empty" hidden>아직 변환한 책이 없습니다.</div>
</main>
<dialog id="ai">
  <form method="dialog">
    <h2>AI 검수</h2>
    <div id="ai-name" class="detail"></div>
    <label class="row"><input type="radio" name="ai-mode" value="auto" checked> <span>살펴볼 만한 쪽을 자동으로 고르기</span>
      <input id="ai-count" type="number" min="4" max="60" value="12"> <span>쪽</span></label>
    <label class="row"><input type="radio" name="ai-mode" value="list"> <span>쪽 번호로 정하기</span>
      <input id="ai-list" type="text" placeholder="33, 365-369"></label>
    <div class="detail sub">PDF 쪽 번호를 쉼표와 범위로 적습니다. 한 번에 60쪽까지입니다.</div>
    <label class="row"><input type="radio" name="ai-mode" value="whole"> <span>책 전체</span> <span id="ai-whole" class="detail"></span></label>
    <div class="detail sub">60쪽씩 끊어 차례로 봅니다. 한 묶음이 끝날 때마다 교정이 책에 들어가고, 멈추면 거기서부터 이어서 할 수 있습니다. 쪽 수에 비례해 오래 걸리고 Claude Code 사용량도 그만큼 듭니다.</div>
    <label id="ai-restart-row" class="row sub" hidden><input id="ai-restart" type="checkbox"> <span>이미 본 쪽도 처음부터 다시 보기</span></label>
    <p class="detail">고른 쪽의 원본 그림과 변환 화면이 이 PC의 Claude Code를 거쳐 Claude 모델로 전송됩니다. 모델이 찾은 구조 교정은 이 책에 바로 적용되고, 넣은 교정은 한 번 더 확인합니다. 12쪽에 몇 분에서 십여 분이 걸립니다.</p>
    <div id="ai-error" class="detail bad"></div>
    <div class="actions"><button value="cancel">취소</button><button id="ai-start" value="start" class="primary">검수 시작</button></div>
  </form>
</dialog>
<script>
const TOKEN = "__TOKEN__";
let state = null, timer = null, now = Date.now() / 1000, shown = "";

function el(tag, attrs = {}, text) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}
async function post(url, body) {
  const r = await fetch(url, {method: "POST", headers: {"X-App-Token": TOKEN, "Content-Type": "application/json"}, body: JSON.stringify(body || {})});
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}
function options() {
  const tables = document.getElementById("tables-opt").hidden ? "native" : (document.getElementById("tables").checked ? "hybrid" : "native");
  const ocr = document.getElementById("ocr-opt").hidden ? "" : document.getElementById("ocr").value;
  return {profile: document.getElementById("profile").value, tables, ocr};
}
function bar(part) {
  const b = el("div", {class: "bar"}), fill = el("div");
  if (part !== undefined) { fill.style.animation = "none"; fill.style.width = Math.round(100 * Math.min(1, part)) + "%"; }
  b.append(fill); return b;
}
const STAGES = {preflight: "PDF 살피는 중", native: "글자와 그림 읽는 중", tables: "표 읽는 중", structure: "문단과 구조 다듬는 중",
  preserve: "원본과 대조하는 중", render: "책 화면 만드는 중", write: "EPUB 쓰는 중", epubcheck: "EPUB 표준 검사 중", roundtrip: "결과 확인 중"};
const UNITS = {native: "쪽", tables: "쪽", render: "장"};
function stageText(b) {
  if (!b.stage) return "";
  const unit = UNITS[b.stage] || "";
  const count = b.total && b.done != null ? ` ${b.done}/${b.total}${unit}` : b.total ? ` ${b.total}${unit}` : "";
  return `${STAGES[b.stage] || b.stage}${count} · `;
}
function askReview(b) {
  // which pages the model reviews: some picked here, some named, or the whole book (ADR-103)
  const d = document.getElementById("ai"), w = b.whole_review, total = b.page_count || 0;
  const left = w && !w.complete ? w.total - w.done : total;
  document.getElementById("ai-name").textContent = `${b.name}${total ? " · " + total + "쪽" : ""}`;
  document.getElementById("ai-whole").textContent = w && !w.complete && w.done
    ? `이어서: 남은 ${left}쪽, ${Math.ceil(left / 60)}묶음 (${w.done}/${w.total}쪽은 이미 봄)`
    : total ? `${total}쪽, ${Math.ceil(total / 60)}묶음` : "";
  document.getElementById("ai-restart-row").hidden = !(w && !w.complete && w.done);
  document.getElementById("ai-restart").checked = false;
  document.getElementById("ai-error").textContent = "";
  for (const id of ["ai-count", "ai-list"]) document.getElementById(id).onfocus = () => {
    d.querySelector(`input[value=${id === "ai-count" ? "auto" : "list"}]`).checked = true; };
  return new Promise(resolve => {
    const start = document.getElementById("ai-start");
    start.onclick = ev => {
      const mode = d.querySelector("input[name=ai-mode]:checked").value;
      const count = +document.getElementById("ai-count").value, list = document.getElementById("ai-list").value.trim();
      let body = null, bad = "";
      if (mode === "auto") { if (Number.isInteger(count) && count >= 4 && count <= 60) body = {pages: count}; else bad = "쪽 수는 4에서 60 사이로 적어 주세요."; }
      else if (mode === "list") { if (/^\s*\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*\s*$/.test(list)) body = {page_list: list}; else bad = "쪽 번호는 33, 365-369 처럼 적어 주세요."; }
      else body = {whole: true, restart: document.getElementById("ai-restart").checked};
      if (!body) { ev.preventDefault(); document.getElementById("ai-error").textContent = bad; return; }
      d.dataset.body = JSON.stringify(body);
    };
    d.onclose = () => resolve(d.returnValue === "start" ? JSON.parse(d.dataset.body) : null);
    d.returnValue = "";
    d.showModal();
  });
}
function logLink(b) { const a = el("a", {href: `/api/books/${b.id}/log`, target: "_blank", rel: "noopener", class: "log"}, "로그"); return a; }
function mb(n) { return (n / 1048576).toFixed(n < 10485760 ? 1 : 0) + " MB"; }
function clock(s) { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }

function upload(file) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", "/api/upload");
    x.setRequestHeader("X-App-Token", TOKEN);
    x.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    x.upload.onprogress = e => { if (e.lengthComputable) notice(`${file.name} 올리는 중 ${Math.round(100 * e.loaded / e.total)}%`); };
    x.onload = () => { const d = JSON.parse(x.responseText || "{}"); x.status === 200 ? resolve(d.id) : reject(new Error(d.error || x.statusText)); };
    x.onerror = () => reject(new Error("업로드가 끊겼습니다"));
    x.send(file);
  });
}
function notice(text) { document.getElementById("notice").textContent = text || ""; }

async function addFiles(files) {
  for (const f of files) {
    if (!/\.pdf$/i.test(f.name)) { notice(`${f.name}: PDF가 아닙니다`); continue; }
    try {
      const id = await upload(f);
      await post(`/api/books/${id}/convert`, options());
      notice("");
    } catch (e) { notice(`${f.name}: ${e.message}`); }
    await refresh();
  }
}

function render() {
  const box = document.getElementById("books");
  box.replaceChildren();
  document.getElementById("empty").hidden = state.books.length > 0;
  const docling = state.tools.find(t => t.tool === "Docling");
  document.getElementById("tables-opt").hidden = !(docling && docling.found);
  document.getElementById("ocr-opt").hidden = !(state.ocr && state.ocr.available);
  const epubcheck = state.tools.find(t => t.tool === "EPUBCheck");
  if (epubcheck && !epubcheck.found && !document.getElementById("notice").textContent)
    notice("EPUBCheck가 없어 EPUB 표준 검사는 건너뜁니다. 변환은 됩니다. (명령줄에서 pubify doctor로 설치 방법 확인)");
  for (const b of state.books) box.append(card(b));
}

function card(b) {
  const c = el("div", {class: "book"});
  const top = el("div", {class: "top"});
  top.append(el("span", {class: "name"}, b.name));
  const st = el("span", {class: "state"});
  top.append(st);
  c.append(top);
  const actions = el("div", {class: "actions"});
  const again = (label, extra) => {
    const btn = el("button", {}, label);
    btn.onclick = async () => { btn.disabled = true; try { await post(`/api/books/${b.id}/convert`, Object.assign(options(), extra || {})); } catch (e) { notice(e.message); } refresh(); };
    return btn;
  };
  const stop = (label, ask) => {
    const btn = el("button", {}, label);
    btn.onclick = async () => {
      if (ask && !confirm(ask)) return;
      btn.disabled = true;
      try { await post(`/api/books/${b.id}/cancel`); } catch (e) { notice(e.message); }
      refresh();
    };
    return btn;
  };
  if (b.state === "queued") {
    // a job that waits has not begun: no moving bar, no clock
    st.textContent = b.kind === "review" ? "AI 검수 · 앞의 검수가 끝나기를 기다리는 중" : "차례를 기다리는 중";
    actions.append(stop("취소"));
  }
  else if (b.state === "running") {
    const pages = b.page_count ? `${b.page_count}쪽 · ` : "";
    st.dataset.started = b.started || now;
    const phase = {bundle: "비교 화면 만드는 중", model: "모델이 원본과 대조하는 중", apply: "교정을 넣어 다시 만드는 중", recheck: "넣은 교정을 다시 확인하는 중"}[b.phase] || "준비 중";
    const whole = b.whole ? `책 전체 ${b.whole.part}/${b.whole.parts}묶음(${b.whole.done}/${b.whole.total}쪽 완료) · ` : "";
    st.dataset.prefix = b.kind === "review" ? `AI 검수 · ${whole}${phase} · ${pages}` : `변환 중 · ${stageText(b)}${b.stage ? "" : pages}`;
    if (b.cancelling) st.dataset.prefix = "AI 검수 · 멈추는 중 · ";
    st.textContent = st.dataset.prefix + clock(now - st.dataset.started);
    c.append(b.kind !== "review" && b.total && b.done != null ? bar(b.done / b.total) : bar());
    if (b.kind === "review" && !b.cancelling) {
      actions.append(stop("검수 취소", b.options && b.options.whole
        ? "책 전체 검수를 멈출까요? 끝난 묶음의 교정은 책에 남고, 나중에 이어서 할 수 있습니다."
        : b.phase === "recheck" || b.phase === "apply"
        ? "교정은 이미 책에 들어가 있습니다. 취소하면 넣은 교정을 다시 확인하는 단계만 건너뜁니다. 취소할까요?"
        : "AI 검수를 취소할까요? 책은 검수 전 그대로 남습니다."));
    }
  } else if (b.state === "done") {
    const verdict = {PASS: ["EPUB 표준 검사 통과", "ok"], FAIL: ["EPUB 표준 검사 실패", "bad"], NOT_RUN: ["표준 검사 안 함", "warn"]}[b.conformance] || [b.conformance, ""];
    st.textContent = b.check_failed ? "변환됨 · 검사 실패가 있습니다" : `변환됨 · ${verdict[0]}`;
    st.className = "state " + (b.check_failed ? "bad" : verdict[1]);
    if (b.epub) actions.append(el("a", {class: "primary", href: `/api/books/${b.id}/epub`}, `EPUB 받기 (${mb(b.epub_size)})`));
    if (b.epub) actions.append(el("a", {class: "button", href: `/read/${b.id}`, target: "_blank", rel: "noopener"}, "원본과 나란히 보기"));
    const review = el("button", {title: "원본 쪽 위에 읽어 낸 블록을 겹쳐 보고 고칩니다"}, "블록 교정");
    review.onclick = async () => { try { const r = await post(`/api/books/${b.id}/review`); window.open(r.url, "_blank"); } catch (e) { notice(e.message); } };
    actions.append(review, again("다시 변환"));
    const claude = state.tools.find(t => t.tool === "Claude Code");
    if (claude && claude.found) {
      const ai = el("button", {}, "AI 검수");
      ai.onclick = async () => {
        const body = await askReview(b);
        if (body === null) return;
        ai.disabled = true;
        try { await post(`/api/books/${b.id}/model-review`, body); } catch (e) { notice(e.message); }
        refresh();
      };
      actions.append(ai);
    }
    if (b.model_review) {
      const m = b.model_review;
      const rest = m.unresolved ? ` · 고치지 못한 문제 ${m.unresolved}건 (블록 교정에서 확인)` : "";
      c.append(el("div", {class: "detail"}, `AI 검수: ${m.pages ? m.pages + "쪽을 보고 " : ""}교정 ${m.accepted}건 적용${m.rejected ? ` · ${m.rejected}건 거절` : ""}${m.withdrawn ? ` · 다시 확인해 ${m.withdrawn}건 되돌림` : ""}${rest}`));
    }
    if (b.whole_review) {
      const w = b.whole_review;
      const why = w.stopped === "cancelled" ? "취소함" : w.stopped ? `멈춤: ${w.stopped}` : "끝내지 못함";
      c.append(el("div", {class: "detail"}, w.complete ? `책 전체 검수를 마쳤습니다 (${w.total}쪽).`
        : `책 전체 검수: ${w.done}/${w.total}쪽까지 봄 · ${why} · 'AI 검수'에서 이어서 할 수 있습니다.`));
    }
    if (b.model_review_unchecked) c.append(el("div", {class: "detail"}, b.model_review_unchecked.includes("cancelled")
      ? "넣은 교정을 다시 확인하는 단계는 취소되어 건너뛰었습니다." : `넣은 교정을 다시 확인하지 못했습니다: ${b.model_review_unchecked}`));
    if (b.model_review_error === "cancelled") c.append(el("div", {class: "detail"}, "AI 검수를 취소했습니다. 책은 검수 전 그대로입니다."));
    else if (b.model_review_error) c.append(el("div", {class: "detail"}, `AI 검수를 마치지 못했습니다: ${b.model_review_error}`));
    if (b.corrections || b.corrections_held) {
      const held = b.corrections_held ? ` · ${b.corrections_held}건은 블록이 달라져 적용하지 않음 (블록 교정에서 확인)` : "";
      c.append(el("div", {class: "detail"}, `고친 곳 ${b.corrections}건 적용${held}`));
    }
    if (b.pages && b.pages.length) {
      const shown = b.pages.slice(0, 12).join(", ") + (b.pages.length > 12 ? ` 외 ${b.pages.length - 12}쪽` : "");
      c.append(el("div", {class: "detail"}, `원본과 대조해 볼 쪽: ${shown}`));
    }
  } else if (b.state === "kept") {
    st.textContent = "PDF로 읽기를 권합니다"; st.className = "state warn";
    c.append(el("div", {class: "detail"}, b.message || "그림이 쪽 배치의 중심인 책입니다."));
    actions.append(again("그래도 변환", {force: true}));
  } else if (b.state === "failed") {
    st.textContent = "변환 실패"; st.className = "state bad";
    if (b.message) c.append(el("div", {class: "detail"}, b.message));
    actions.append(again("다시 시도"));
  } else {
    st.textContent = "변환 전";
    actions.append(again("변환"));
  }
  if (b.log && b.kind !== "review") actions.append(logLink(b));
  if (b.state !== "queued" && b.state !== "running") {
    // the book leaves the library with all that was made of it (ADR-126)
    const del = el("button", {class: "remove", title: "이 책을 서재에서 지웁니다"}, "삭제");
    del.onclick = async () => {
      const made = b.state === "done" ? "변환한 EPUB, 블록 교정과 AI 검수로 고친 내용, " : "";
      if (!confirm(`'${b.name}'을(를) 서재에서 삭제할까요?\n\n${made}보관 폴더에 복사해 둔 PDF가 함께 지워지고 되돌릴 수 없습니다. 처음 올린 원래 PDF 파일은 그대로 남습니다.`)) return;
      del.disabled = true;
      try { const r = await post(`/api/books/${b.id}/remove`); if (r.left) notice(`일부 파일이 사용 중이라 남았습니다. 앱을 다시 시작하면 지워집니다 (${r.left}).`); } catch (e) { notice(e.message); }
      refresh();
    };
    actions.append(del);
  }
  if (actions.childElementCount) c.append(actions);
  return c;
}

async function refresh() {
  try {
    const r = await fetch("/api/state");
    state = await r.json();
    now = state.now || Date.now() / 1000;
    const key = JSON.stringify([state.books, state.tools]);
    if (key !== shown) { shown = key; render(); }  // a click is not lost to a redraw
    else for (const s of document.querySelectorAll("[data-started]")) s.textContent = s.dataset.prefix + clock(now - s.dataset.started);
  } catch (e) { notice("서버에 연결할 수 없습니다. pubify app을 다시 실행하세요."); }
  clearTimeout(timer);
  const busy = state && state.books.some(b => b.state === "queued" || b.state === "running");
  timer = setTimeout(refresh, busy ? 1000 : 5000);
}

const drop = document.getElementById("drop"), input = document.getElementById("file");
document.getElementById("pick").onclick = () => input.click();
input.onchange = () => { addFiles([...input.files]); input.value = ""; };
drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); addFiles([...e.dataTransfer.files]); });
refresh();
</script>
</body>
</html>
"""
