"""Style profiles (FR-022): how the EPUB shows images, code and body text.

A profile is presentation only. ``default`` reproduces the output from before profiles
existed; ``compact`` trades image detail for smaller files. A JSON file
(``schemas/style-profile.schema.json``) names a built-in base and overrides any of its
settings. Values are numbers and enums written into the CSS, never CSS text.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from pubify import schemas

BUILTIN: dict[str, dict] = {
    "default": {
        "images": {"dpi": 200, "jpeg_quality": 85, "max_photo_side": 1800},
        "code": {"wrap": True, "font_size_em": 0.82},
        "body": {"font_size_em": None, "line_height": 1.6, "paragraph_spacing_em": 0.4},
    },
    "compact": {
        "images": {"dpi": 150, "jpeg_quality": 72, "max_photo_side": 1200},
        "code": {"wrap": True, "font_size_em": 0.82},
        "body": {"font_size_em": None, "line_height": 1.6, "paragraph_spacing_em": 0.4},
    },
}


class ProfileError(Exception):
    pass


@dataclass(frozen=True)
class Profile:
    name: str
    settings: dict

    @property
    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.settings, sort_keys=True).encode("utf-8")).hexdigest()

    @property
    def dpi(self) -> int:
        return self.settings["images"]["dpi"]

    @property
    def jpeg_quality(self) -> int:
        return self.settings["images"]["jpeg_quality"]

    @property
    def max_photo_side(self) -> int:
        return self.settings["images"]["max_photo_side"]

    def record(self) -> dict:
        """What the QA report keeps: the name and a hash of the settings."""
        return {"name": self.name, "sha256": self.sha256}


DEFAULT = Profile("default", BUILTIN["default"])


def load(spec: str | Path | None) -> Profile:
    """A built-in name, a path to a profile JSON file, or None for ``default``."""
    if spec is None or str(spec) == "default":
        return DEFAULT
    if str(spec) in BUILTIN:
        return Profile(str(spec), copy.deepcopy(BUILTIN[str(spec)]))
    path = Path(spec)
    if not path.exists():
        raise ProfileError(f"no built-in profile or file named {spec!r} (built-ins: {', '.join(BUILTIN)})")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ProfileError(f"{path.name} is not JSON: {exc}") from exc
    problems = schemas.errors("style-profile", doc)
    if problems:
        raise ProfileError(f"{path.name}: " + "; ".join(problems[:3]))
    settings = copy.deepcopy(BUILTIN[doc.get("base", "default")])
    for group in ("images", "code", "body"):
        settings[group].update(doc.get(group, {}))
    return Profile(doc.get("name") or path.stem, settings)


def css(profile: Profile = DEFAULT) -> str:
    """The EPUB style sheet for a profile. ``default`` gave the style sheet used before
    profiles existed (ADR-024); code lines as blocks with a hanging indent came after
    (ADR-027)."""
    s = profile.settings
    body = s["body"]
    code = s["code"]
    body_rule = f"line-height: {_num(body['line_height'])}; margin: 0 0.4em; overflow-wrap: anywhere;"
    if body.get("font_size_em") is not None:
        body_rule = f"font-size: {_num(body['font_size_em'])}em; " + body_rule
    if code["wrap"]:
        flow = "white-space: pre-wrap; overflow-wrap: anywhere;"
    else:
        flow = "white-space: pre; overflow-x: auto;"
    return (
        f"body {{ {body_rule} }}\n"
        "h2 { font-size: 1.25em; margin: 1.2em 0 0.5em; }\n"
        f"p {{ margin: {_num(body['paragraph_spacing_em'])}em 0; }}\n"
        f"pre.code {{ font-family: monospace; font-size: {_num(code['font_size_em'])}em; line-height: 1.45; {flow}\n"
        "           background: #f4f4f4; border: 1px solid #ddd; padding: 0.5em; break-inside: avoid; page-break-inside: avoid; }\n"
        + _REST
        + _INDENTS
    )


# one rule per leading-space count: a wrapped code line continues two cells inside its
# own indentation (hanging indent, ADR-027); lines indented further share the last class
_INDENTS = "".join(f"pre.code span.i{n} {{ padding-left: {n + 2}ch; text-indent: -{n + 2}ch; }}\n" for n in range(41))


def _num(v: float) -> str:
    return f"{v:g}"


_REST = """\
pre.code code { font-family: inherit; }
pre.code span.cl { display: block; }
pre.code.long { break-inside: auto; page-break-inside: auto; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
pre.code.long span.cl { break-inside: avoid; page-break-inside: avoid; }
/* a listing starts under its title, and neither one line of it nor its last line stands alone on a page (ADR-111) */
p.code-caption { break-after: avoid; page-break-after: avoid; }
pre.code.long span.cl:nth-child(-n+3) { break-after: avoid; page-break-after: avoid; }
pre.code.long span.cl:nth-last-child(-n+3) { break-before: avoid; page-break-before: avoid; }
pre.code span.hl { background-color: rgba(64, 128, 255, 0.28); }
p.code-caption, figcaption, caption { font-size: 0.85em; color: #444; }
/* callout marks: at the right of their line, not part of the code (ADR-110) */
pre.code span.cl[data-co] { position: relative; padding-right: 1.6em; }
pre.code span.cl[data-co]::after { content: attr(data-co); position: absolute; right: 0; top: 0; font-family: sans-serif; text-indent: 0; }
/* the badge over a listing that names its language (ADR-116) */
pre.code[data-lang]::before { content: attr(data-lang); display: block; font-family: sans-serif; font-size: 0.8em; color: #555; text-indent: 0; margin-bottom: 0.3em; }
li.numbered { list-style: none; }
li.sub1 { margin-left: 1.4em; list-style-type: circle; }
li.sub2 { margin-left: 2.8em; list-style-type: square; }
figure { margin: 0.8em 0; break-inside: avoid; page-break-inside: avoid; text-align: center; }
figure img { max-width: 100%; height: auto; }
figure.panels img { vertical-align: top; }
@media (max-width: 40em) { figure.panels img { display: block; width: auto !important; margin: 0 auto 0.6em; } }
table { border-collapse: collapse; margin: 0.6em 0; font-size: 0.9em; }
th, td { border: 1px solid #999; padding: 0.2em 0.4em; vertical-align: top; }
p.footnote { font-size: 0.8em; }
aside.footnote { font-size: 0.8em; margin: 0.5em 0; }
aside.footnote p { margin: 0; }
a.noteref { vertical-align: super; font-size: 0.7em; line-height: 0; text-decoration: none; }
a.note-back { text-decoration: none; }
p.indent { margin-left: 1.6em; }
div.table-scroll { overflow-x: auto; max-width: 100%; }
dl.row-card { border: 1px solid #ccc; padding: 0.3em 0.5em; margin: 0.4em 0; break-inside: avoid; page-break-inside: avoid; }
dl.row-card dt { font-weight: bold; font-size: 0.85em; color: #444; }
dl.row-card dd { margin: 0 0 0.3em 0.8em; }
ul.printed-toc { list-style: none; padding: 0; margin: 0.4em 0; text-align: left; }
li.toc-entry { margin: 0.3em 0; text-align: left; text-indent: 0; }
li.toc-entry.lv0 { font-weight: bold; margin-top: 0.7em; }
li.toc-entry.lv1 { padding-left: 1.2em; }
li.toc-entry.lv2 { padding-left: 2.4em; }
li.toc-entry.lv3 { padding-left: 3.6em; }
li.toc-entry a { text-decoration: none; }
span.toc-page { color: #777; font-size: 0.85em; margin-left: 0.6em; white-space: nowrap; }
figure.cover { break-after: page; page-break-after: always; }  /* the cover has its page to itself (ADR-109) */
figure.cover img { max-height: 95vh; }
figure.page img { max-height: 95vh; }  /* a title page shown as the page itself (ADR-123) */
/* a leaf of the front matter (half title, title page, dedication) has its page to itself (ADR-120) */
/* text the book sets in a drawn box (a note, a warning): told from the text around it (ADR-122) */
aside.boxed { margin: 0.9em 0; padding: 0.5em 0.8em; background: #f0f0f0; border-left: 0.25em solid #9a9a9a;
              -webkit-box-decoration-break: clone; box-decoration-break: clone; }
aside.boxed > p { orphans: 2; widows: 2; }
aside.boxed > :first-child { margin-top: 0; }
aside.boxed > :last-child { margin-bottom: 0; }
/* a printed table of contents has its pages to itself, its title with the entries (ADR-122, ADR-128) */
div.toc-pages { break-before: page; page-break-before: always; break-after: page; page-break-after: always; }
div.leaf { break-before: page; page-break-before: always; break-after: page; page-break-after: always; }
"""
