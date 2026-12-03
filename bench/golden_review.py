"""Local review page for draft golden annotations (M0b REQ-02).

Puts each page render next to its golden items so a human can check them and
then set ``"verified": true`` / ``"reviewed_by"`` in ``tests/golden_private/<BOOK>.json``.
The page contains book content: it is written under ``output/`` (git-ignored)
and is meant to be opened locally only.

    uv run python -m bench.golden_review
"""
from __future__ import annotations

import base64
import html
import io
import json
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden_private"
OUT = ROOT / "output" / "golden_review"

CSS = """
body{font:14px/1.5 system-ui,sans-serif;margin:0;color:#1d1d1f;background:#f5f5f7}
header{padding:16px 24px;background:#fff;border-bottom:1px solid #ddd;position:sticky;top:0;z-index:2}
h1{font-size:18px;margin:0 0 4px} h2{font-size:16px;margin:24px 24px 8px}
.page{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;margin:0 24px 24px;background:#fff;border:1px solid #ddd;padding:12px}
.page img{width:100%;border:1px solid #eee}
pre{background:#f6f6f6;border:1px solid #e3e3e3;padding:8px;overflow:auto;white-space:pre;font:12px/1.45 ui-monospace,Consolas,monospace}
.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:9px;background:#eef;margin-right:4px}
.warn{background:#fff3cd}
ol{padding-left:20px;margin:4px 0}
"""


def _inline_image(path: Path) -> str:
    """Embed the render as a JPEG data URI so the page works from any viewer."""
    if not path.exists():
        return ""
    im = Image.open(path).convert("RGB")
    im.thumbnail((1000, 1400))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def code_block(c: dict) -> str:
    tags = []
    for k in ("image_only", "soft_wrap_lines", "continues_from_previous_page", "continues_to_next_page", "line_numbers_removed",
              "proportional_command_box", "pseudo_code", "program_output", "callout_marker", "diff_marker", "uncertain", "caption"):
        if c.get(k):
            cls = "tag warn" if k in ("uncertain", "callout_marker", "image_only") else "tag"
            val = c[k] if not isinstance(c[k], bool) else ""
            tags.append(f'<span class="{cls}">{html.escape(k)}{": " + html.escape(str(val)) if val else ""}</span>')
    visible = c["text"].replace(" ", "·")  # make spaces countable
    return f'<div>{"".join(tags)}<pre>{html.escape(visible)}</pre></div>'


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--golden-dir", type=Path, default=GOLDEN)
    ap.add_argument("--name", default="index.html")
    ns = ap.parse_args(argv)
    parts = [f"<!doctype html><meta charset='utf-8'><title>Golden review</title><style>{CSS}</style>",
             "<header><h1>Golden draft review (private)</h1>"
             "<div>Spaces in code are shown as ·. Check each item against the page; then edit "
             "<code>tests/golden_private/&lt;BOOK&gt;.json</code>: fix items, set <code>verified</code> and <code>reviewed_by</code>.</div></header>"]
    for gp in sorted(ns.golden_dir.glob("*.json")):
        if gp.name.endswith(".draft.json"):
            continue
        g = json.loads(gp.read_text(encoding="utf-8"))
        parts.append(f"<h2>{html.escape(g['book_id'])} — verified: {g['verified']}</h2>")
        for page, u in sorted(g["units"].items(), key=lambda kv: int(kv[0])):
            img = _inline_image(OUT / g["book_id"] / f"p{page}.png")
            items = [f"<b>page_index {page}</b>"]
            # Reading order: text anchors, code and figures interleaved as in the page.
            seq = u.get("sequence") or ([f"a{i}" for i in range(len(u["anchors"]))] + [f"c{i}" for i in range(len(u["code"]))] + [f"f{i}" for i in range(len(u["figures"]))])
            flow = []
            for n, tok in enumerate(seq, 1):
                kind, idx = tok[0], int(tok[1:])
                if kind == "a":
                    body = f'<span class="tag">text</span>{html.escape(u["anchors"][idx])}'
                elif kind == "c":
                    body = f'<span class="tag">code {idx}</span>' + code_block(u["code"][idx])
                else:
                    f = u["figures"][idx]
                    extra = " ".join(f'<span class="tag">{html.escape(k)}</span>' for k in ("caption_in_image", "full_page") if f.get(k))
                    body = f'<span class="tag warn">figure {idx} ({html.escape(f["origin"])})</span>{html.escape(str(f.get("caption")))} {extra}'
                flow.append(f"<li>{body}</li>")
            items.append("<div>reading order:<ol>" + "".join(flow) + "</ol></div>")
            for t in u["tables"]:
                items.append("<table border=1>" + "".join("<tr>" + "".join(f"<td>{html.escape(x)}</td>" for x in r) + "</tr>" for r in t["rows"]) + "</table>")
            for n in u.get("notes", []):
                items.append(f'<div class="tag warn">{html.escape(n)}</div>')
            parts.append(f'<div class="page"><img src="{img}"><div>{"".join(items)}</div></div>')
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / ns.name).write_text("".join(parts), encoding="utf-8")
    print(OUT / ns.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
