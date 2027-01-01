#!/usr/bin/env python3
"""Read a PDF or find-and-replace text in it.

Usage:
  pdf_edit.py read  input.pdf                      # print text, page by page
  pdf_edit.py replace input.pdf -o out.pdf -r "old=>new" -r "foo=>bar"
  pdf_edit.py replace input.pdf -o out.pdf -m replacements.txt
  pdf_edit.py replace input.pdf -o out.pdf         # prompts for pairs interactively

replacements.txt: one pair per line, `old => new`. Blank lines and lines
starting with # are ignored.

How it works: each match is erased (redaction, keeping images/vector art)
and the new text is written at the same baseline with the closest standard
font (sans/serif/mono, bold/italic), same size and colour. If the new text is
wider than the old, the font size is shrunk so it fits the original width.
"""
import argparse
import sys

import pymupdf

SEP = "=>"


def parse_pair(s):
    if SEP not in s:
        sys.exit(f"Bad pair {s!r}: expected 'old{SEP}new'")
    old, new = s.split(SEP, 1)
    old, new = old.strip(), new.strip()
    if not old:
        sys.exit(f"Bad pair {s!r}: search text is empty")
    return old, new


def load_pairs(args):
    pairs = [parse_pair(r) for r in args.replace or []]
    if args.map:
        with open(args.map, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    pairs.append(parse_pair(line))
    if not pairs:
        print("Enter replacements (blank 'Find' to finish):")
        while True:
            old = input("  Find: ").strip()
            if not old:
                break
            new = input("  Replace with: ").strip()
            pairs.append((old, new))
    if not pairs:
        sys.exit("No replacements given.")
    # Longest first so "New York City" wins over "New York".
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


def base14_font(span):
    flags, name = span["flags"], span["font"].lower()
    bold = bool(flags & 16) or "bold" in name
    italic = bool(flags & 2) or "italic" in name or "oblique" in name
    if flags & 8 or "mono" in name or "courier" in name:
        family = ("cour", "cobo", "coit", "cobi")
    # The PDF "serif" flag is often wrong, so only trust the font name.
    elif any(k in name for k in ("times", "roman", "georgia", "garamond")) or (
        "serif" in name and "sans" not in name
    ):
        family = ("tiro", "tibo", "tiit", "tibi")
    else:
        family = ("helv", "hebo", "heit", "hebi")
    return family[bold + 2 * italic]


def embedded_font(doc, page, span_font, cache):
    """Return the embedded font file for a span's font name, or None."""
    for xref, _, _, basefont, _, _ in page.get_fonts():
        if basefont.split("+", 1)[-1] != span_font:
            continue
        if xref not in cache:
            _, ext, _, buf = doc.extract_font(xref)
            cache[xref] = buf if ext != "n/a" and buf else None
        if cache[xref]:
            return xref, cache[xref]
    return None, None


def pick_font(doc, page, span, text, cache):
    """Prefer the PDF's own font if it has every glyph needed; else a base-14 lookalike."""
    xref, buf = embedded_font(doc, page, span["font"], cache)
    if buf:
        try:
            f = pymupdf.Font(fontbuffer=buf)
            if all(c == " " or f.has_glyph(ord(c)) for c in text):
                return f"EmbF{xref}", buf
        except Exception:
            pass
    return base14_font(span), None


def room_right(page, words, rect):
    """x-coordinate where free space to the right of `rect` on its line ends."""
    gap = rect.height * 0.3  # roughly one space
    limit = page.rect.x1 - 18  # page margin
    for w in words:
        overlap = min(w.y1, rect.y1) - max(w.y0, rect.y0)
        if overlap > 0.5 * rect.height and w.x0 >= rect.x1 - 0.5 and not (w & rect).get_area() > 0.5 * w.get_area():
            limit = min(limit, w.x0 - gap)
    return limit


def span_for(page_spans, rect):
    best, best_area = None, 0
    for s in page_spans:
        inter = pymupdf.Rect(s["bbox"]) & rect
        if not inter.is_empty and inter.get_area() > best_area:
            best, best_area = s, inter.get_area()
    return best


def cmd_read(args):
    with pymupdf.open(args.input) as doc:
        for i, page in enumerate(doc, 1):
            print(f"===== Page {i} =====")
            print(page.get_text())


def replace_in_doc(doc, pairs, ignore_case=False, allow_overflow=False):
    """Apply (old, new) pairs to an open document in place. Returns {old: count}."""
    pairs = sorted(pairs, key=lambda p: len(p[0]), reverse=True)
    counts = {old: 0 for old, _ in pairs}
    font_cache = {}

    for page in doc:
        spans = [
            s
            for b in page.get_text("dict")["blocks"]
            for l in b.get("lines", [])
            for s in l["spans"]
        ]
        words = [pymupdf.Rect(w[:4]) for w in page.get_text("words")]
        jobs, taken = [], []
        for old, new in pairs:
            for rect in page.search_for(old):
                # search_for is case-insensitive; enforce exact case unless -i.
                if not ignore_case and old not in page.get_textbox(rect + (-1, -1, 1, 1)):
                    continue
                if any(rect.intersects(t) for t in taken):
                    continue  # already covered by a longer match
                span = span_for(spans, rect)
                if span is None:
                    continue
                taken.append(rect)
                jobs.append((rect, new, span, room_right(page, words, rect)))
                counts[old] += 1

        if not jobs:
            continue
        inserted = set()
        for rect, *_ in jobs:
            # Inset a little so neighbouring spaces are not removed (that shifts later text).
            page.add_redact_annot(rect + (0.5, 0.5, -0.5, -0.5), fill=False)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        )
        for rect, new, span, limit in jobs:
            if not new:
                continue
            font, buf = pick_font(doc, page, span, new, font_cache)
            if buf is not None and font not in inserted:
                page.insert_font(fontname=font, fontbuffer=buf)
                inserted.add(font)
            size = span["size"]
            if buf is not None:
                width = pymupdf.Font(fontbuffer=buf).text_length(new, fontsize=size)
            else:
                width = pymupdf.get_text_length(new, fontname=font, fontsize=size)
            # Keep the original size; only shrink if the text would run into
            # the next word on the same line (or off the page).
            room = max(limit - rect.x0, rect.width)
            if not allow_overflow and width > room > 0:
                size *= room / width
            c = span["color"]
            color = ((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255)
            page.insert_text(
                (rect.x0, span["origin"][1]), new,
                fontname=font, fontsize=size, color=color,
            )

    return counts


def cmd_replace(args):
    pairs = load_pairs(args)
    with pymupdf.open(args.input) as doc:
        counts = replace_in_doc(doc, pairs, args.ignore_case, args.allow_overflow)
        doc.save(args.output, garbage=3, deflate=True)

    print(f"Saved {args.output}")
    for old, new in sorted(pairs):
        print(f"  {counts[old]:>4}x  {old!r} -> {new!r}")
    missing = [o for o, n in counts.items() if n == 0]
    if missing:
        print(f"Not found: {', '.join(map(repr, missing))}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("read", help="print the PDF's text")
    r.add_argument("input")
    r.set_defaults(func=cmd_read)

    e = sub.add_parser("replace", help="find and replace text")
    e.add_argument("input")
    e.add_argument("-o", "--output", help="output PDF (default: <input>_edited.pdf)")
    e.add_argument("-r", "--replace", action="append", metavar="'OLD=>NEW'", help="repeatable")
    e.add_argument("-m", "--map", help="file with one 'old => new' per line")
    e.add_argument("-i", "--ignore-case", action="store_true")
    e.add_argument("--allow-overflow", action="store_true",
                   help="keep original font size even if new text is wider")
    e.set_defaults(func=cmd_replace)

    args = p.parse_args()
    if args.cmd == "replace" and not args.output:
        args.output = args.input.rsplit(".", 1)[0] + "_edited.pdf"
    args.func(args)


if __name__ == "__main__":
    main()
