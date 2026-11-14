#!/usr/bin/env python3
"""Strip non-English nt:title/nt:source/nt:unit/nt:shortDescription elements
from a Eurostat table_of_contents.xml.

Usage:
    uv run python tools/filter_toc_to_english.py <input.xml> [output.xml]

If output.xml is omitted, the input file is overwritten in place.
"""

import argparse
import sys
import xml.etree.ElementTree as ET

NT_NS = "urn:eu.europa.ec.eurostat.navtree"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
LOCALIZED_TAGS = {
    f"{{{NT_NS}}}{name}" for name in ("title", "source", "unit", "shortDescription")
}


def strip_non_english_elements(root: ET.Element) -> int:
    removed = 0
    for parent in root.iter():
        elements_to_drop = [
            child
            for child in parent
            if child.tag in LOCALIZED_TAGS and child.get("language") != "en"
        ]
        for element in elements_to_drop:
            parent.remove(element)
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

    removed = strip_non_english_elements(root)

    tree.write(output_path, encoding="UTF-8", xml_declaration=True)
    print(
        f"Removed {removed} non-English title/source/unit/shortDescription elements.",
        file=sys.stderr,
    )
    print(f"Wrote filtered TOC to {output_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
