"""Page score: how many random pages of converted books a reader would accept (ADR-129).

The converter's own checks say a file is well formed; they do not say a page reads
well. This draws pages at random, lays each source page beside the phone screen that
shows it (the review bundle of ``pubify model-review``), and has a grader who knows
nothing of the converter grade every page CLEAN, MINOR or MAJOR by ``pagescore.md``.
The score is the share of each grade. Two conversions of the same books are compared
blind: their pages are mixed under neutral names and the key is kept apart.

    python -m bench.pagescore sample BOOKS.tsv OUT N SEED     # BOOKS.tsv: label <tab> PDF <tab> converted folder
    python -m bench.pagescore pack OUT/blind NAME=SAMPLE_DIR...  # mix samples under neutral names; key.json beside
    python -m bench.pagescore tally KEY.json GRADES.json...    # grades: [{"item": "i007", "grade": "MAJOR", ...}]

``sample`` draws from books of 60 pages or more that were not read off scans, and the
same seed draws the same pages from another conversion of the same books.

A change to the converter moves few pages, and two graders do not grade one page alike:
on random pages the change drowns in that spread (ADR-131). So a change is measured on
the pages it changed, by one grader who sees both versions of a page side by side
without knowing which is which (``pagescore-pairs.md``, ADR-132):

    python -m bench.pagescore pairs BEFORE.tsv AFTER.tsv OUT N SEED   # pages whose book text differs; N of them shown both ways
    python -m bench.pagescore pack-pairs OUT/blind OUT                # iNNN_x_*, iNNN_y_*; which is which in OUT/blind-key.json
    python -m bench.pagescore tally-pairs KEY.json GRADES.json...     # [{"item": "i003", "x": "MAJOR", "y": "MINOR", "better": "y"}]
"""
from __future__ import annotations

import collections
import json
import random
import re
import shutil
import sys
import zipfile
from pathlib import Path

GRADES = ("CLEAN", "MINOR", "MAJOR")
FRONT, BACK, MIN_PAGES = 12, 4, 60  # pages left out at both ends; shorter books are not drawn from


def _books(tsv: Path) -> list[tuple[str, Path, Path]]:
    rows = [ln.split("\t") for ln in tsv.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [(r[0], Path(r[1]), Path(r[2])) for r in rows]


def draw(books: list[tuple[str, Path, Path]], n: int, seed: int) -> dict[str, list[int]]:
    """``n`` pages over the books that suit: label -> page indexes. Only the page counts
    decide the draw, so two conversions of the same books give the same pages."""
    pool = []
    for label, _pdf, out in books:
        q = out / "qa-report.json"
        if not q.exists():
            continue
        qa = json.loads(q.read_text(encoding="utf-8"))
        pages = len(qa["pages"])
        if pages >= MIN_PAGES and len(qa["coverage"].get("scan_like_pages", [])) <= pages / 2:
            pool.append((label, pages))
    rnd = random.Random(seed)
    picks: dict[str, set[int]] = {}
    for _ in range(n):
        label, pages = rnd.choice(pool)
        picks.setdefault(label, set()).add(rnd.randrange(FRONT, pages - BACK))
    return {label: sorted(p) for label, p in sorted(picks.items())}


def sample(tsv: Path, dst: Path, n: int, seed: int) -> dict:
    from pubify.review import model

    books = {label: (pdf, out) for label, pdf, out in _books(tsv)}
    picks = draw(_books(tsv), n, seed)
    done = {}
    for label, pages in picks.items():
        pdf, out = books[label]
        try:
            model.bundle(out, pdf, dst / label, pages=pages, with_hints=False)
            done[label] = pages
        except Exception as exc:  # noqa: BLE001 - one book that cannot be shown does not stop the sample
            done[label] = {"failed": repr(exc)[:200]}
        print(label, done[label], flush=True)
    (dst / "picks.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    return done


def pack(dst: Path, samples: dict[str, Path], seed: int = 0) -> dict:
    """Copy the pages of several samples to ``dst`` as i001, i002, ... in a shuffled
    order; ``key.json`` (beside ``dst``, not in it) says which is which."""
    items = []
    for name, folder in samples.items():
        picks = json.loads((folder / "picks.json").read_text(encoding="utf-8"))
        for label, pages in picks.items():
            pages = pages.get("pages") if isinstance(pages, dict) else pages
            if isinstance(pages, list):
                items += [(name, label, p) for p in pages]
    random.Random(seed).shuffle(items)
    dst.mkdir(parents=True, exist_ok=True)
    key = {}
    for k, (name, label, page) in enumerate(items, 1):
        item = f"i{k:03d}"
        src = samples[name] / label
        for kind in ("cmp", "pdf", "epub"):
            f = src / f"{kind}_{page}.png"
            if f.exists():
                shutil.copyfile(f, dst / f"{item}_{kind}.png")
        key[item] = {"sample": name, "book": label, "page": page}
    (dst.parent / f"{dst.name}-key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    return key


def tally(key: dict, grades: list[dict]) -> dict:
    """Per sample: how many pages of each grade, and the pages graded MAJOR."""
    out: dict[str, dict] = {}
    for g in grades:
        k = key.get(g["item"])
        if k is None or g.get("grade") not in GRADES:
            continue
        s = out.setdefault(k["sample"], {"pages": 0, **{x: 0 for x in GRADES}, "major": []})
        s["pages"] += 1
        s[g["grade"]] += 1
        if g["grade"] == "MAJOR":
            s["major"].append(f'{k["book"]}/{k["page"]}')
    for s in out.values():
        s["clean_or_minor_share"] = round((s["CLEAN"] + s["MINOR"]) / max(s["pages"], 1), 3)
    return out


_SOURCE_PAGE = re.compile(r'<[^<>]*data-source-page="(\d+)"[^<>]*>')


def page_texts(out: Path) -> dict[int, str]:
    """What the book of a converted folder writes for each source page: the markup from
    every element that names the page up to the next one that names a page."""
    epubs = sorted(out.glob("*.epub"))
    if not epubs:
        return {}
    pages: dict[int, list[str]] = {}
    with zipfile.ZipFile(epubs[0]) as z:
        for name in sorted(n for n in z.namelist() if n.endswith(".xhtml")):
            text = z.read(name).decode("utf-8")
            marks = list(_SOURCE_PAGE.finditer(text))
            for m, nxt in zip(marks, marks[1:] + [None]):
                pages.setdefault(int(m.group(1)), []).append(text[m.start():nxt.start() if nxt else len(text)])
    return {p: "".join(parts) for p, parts in pages.items()}


def changed(before: Path, after: Path) -> tuple[list[int], int]:
    """The source pages two conversions of a book write differently, and how many pages
    either of them writes."""
    a, b = page_texts(before), page_texts(after)
    return sorted(p for p in a.keys() | b.keys() if a.get(p) != b.get(p)), len(a.keys() | b.keys())


def pairs(before_tsv: Path, after_tsv: Path, dst: Path, n: int, seed: int) -> dict:
    """Draw ``n`` of the pages the two conversions write differently and show each both
    ways: ``dst/before/<label>`` and ``dst/after/<label>``. ``dst/pairs.json`` holds the
    pages drawn and, for the weight of the result, how many pages changed of how many."""
    from pubify.review import model

    old = {label: (pdf, out) for label, pdf, out in _books(before_tsv)}
    new = {label: (pdf, out) for label, pdf, out in _books(after_tsv)}
    pool, total, per_book = [], 0, {}
    for label in sorted(old.keys() & new.keys()):
        pages, count = changed(old[label][1], new[label][1])
        total += count
        if pages:
            per_book[label] = len(pages)
            pool += [(label, p) for p in pages]
    drawn = sorted(random.Random(seed).sample(pool, min(n, len(pool))))
    picks: dict[str, list[int]] = {}
    for label, p in drawn:
        picks.setdefault(label, []).append(p)
    failed = {}
    for side, books in (("before", old), ("after", new)):
        for label, pages in picks.items():
            pdf, out = books[label]
            try:
                model.bundle(out, pdf, dst / side / label, pages=pages, with_hints=False)
            except Exception as exc:  # noqa: BLE001 - one book that cannot be shown does not stop the rest
                failed[f"{side}/{label}"] = repr(exc)[:200]
            print(side, label, pages, flush=True)
    done = {"pages": picks, "changed_pages": len(pool), "all_pages": total, "changed_per_book": per_book, "failed": failed}
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "pairs.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    return done


def pack_pairs(dst: Path, src: Path, seed: int = 0) -> dict:
    """Copy each drawn page to ``dst`` twice, as iNNN_x_* and iNNN_y_*: which of the two
    is the later conversion is decided by a coin and written to the key beside ``dst``.
    A page that one side could not show is left out."""
    picks = json.loads((src / "pairs.json").read_text(encoding="utf-8"))["pages"]
    items = [(label, p) for label, pages in picks.items() for p in pages
             if all((src / side / label / f"cmp_{p}.png").exists() for side in ("before", "after"))]
    rnd = random.Random(seed)
    rnd.shuffle(items)
    dst.mkdir(parents=True, exist_ok=True)
    key = {}
    for k, (label, page) in enumerate(items, 1):
        item = f"i{k:03d}"
        sides = ["before", "after"]
        rnd.shuffle(sides)
        for letter, side in zip("xy", sides):
            for kind in ("cmp", "pdf", "epub"):
                f = src / side / label / f"{kind}_{page}.png"
                if f.exists():
                    shutil.copyfile(f, dst / f"{item}_{letter}_{kind}.png")
        key[item] = {"book": label, "page": page, "x": sides[0], "y": sides[1]}
    (dst.parent / f"{dst.name}-key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    return key


def tally_pairs(key: dict, grades: list[dict]) -> dict:
    """Of the pages a change moved: on how many the later conversion reads better, worse
    or the same, and how the grades of the two went."""
    out = {"pages": 0, "after_better": 0, "before_better": 0, "same": 0,
           "before": {g: 0 for g in GRADES}, "after": {g: 0 for g in GRADES}, "worse": []}
    for g in grades:
        k = key.get(g.get("item"))
        if k is None or g.get("x") not in GRADES or g.get("y") not in GRADES or g.get("better") not in ("x", "y", "same"):
            continue
        out["pages"] += 1
        out[k["x"]][g["x"]] += 1
        out[k["y"]][g["y"]] += 1
        if g["better"] == "same":
            out["same"] += 1
        elif k[g["better"]] == "after":
            out["after_better"] += 1
        else:
            out["before_better"] += 1
            out["worse"].append(f'{k["book"]}/{k["page"]}: {g.get("why", "")}'[:200])
    return out


def main(argv: list[str]) -> int:
    cmd = argv[0]
    if cmd == "sample":
        sample(Path(argv[1]), Path(argv[2]), int(argv[3]), int(argv[4]))
    elif cmd == "pack":
        key = pack(Path(argv[1]), {a.split("=", 1)[0]: Path(a.split("=", 1)[1]) for a in argv[2:]})
        print(len(key), "pages;", dict(collections.Counter(v["sample"] for v in key.values())))
    elif cmd == "tally":
        key = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        grades = [g for f in argv[2:] for g in json.loads(Path(f).read_text(encoding="utf-8"))]
        print(json.dumps(tally(key, grades), ensure_ascii=False, indent=1))
    elif cmd == "pairs":
        done = pairs(Path(argv[1]), Path(argv[2]), Path(argv[3]), int(argv[4]), int(argv[5]))
        print(done["changed_pages"], "of", done["all_pages"], "pages changed;", sum(map(len, done["pages"].values())), "drawn")
    elif cmd == "pack-pairs":
        print(len(pack_pairs(Path(argv[1]), Path(argv[2]))), "pairs")
    elif cmd == "tally-pairs":
        key = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        grades = [g for f in argv[2:] for g in json.loads(Path(f).read_text(encoding="utf-8"))]
        print(json.dumps(tally_pairs(key, grades), ensure_ascii=False, indent=1))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
