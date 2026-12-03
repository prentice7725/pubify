"""Inspect a publisher EPUB and optionally look up a converted excerpt's code blocks."""
import argparse
from collections import Counter
import json
from pathlib import Path
import posixpath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def inspect(path):
    counts = Counter()
    examples = []
    epub_type = "{http://www.idpf.org/2007/ops}type"
    with ZipFile(path) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        opf = container.find(".//{*}rootfile").attrib["full-path"]
        package = ET.fromstring(archive.read(opf))
        manifest = {item.attrib["id"]: item for item in package.findall("./{*}manifest/{*}item")}
        for ref in package.findall("./{*}spine/{*}itemref"):
            item = manifest[ref.attrib["idref"]]
            if item.get("media-type") != "application/xhtml+xml":
                continue
            href = unquote(urlsplit(item.attrib["href"]).path)
            name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), href))
            root = ET.fromstring(archive.read(name))
            counts["spine_xhtml"] += 1
            for node in root.iter():
                tag = node.tag.rsplit("}", 1)[-1]
                if tag in ("pre", "code", "figure", "figcaption", "img", "table", "p"):
                    counts[tag] += 1
                for term in node.get(epub_type, "").split():
                    if term in ("noteref", "footnote", "endnote"):
                        counts[term] += 1
                if tag == "pre":
                    examples.append("".join(node.itertext()).strip("\n"))
    return dict(counts), examples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--excerpt", type=Path, help="converted EPUB from selected PDF pages")
    args = parser.parse_args()
    counts, reference = inspect(args.reference)
    report = {"reference_spine": counts}
    if args.excerpt:
        observed, examples = inspect(args.excerpt)
        known = set(reference)
        report.update(excerpt_spine=observed, excerpt_pre_blocks=len(examples),
                      exact_pre_text_found_anywhere_in_reference=sum(text in known for text in examples))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
