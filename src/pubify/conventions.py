"""How a book is set: what the converter measures before it applies its rules (ADR-113).

A rule that is safe in one book is a guess in another: "code with no rule under it runs
on to the next page" holds where every listing stands between two rules and says
nothing where none does. So the conventions of the book are counted first, over the
whole book, and the rules that depend on one ask for it.

Each convention is a small record: ``value`` (what the rules use), ``source``
("measured", or "given" when ``<book folder>.conventions.json`` sets it) and the counts
it was decided from. The file beside the book folder holds only what a person (or, later,
a model that looked at sample pages) decided otherwise, e.g.::

    {"listing_rules": "framed"}

The records of a conversion are in its QA report under ``conventions``.

What counting leaves open (``mixed``, or too few listings to count) a model can settle
from pictures of sample pages (``probe``, ADR-114). It picks one of the values declared
here and nothing else; its answer goes to the same file, under ``decided_by`` who said
so and on what pages, and a value a person wrote there is never replaced.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

LISTING_RULES = ("framed", "open", "mixed", "unknown")
MIN_LISTINGS = 10      # fewer listings than this show no habit
FRAMED_SHARE = 0.6     # of the listings begun or ended in the book, the share under or over a rule
OPEN_SHARE = 0.1
LISTING_BOXES = ("boxed", "unknown")
MIN_BOX_ENDS = 5       # boxes begun and boxes ended inside a page, to know the room a box leaves
FAR_ROOM = (3.0, 30.0)  # a box runs on past its text: this many times the usual room, and at least this many points
LISTING_BADGES = ("badged", "none", "unknown")
BADGE_REPEATS = 5      # listings that begin with the same lone word, for the word to be a badge
BADGED_SHARE = 0.3     # of the book's listings, the share that begins with a badge
BADGE_SIZE = 0.1        # a badge is set this much smaller or larger than the code under it, at least
BADGE_OPENS_CODE = 0.5  # of the listings a word heads, the share whose next line is set deeper: the word is code
ALLOWED = {"listing_rules": LISTING_RULES, "listing_boxes": LISTING_BOXES, "listing_badges": LISTING_BADGES}
DECIDED_BY = "decided_by"  # in the file: who set each value (a model's answers; a person's have no entry)
UNDECIDED = ("mixed", "unknown")
SAMPLE_PAGES = 8
# what a model is asked, per convention: the question and what each value it may answer means
QUESTIONS = {
    "listing_rules": {
        "question": "이 책은 바탕색이나 테두리 상자에 담기지 않은 코드 목록(예제 코드, 명령과 출력)을 어떻게 싣는가? 상자에 담긴 목록은 세지 않는다. 표본 쪽의 코드 목록마다 바로 위와 바로 아래에 가로선이 있는지 본다.",
        "options": {
            "framed": "코드 목록은 위아래 가로선 사이에 실린다(제목 아래에 여는 선, 끝에 닫는 선). 본문 속 한두 줄짜리 명령만 선이 없는 것은 여기에 든다.",
            "open": "코드 목록에 가로선을 쓰지 않는다(바탕색 상자나 들여쓰기만으로 구분한다).",
            "mixed": "가로선 사이에 실린 목록과 선이 없는 목록이 둘 다 흔하다.",
        },
    },
}


class ConventionsError(ValueError):
    """The conventions file of a book cannot be used."""


def given_path(out_dir: Path) -> Path:
    """Where a person's decisions for the book in ``out_dir`` are kept."""
    out_dir = Path(out_dir)
    return out_dir.with_name(out_dir.name + ".conventions.json")


def load_given(out_dir: Path) -> dict:
    path = given_path(out_dir)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConventionsError(f"{path}: not JSON ({exc})") from exc
    if not isinstance(doc, dict):
        raise ConventionsError(f"{path}: an object of convention names and values is expected")
    who = doc.pop(DECIDED_BY, {})
    if not isinstance(who, dict) or any(name not in doc for name in who):
        raise ConventionsError(f"{path}: {DECIDED_BY} names the conventions of this file that a model decided")
    for name, value in doc.items():
        if name not in ALLOWED:
            raise ConventionsError(f"{path}: unknown convention {name!r} (known: {', '.join(ALLOWED)})")
        if value not in ALLOWED[name]:
            raise ConventionsError(f"{path}: {name} must be one of {', '.join(ALLOWED[name])}")
    return doc


def _ruled(block: dict, side: str) -> bool:
    from pubify.engines.native import listing_ruled

    return listing_ruled(block, side)


def _listing_rules(ir: dict) -> dict:
    """Does the book set its listings between rules? Counted on the code blocks as read,
    before any are joined: a block is the start of a listing, its end, both or (a part
    cut off by page ends on both sides) neither."""
    from pubify.engines.native import listing_box

    # What holds a listing decides which habit it belongs to (ADR-115): one in a drawn
    # box is held by the box, and a book that sets its commands between rules and its
    # listings in tinted boxes has two habits, not a mixed one. The habit of rules is
    # counted on the listings outside boxes.
    every = [b for b in ir["blocks"] if b["kind"] == "code"]
    titled = {b["content"].get("target_block_id") for b in ir["blocks"] if b["kind"] == "caption"}
    boxed = [b for b in every if listing_box(b) is not None]
    code = [b for b in every if listing_box(b) is None]
    over = sum(1 for b in code if _ruled(b, "over"))
    under = sum(1 for b in code if _ruled(b, "under"))
    either = sum(1 for b in code if _ruled(b, "over") or _ruled(b, "under"))
    counts = {"listings": len(code), "rule_over": over, "rule_under": under, "rule_over_or_under": either,
              "in_a_box": len(boxed), "in_a_box_titled": sum(1 for b in boxed if b["id"] in titled),
              "titled": sum(1 for b in code if b["id"] in titled),
              "titled_rule_over_or_under": sum(1 for b in code if b["id"] in titled and (_ruled(b, "over") or _ruled(b, "under")))}
    if len(code) < MIN_LISTINGS:
        value = "unknown"
    else:
        share = either / len(code)
        value = "framed" if share >= FRAMED_SHARE else "open" if share <= OPEN_SHARE else "mixed"
    return {"value": value, "source": "measured", "counts": counts}


def _listing_boxes(ir: dict) -> dict:
    """The room a listing's box leaves over its first line and under its last, where the
    box begins and ends inside a page (something stands before it, or after it, on that
    page). A box drawn for the whole listing and cut by the page end leaves far more
    (ADR-115)."""
    import statistics

    from pubify.engines.native import listing_box

    blocks = [b for b in ir["blocks"] if b["kind"] not in ("page_artifact", "footnote")]
    over, under, boxed = [], [], 0
    for i, b in enumerate(blocks):
        box = listing_box(b) if b["kind"] == "code" else None
        if box is None:
            continue
        boxed += 1
        page = b["source_spans"][0]["page_index"]
        if i > 0 and blocks[i - 1]["source_spans"][-1]["page_index"] == page:
            over.append(box[0])
        if i + 1 < len(blocks) and blocks[i + 1]["source_spans"][0]["page_index"] == page:
            under.append(box[1])
    counts = {"listings": boxed, "begun_inside_a_page": len(over), "ended_inside_a_page": len(under)}
    if boxed < MIN_LISTINGS or min(len(over), len(under)) < MIN_BOX_ENDS:
        return {"value": "unknown", "source": "measured", "counts": counts}
    counts.update(room_over=round(statistics.median(over), 1), room_under=round(statistics.median(under), 1))
    return {"value": "boxed", "source": "measured", "counts": counts}


_BADGE = re.compile(r"[A-Za-z][A-Za-z+#.]{0,14}")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _listing_badges(ir: dict) -> dict:
    """Does the book head its listings with a badge that names the language ("Kotlin"
    in a small tag over the first line)? The text layer gives the badge as the first
    line of the code. Counted: a lone word that opens many listings of two lines or
    more, where such words open a good share of the book's listings (ADR-116).

    A lone word that opens many listings may also be the code itself ("SELECT" over its
    columns, "BEGIN" over a transaction), and lifting it would take a line out of the
    code. Three counts tell such a word from a badge (ADR-117): the word is set in the
    type size of the code under it (where the block says how it is set, ``layout``),
    the line under it is set deeper than the word (the word opens a statement that the
    line continues), or the word is written in the code elsewhere more often than it
    stands as a label."""
    from collections import Counter

    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    heads, deeper, labels, sized, same_size = Counter(), Counter(), Counter(), Counter(), Counter()
    for b in code:
        lines = b["content"]["logical_text"].split("\n")[:-1]
        for i, ln in enumerate(lines):
            word = ln.strip()
            under = next((x for x in lines[i + 1:] if x.strip()), None)
            if not _BADGE.fullmatch(word) or under is None:
                continue
            # where a badge stands: the first line, or after an empty line and right over a line of code
            if i and (lines[i - 1].strip() or not lines[i + 1].strip()):
                continue
            labels[word] += 1
            if i == 0:
                heads[word] += 1
                deeper[word] += _indent(under) > _indent(ln)
                size = (b["content"].get("layout") or {}).get("first_line_size")
                if size is not None:
                    sized[word] += 1
                    same_size[word] += abs(size - 1) < BADGE_SIZE
    often = sorted(w for w, n in heads.items() if n >= BADGE_REPEATS)
    written = Counter()
    if often:
        tokens = re.compile(r"(?<![\w+#.])(?:" + "|".join(re.escape(w) for w in often) + r")(?![\w+#.])")
        for b in code:
            written.update(tokens.findall(b["content"]["logical_text"]))
    refused = {w: {"heads": heads[w], "line_under_set_deeper": deeper[w], "elsewhere_in_code": written[w] - labels[w],
                   **({"set_in_the_size_of_the_code": same_size[w]} if sized[w] else {})} for w in often
               if deeper[w] > BADGE_OPENS_CODE * heads[w] or written[w] - labels[w] > labels[w] or same_size[w] > BADGE_OPENS_CODE * sized[w]}
    words = [w for w in often if w not in refused]
    badged = sum(heads[w] for w in words)
    rec = {"value": "unknown", "source": "measured", "counts": {"listings": len(code), "begin_with_a_badge": badged}}
    if len(code) >= MIN_LISTINGS:
        rec["value"] = "badged" if badged >= BADGED_SHARE * len(code) else "none"
    if rec["value"] == "badged":
        rec["words"] = words
    if refused:
        rec["not_badges"] = refused
    return rec


def badge_words(records: dict) -> list[str]:
    """The badges of a book that heads its listings with one, else nothing."""
    rec = records.get("listing_badges") or {}
    return rec.get("words", []) if rec.get("value") == "badged" else []


def far_room(records: dict) -> tuple[float, float] | None:
    """From how much room over and under its text a box counts as running on past the
    page, or None when the book's boxes do not tell."""
    rec = records.get("listing_boxes") or {}
    counts = rec.get("counts", {})
    if rec.get("value") != "boxed" or "room_over" not in counts:
        return None
    return max(FAR_ROOM[0] * counts["room_over"], FAR_ROOM[1]), max(FAR_ROOM[0] * counts["room_under"], FAR_ROOM[1])


def measure(ir: dict, given: dict | None = None) -> dict:
    """The book's conventions. ``given`` values replace the measured ones; the counts and
    the measured value stay beside them."""
    out = {"listing_rules": _listing_rules(ir), "listing_boxes": _listing_boxes(ir), "listing_badges": _listing_badges(ir)}
    for name, value in (given or {}).items():
        rec = out[name]
        if value != rec["value"]:
            rec["measured"] = rec["value"]
        rec.update(value=value, source="given")
    return out


# --------------------------------------------------------------------- asking a model


def undecided(records: dict) -> list[str]:
    """The conventions counting left open: mixed, or (with listings in the book) too few to count."""
    out = []
    for name, rec in records.items():
        if rec.get("source") == "given" or name not in QUESTIONS:
            continue
        counts = rec.get("counts", {})
        # a handful of listings outside boxes beside a book of boxed ones is no habit to ask about
        if rec["value"] == "mixed" or (rec["value"] == "unknown" and counts.get("listings", 0) > 0 and not counts.get("in_a_box")):
            out.append(name)
    return out


def sample_pages(ir: dict, n: int = SAMPLE_PAGES) -> list[int]:
    """Pages to show for the listing conventions: spread over the book, each with a
    listing of some length that begins and ends on it (a listing whole, with whatever
    stands over and under it)."""
    by_page: dict[int, int] = {}
    for b in ir["blocks"]:
        pages = {s["page_index"] for s in b["source_spans"]}
        if b["kind"] == "code" and len(pages) == 1 and b["content"].get("line_count", 0) >= 3:
            p = next(iter(pages))
            by_page[p] = max(by_page.get(p, 0), b["content"]["line_count"])
    pool = sorted(by_page)
    if len(pool) <= n:
        return pool
    return sorted({pool[round(k * (len(pool) - 1) / (n - 1))] for k in range(n)})


def bundle(book: Path, pdf: Path, out: Path, names: list[str]) -> dict:
    """What the model looks at: pictures of the sample pages and ``questions.json``."""
    import pypdfium2 as pdfium

    ir = json.loads((Path(book) / "content.json").read_text(encoding="utf-8"))["ir"]
    records = json.loads((Path(book) / "qa-report.json").read_text(encoding="utf-8")).get("conventions") or {}
    pages = sample_pages(ir)
    out.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for p in pages:
            doc[p].render(scale=1.5).to_pil().convert("RGB").save(out / f"page_{p + 1:04d}.png")
    finally:
        doc.close()
    questions = {"pages": [{"page": p + 1, "image": f"page_{p + 1:04d}.png"} for p in pages],
                 "conventions": [{"name": name, **QUESTIONS[name], "counted": records.get(name, {}).get("counts", {}),
                                  "counted_value": records.get(name, {}).get("value")} for name in names]}
    (out / "questions.json").write_text(json.dumps(questions, ensure_ascii=False, indent=1), encoding="utf-8")
    return questions


def accept(answers: list, names: list[str], pages: list[int]) -> tuple[dict, list[dict]]:
    """The answers that can be used, ``{name: {"value", "evidence", "pages"}}``, and the
    refused ones with the reason. An answer names a convention that was asked, gives one
    of its declared values, and says on which of the shown pages it was seen."""
    ok: dict[str, dict] = {}
    refused = []
    for a in answers:
        name, value = (a.get("name"), a.get("value")) if isinstance(a, dict) else (None, None)
        seen = [p for p in (a.get("pages") or []) if isinstance(p, int)] if isinstance(a, dict) else []
        if name not in names:
            refused.append({"answer": a, "reason": "not a convention that was asked"})
        elif name in ok:
            refused.append({"answer": a, "reason": "answered twice"})
        elif value not in QUESTIONS[name]["options"]:
            refused.append({"answer": a, "reason": f"value must be one of {', '.join(QUESTIONS[name]['options'])}"})
        elif not seen or any(p not in pages for p in seen):
            refused.append({"answer": a, "reason": "pages must name the shown pages the answer was seen on"})
        else:
            ok[name] = {"value": value, "evidence": str(a.get("evidence") or "")[:400], "pages": seen}
    return ok, refused


def save_decisions(out_dir: Path, decided: dict, model: str) -> dict:
    """Write a model's answers beside the book. A value a person set (one with no
    ``decided_by`` entry) stays. Returns what was written, ``{name: value}``."""
    path = given_path(out_dir)
    doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    who = doc.setdefault(DECIDED_BY, {})
    written = {}
    for name, rec in decided.items():
        if name in doc and name not in who:
            continue  # a person's
        doc[name] = rec["value"]
        who[name] = {"by": "model", "model": model, "evidence": rec["evidence"], "pages": rec["pages"]}
        written[name] = rec["value"]
    if not who:
        del doc[DECIDED_BY]
    if written:
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return written


def prompt(bundle_dir: Path, answers: Path) -> str:
    return (Path(__file__).with_name("review") / "conventions.md").read_text(encoding="utf-8") + (
        f"\n\n## 이번 요청\n\n- 묶음 폴더: {bundle_dir}\n- 답을 쓸 경로: {answers}\n")


def probe(book: Path, pdf: Path, work: Path, ask_all: bool = False, model: str = "sonnet", run=None) -> dict:
    """Ask a model about the conventions counting left open (all of them with
    ``ask_all``), from pictures of sample pages, and keep its usable answers beside the
    book. Nothing is converted here: the next conversion of the book reads the file.

    Returns ``{"asked", "pages", "decided", "refused", "changed"}``; ``changed`` are the
    conventions whose value now differs from the one the book was built with."""
    import shutil

    from pubify.review import model as review_model

    book, work = Path(book), Path(work)
    records = json.loads((book / "qa-report.json").read_text(encoding="utf-8")).get("conventions") or {}
    names = [n for n in records if n in QUESTIONS] if ask_all else undecided(records)
    result = {"asked": names, "pages": [], "decided": {}, "refused": [], "changed": []}
    if not names:
        return result
    shutil.rmtree(work, ignore_errors=True)
    questions = bundle(book, pdf, work / "bundle", names)
    result["pages"] = [p["page"] for p in questions["pages"]]
    if not result["pages"]:
        return result  # no listing to show
    answers = work / "answers.json"
    doc = (run or review_model.run_reviewer)(work, work / "bundle", answers, model=model, prompt=prompt(work / "bundle", answers), key="answers")
    decided, result["refused"] = accept(doc.get("answers", []), names, result["pages"])
    result["decided"] = save_decisions(book, decided, model)
    result["changed"] = [n for n, v in result["decided"].items() if v != records[n]["value"]]
    return result
