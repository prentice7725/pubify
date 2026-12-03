# TechBook Reflow

Turn the PDF of a technical book into a **reflowable EPUB 3** that reads well on a phone, and know what the conversion lost.

TechBook Reflow runs on your own machine. It extracts the text layer of a PDF, rebuilds headings, paragraphs, lists, code, tables, figures, footnotes and the table of contents, and writes an EPUB 3 together with a QA report: what was checked, what passed, and which pages a person should look at.

> **Status: alpha.** It has been developed against about twenty Korean, Japanese and English books, technical books first. Expect wrong guesses on layouts it has not seen. Bug reports with page descriptions are very welcome, see [Reporting problems](#reporting-problems).

한국어 안내: [docs/README.ko.md](docs/README.ko.md)

## What it does

- **Code stays code.** Monospaced listings become code blocks, line by line, with their indentation; long lines wrap inside their indent and copy out exactly as printed.
- **Tables, figures and formulas.** Ruled tables become HTML tables (Docling can be added for hard ones). Diagrams drawn as vectors and photos become images cut from the page. Formulas set on their own become images with alt text.
- **Footnotes are linked** to their references, both ways (EPUB 3 `noteref` / `footnote`).
- **Structure.** Chapters from the PDF bookmarks or, without them, from the printed table of contents; running heads and folios are dropped; paragraphs cut by a page break are joined.
- **Korean, Japanese and English** are all first-class, including raised glosses (`도커Docker`), hyphenation at line ends and fonts with private-use characters (a per-book character map can fix those).
- **QA you can read.** Every conversion runs EPUBCheck (when installed), a round trip from the book's content back to the EPUB, and a preservation check: text or graphics of the PDF that the book does not show, running heads kept as text, contents links that land on the wrong page. A local review page shows each source page next to its blocks; corrections are saved as JSON and the book is rebuilt.

## Install

Python 3.12 or newer.

```sh
pip install git+https://github.com/<owner>/techbook-reflow
# or, with uv
uv tool install git+https://github.com/<owner>/techbook-reflow
```

Optional tools, found on the PATH or configured (see below):

| Tool | Used for | Without it |
|---|---|---|
| [EPUBCheck](https://github.com/w3c/epubcheck) (Java) | standard conformance check of the EPUB | the check is reported as NOT_RUN |
| [Docling](https://github.com/docling-project/docling) | harder tables, on candidate pages only | tables come from the native engine |
| [Pandoc](https://pandoc.org/) | the alternative `--writer pandoc` | use the default writer |

Tools are looked for in this order: an environment variable (`TECHBOOK_EPUBCHECK_JAR` or `TECHBOOK_EPUBCHECK`, `TECHBOOK_DOCLING`, `TECHBOOK_PANDOC`, `TECHBOOK_JAVA`), the file `~/.techbook/config.json` (`{"epubcheck_jar": "...", "docling": "...", "engines_dir": "..."}`), then the PATH. Details: [src/techbook/externals.py](src/techbook/externals.py).

## Use

```sh
techbook convert book.pdf --out out/book
```

The output folder holds `<book>.epub`, `qa-report.json` (what was checked and found), `content.json` (the book as blocks), `run-status.json` and `review/`. The exit code says how it went: `0` verified, `2` converted but not verified on a device (the usual result), `3` the input could not be read, `4` a check failed.

```sh
techbook convert-batch books/ --out-dir out --resume   # many books; one failure does not stop the rest
techbook check out/book --pdf book.pdf                  # the preservation check again
techbook review out/book --pdf book.pdf                 # review and correct in the browser (127.0.0.1 only)
techbook tier books/                                    # which books suit reflowing at all
```

`techbook --help` and `techbook <command> --help` list every option: page ranges, style profiles (`--profile compact`), reviewer corrections (`--overrides`), title and author.

## What it does not do (yet)

- Scanned PDFs without a text layer (no OCR).
- DRM-protected PDFs.
- Books whose pages are mostly pictures or free layouts (magazines, picture books, many cookbooks). `techbook tier` suggests keeping those as PDF.

## Legal

Convert only files you have the right to use. The EPUB is for your own reading; converting a book does not give you the right to share it. TechBook Reflow does not send your files anywhere.

## Reporting problems

Please do not attach a book you do not own the rights to. Describe the page instead: the book's language and kind, the page number, what the PDF shows and what the EPUB shows, and the relevant lines of `qa-report.json` (`techbook check` prints the pages it flags). A screenshot of a few lines is fine where the publisher allows quoting.

## How it is built

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): engines, the intermediate representation (Book IR), QA and publishing.
- [docs/DECISIONS.md](docs/DECISIONS.md): every rule and why, with the pages that motivated it (books are named by code, such as `KO-GO`).
- `schemas/`: the JSON Schemas of every file the tool reads or writes.

Development: `uv sync` then `uv run pytest -q`. Tests use only synthetic PDFs made by the test suite itself.

## License

[Apache License 2.0](LICENSE). Copyright 2026 The TechBook Reflow authors.

TechBook Reflow calls Docling (MIT), EPUBCheck (BSD-3-Clause) and Pandoc (GPL) as separate programs when they are installed; it does not include them.
