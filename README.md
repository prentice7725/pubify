# Pubify

Turn the PDF of a technical book into a **reflowable EPUB 3** that reads well on a phone, and know what the conversion lost.

Pubify runs on your own machine. It extracts the text layer of a PDF, rebuilds headings, paragraphs, lists, code, tables, figures, footnotes and the table of contents, and writes an EPUB 3 together with a QA report: what was checked, what passed, and which pages a person should look at.

> **Status: alpha.** It has been developed against about forty Korean, Japanese and English books, technical books first. Expect wrong guesses on layouts it has not seen. Bug reports with page descriptions are very welcome, see [Reporting problems](#reporting-problems).

한국어 안내: [docs/README.ko.md](docs/README.ko.md)

## What it does

- **Code stays code.** Monospaced listings become code blocks, line by line, with their indentation; long lines wrap inside their indent and copy out exactly as printed. A listing cut by a page break is joined when the page says so (the rules or the box around it, an open bracket at the page end); where it does not, the two parts stay apart and are marked for a review. Line numbers, callout marks and a language badge over a listing are taken out of the code and kept beside it.
- **It looks at how the book is set first.** Before the rules run, the converter counts the habits of the book: are listings set between rules, in tinted boxes, under a badge that names the language? A rule that is safe in one book is a guess in another, so the rules that depend on a habit ask for it. What was counted is in the QA report, and you can overrule it for one book in a small file beside it.
- **Tables, figures and formulas.** Ruled tables become HTML tables (Docling can be added for hard ones). Diagrams drawn as vectors and photos become images cut from the page. Formulas set on their own become images with alt text.
- **Footnotes are linked** to their references, both ways (EPUB 3 `noteref` / `footnote`).
- **Structure.** Chapters from the PDF bookmarks or, without them, from the printed table of contents; running heads and folios are dropped; paragraphs cut by a page break are joined.
- **Korean, Japanese and English** are all first-class, including raised glosses (`도커Docker`), hyphenation at line ends and fonts with private-use characters (a per-book character map can fix those).
- **QA you can read.** Every conversion runs EPUBCheck (when installed), a round trip from the book's content back to the EPUB, and a preservation check: text or graphics of the PDF that the book does not show, characters a code block was read with and does not show, running heads kept as text, contents links that land on the wrong page. A local review page shows each source page next to its blocks; corrections are saved as JSON and the book is rebuilt.

## Install

Python 3.12 or newer.

```sh
pip install git+https://github.com/<owner>/pubify
# or, with uv
uv tool install git+https://github.com/<owner>/pubify
```

Optional tools, found on the PATH or configured (see below):

| Tool | Used for | Without it |
|---|---|---|
| [EPUBCheck](https://github.com/w3c/epubcheck) (Java) | standard conformance check of the EPUB | the check is reported as NOT_RUN |
| [Docling](https://github.com/docling-project/docling) | harder tables, on candidate pages only | tables come from the native engine |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) (`pip install "pubify[ocr]"`) | reading scanned pages with `pubify convert --ocr ko` (or `ja`, `en`; also `convert-batch --ocr` and a choice in `pubify app`) | pages without a text layer stay pictures |
| [Pandoc](https://pandoc.org/) | the alternative `--writer pandoc` | use the default writer |

Tools are looked for in this order: an environment variable (`TECHBOOK_EPUBCHECK_JAR` or `TECHBOOK_EPUBCHECK`, `TECHBOOK_DOCLING`, `TECHBOOK_PANDOC`, `TECHBOOK_JAVA`), the file `~/.techbook/config.json` (`{"epubcheck_jar": "...", "docling": "...", "engines_dir": "..."}`), then the PATH. Details: [src/pubify/externals.py](src/pubify/externals.py).

## Use

The easiest way is the page in your browser:

```sh
pubify app
```

It opens a local page (127.0.0.1 only). Drop PDFs on it, follow the conversions and download the EPUBs; each book shows the pages worth comparing with the PDF and opens them side by side. "휴대폰 화면으로 보기" opens the EPUB in a phone-sized viewer that turns pages (screen size, text size, theme, contents, jump to a page of the PDF); it is a preview in a browser engine, not the reading app on your phone. Books are kept in `~/TechBook` (`--library` to change it). "삭제" removes a book from that folder with everything made of it (its copy of the PDF, the EPUB, the corrections); it cannot be undone.

From the command line:

```sh
pubify convert book.pdf
```

This writes `book.epub` in the current folder and its reports in `book.techbook/`: `qa-report.json` (what was checked and found), `content.json` (the book as blocks), `run-status.json` and `review/`. At the end it prints where the EPUB is, whether EPUBCheck passed, and the pages worth comparing with the PDF. `--out folder` puts everything in one folder instead. An existing `book.epub` that pubify did not make is never overwritten.

Pages are counted from 1, as a PDF viewer does: `--pages 1-20,35`. The exit code is `0` when the book was converted and no check failed, `3` when the input could not be read and `4` when a check failed. With `--strict`, a book that still needs a review or a test on a device exits `2`.

`pubify doctor` shows which optional tools were found and what each one adds.

```sh
pubify convert-batch books/ --out-dir out --resume   # many books; one failure does not stop the rest
pubify check book.techbook --pdf book.pdf             # the preservation check again
pubify review book.techbook --pdf book.pdf            # review and correct in the browser (127.0.0.1 only)
pubify conventions show book.techbook book.pdf        # how the book is set, as the converter counted it
pubify tier books/                                    # which books suit reflowing at all
pubify reader-check book.techbook                     # what does not fit a phone screen (needs Playwright, below)
```

`pubify reader-check` lays the book out in Chromium at phone widths and text sizes and lists tables and words that reach past the screen, boxes that scroll sideways, and broken images and links. With `--engine webkit` it uses WebKit, the engine family of Apple Books, and writes `reader-check.webkit.json` beside the Chromium report (install the browser once with `python -m playwright install webkit`, using the Python that has Playwright). It is a hint before you read the book on a device, not a replacement for that.

The habits `pubify conventions show` prints (`listing_rules`, `listing_boxes`, `listing_badges`) are also in `qa-report.json` under `conventions`, each with the counts behind it. To overrule one, write it in `book.techbook.conventions.json` beside the book's folder, for example `{"listing_badges": "none"}`, and convert again. `pubify conventions ask` shows a model pictures of sample pages for the habits counting left open and keeps its answers in the same file (it needs Claude Code, like the model review below).

`pubify app` converts two books at a time (`--jobs N`). Docling runs on the graphics card when its environment has a PyTorch built for it (install that yourself; more than twice as fast on books with many tables), and on the CPU otherwise or when `TECHBOOK_DOCLING_DEVICE=cpu` (or `docling_device` in the config) is set. The pages of a long book are read by several worker processes (`TECHBOOK_PAGE_JOBS` sets how many; 1 reads them in order). While it converts, `pubify convert` prints the stage it is in and the pages done (`--quiet` turns that off, `--log FILE` also writes it to a file); in `pubify app` the card of a book shows the same, and its "로그" link opens the log of the last conversion.

`pubify --help` and `pubify <command> --help` list every option: page ranges, style profiles (`--profile compact`), reviewer corrections (`--overrides`), title and author.

### Model review with Claude Code

A reviewer model can check the structure of a converted book. It is shown the pages most worth a look, or the pages you name (each source page next to the EPUB at phone width), and what it finds becomes corrections: a heading read as text, a split paragraph, a scattered diagram, a reading order across two columns. The text itself is not changed, with one exception: in a listing read by OCR the reviewer corrects misread characters against the page picture (in a test it set right eight of the nineteen listings that had one and touched none of the thirty-nine that were right; a listing it went over is still not a checked one). The book is rebuilt with the corrections, the corrected pages are shown to the model once more, and a correction that made the book differ from the source is taken back.

In `pubify app` a converted book has an "AI 검수" button; a review that runs can be cancelled there, and the book stays as it was unless the corrections are already in it. From the command line:

```sh
pubify model-review run book.techbook book.pdf                 # 12 pages picked for you
pubify model-review run book.techbook book.pdf --pages 33,365-369
pubify model-review run book.techbook book.pdf --all             # every page, 60 at a time; run it again to go on where it stopped
```

It needs [Claude Code](https://claude.com/claude-code) installed and signed in on this computer (`pubify doctor` shows whether it was found) and, for the phone screenshots, a Python with Playwright and Chromium named by `TECHBOOK_PLAYWRIGHT_PY`. The pictures of the reviewed pages go to the Claude model through your Claude Code; nothing else leaves your computer. Up to 60 pages go into one review, 15 to each run of the model.

## What it does not do (yet)

- Scanned PDFs are read only when you ask for it (`--ocr ko`), on your computer; RapidOCR fetches its models the first time. Expect mistakes: about one character in fifty and one space in fifteen on clean pages. A scan has no fonts and no drawn rules, so listings and tables are told by what the page picture shows (the signs of a program, rules and tinted boxes) and less surely than from a text layer: a table without rules, or a listing that is neither boxed nor full of program signs, comes out as paragraphs. Without `--ocr` a scanned page stays a picture. A page whose text layer holds the wrong characters (a broken font map) is treated the same way: a picture, or read with `--ocr`.
- DRM-protected PDFs.
- Books whose pages are mostly pictures or free layouts (magazines, picture books, many cookbooks). `pubify tier` suggests keeping those as PDF.

## Legal

Convert only files you have the right to use. The EPUB is for your own reading; converting a book does not give you the right to share it. Pubify does not send your files anywhere.

## Reporting problems

Please do not attach a book you do not own the rights to. Describe the page instead: the book's language and kind, the page number, what the PDF shows and what the EPUB shows, and the relevant lines of `qa-report.json` (`pubify check` prints the pages it flags). A screenshot of a few lines is fine where the publisher allows quoting.

## How it is built

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): engines, the intermediate representation (Book IR), QA and publishing.
- [docs/DECISIONS.md](docs/DECISIONS.md): every rule and why, with the pages that motivated it (books are named by code, such as `KO-GO`).
- [docs/RULES_AND_REVIEW.md](docs/RULES_AND_REVIEW.md): which defects the converter's rules fix and which are left to the model review, the habits of a book that are counted, and where each kind of change is recorded (in Korean).
- `schemas/`: the JSON Schemas of every file the tool reads or writes.

Development: `uv sync` then `uv run pytest -q`. Tests use only synthetic PDFs made by the test suite itself.

After changing a rule, compare your own books before and after: `uv run python -m pubify.tools.quickcheck snap before.json *.pdf`, change the code, `snap after.json`, then `diff before.json after.json`. It lists the pages whose blocks changed and counts what the rules did to the code (listings joined, left in doubt, badges lifted); it fails when more characters of code are read and not shown. Snapshots hold book text: keep them out of git.

## License

[Apache License 2.0](LICENSE). Copyright 2026 The Pubify authors.

Pubify calls Docling (MIT), EPUBCheck (BSD-3-Clause) and Pandoc (GPL) as separate programs when they are installed; it does not include them.
