#!/usr/bin/env python3
"""Strip non-English nt:title elements from a Eurostat table_of_contents.xml.

Usage:
    uv run python tools/filter_toc_titles_en.py <input.xml> [output.xml]

If output.xml is omitted, the input file is overwritten in place.
"""

import argparse
import sys
import xml.etree.ElementTree as ET

NT_NS = "urn:eu.europa.ec.eurostat.navtree"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
TITLE_TAG = f"{{{NT_NS}}}title"


def strip_non_english_titles(root: ET.Element) -> int:
    removed = 0
    for parent in root.iter():
        titles_to_drop = [
            child
            for child in parent
            if child.tag == TITLE_TAG and child.get("language") != "en"
        ]
        for title in titles_to_drop:
            parent.remove(title)
            removed += 1
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="path to the source table_of_contents.xml")
    parser.add_argument(
        "output",
        nargs="?",
        help="path to write the filtered XML to (defaults to overwriting input)",
    )
    args = parser.parse_args()

    output_path = args.output or args.input

    ET.register_namespace("nt", NT_NS)
    ET.register_namespace("xsi", XSI_NS)

    tree = ET.parse(args.input)
    root = tree.getroot()

    removed = strip_non_english_titles(root)

    tree.write(output_path, encoding="UTF-8", xml_declaration=True)
    print(f"Removed {removed} non-English title elements.", file=sys.stderr)
    print(f"Wrote filtered TOC to {output_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
