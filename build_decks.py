#!/usr/bin/env python3
"""Turn every PDF in decks/ into slide images plus clickable-link data.

Output goes to generated/:
  generated/index.json            list of decks for the grid
  generated/<slug>/deck.json      slides and link areas for one deck
  generated/<slug>/slide-NN.webp  one image per page
  generated/<slug>/thumb.webp     small copy of the LAST page (the grid picture)

File names set the grid labels:
  "University of Toronto - BASc Engineering.pdf"
    -> school: University of Toronto, program: BASc Engineering
An optional order prefix is removed from the label: "02_" at the start.
Decks are listed in file-name order.
"""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DECKS_DIR = ROOT / "decks"
OUT_DIR = ROOT / "generated"

SLIDE_WIDTH = 1600   # pixels
THUMB_WIDTH = 640    # pixels
QUALITY = 85
BUILD_VERSION = "1"  # change to force every deck to rebuild


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "deck"


def parse_name(stem):
    """Split 'School - Program' from a file name."""
    clean = re.sub(r"^\d{1,3}_", "", stem).replace("_", " ").strip()
    parts = re.split(r"\s+[-\u2013\u2014]\s+", clean, maxsplit=1)
    school = parts[0].strip()
    program = parts[1].strip() if len(parts) > 1 else ""
    return school, program


def file_hash(path):
    h = hashlib.sha1()
    h.update(BUILD_VERSION.encode())
    h.update(path.read_bytes())
    return h.hexdigest()


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def clamp(value, low, high):
    return max(low, min(high, value))


def link_areas(page):
    """Return web/mail links on a page as percentages of the page size."""
    width, height = page.rect.width, page.rect.height
    areas = []
    for link in page.get_links():
        uri = link.get("uri")
        if link.get("kind") != fitz.LINK_URI or not uri:
            continue
        rect = fitz.Rect(link["from"]) * page.rotation_matrix
        rect.normalize()
        x0 = clamp(rect.x0, 0, width)
        y0 = clamp(rect.y0, 0, height)
        x1 = clamp(rect.x1, 0, width)
        y1 = clamp(rect.y1, 0, height)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        areas.append({
            "x": round(x0 / width * 100, 3),
            "y": round(y0 / height * 100, 3),
            "w": round((x1 - x0) / width * 100, 3),
            "h": round((y1 - y0) / height * 100, 3),
            "uri": uri,
        })
    return areas


def build_deck(pdf_path, slug, school, program, sha):
    dest = OUT_DIR / slug
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    doc = fitz.open(pdf_path)
    pages = []
    thumb_size = (0, 0)
    total_links = 0

    for number, page in enumerate(doc, start=1):
        zoom = SLIDE_WIDTH / page.rect.width
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, colorspace=fitz.csRGB)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

        name = f"slide-{number:02d}.webp"
        image.save(dest / name, "WEBP", quality=QUALITY, method=6)

        links = link_areas(page)
        total_links += len(links)
        pages.append({"image": name, "width": image.width, "height": image.height, "links": links})

        if number == len(doc):
            height = round(image.height * THUMB_WIDTH / image.width)
            thumb = image.resize((THUMB_WIDTH, height), Image.LANCZOS)
            thumb.save(dest / "thumb.webp", "WEBP", quality=QUALITY, method=6)
            thumb_size = thumb.size

    doc.close()

    deck = {
        "school": school,
        "program": program,
        "source_pdf": pdf_path.name,
        "source_sha1": sha,
        "pages": pages,
    }
    (dest / "deck.json").write_text(json.dumps(deck, ensure_ascii=False), encoding="utf-8")

    if total_links == 0:
        print(f"::warning::{pdf_path.name} has no clickable links. Check the PDF export keeps links.")
    print(f"Built {pdf_path.name}: {len(pages)} slides, {total_links} links")

    return {
        "slug": slug,
        "school": school,
        "program": program,
        "pages": len(pages),
        "links": total_links,
        "thumb": "thumb.webp",
        "width": thumb_size[0],
        "height": thumb_size[1],
    }


def main():
    DECKS_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(exist_ok=True)

    pdfs = sorted(
        (p for p in DECKS_DIR.iterdir() if p.suffix.lower() == ".pdf"),
        key=lambda p: p.name.lower(),
    )

    used = set()
    index = []

    for pdf in pdfs:
        school, program = parse_name(pdf.stem)
        base = slugify(f"{school} {program}")
        slug, n = base, 2
        while slug in used:
            slug = f"{base}-{n}"
            n += 1
        used.add(slug)

        sha = file_hash(pdf)
        existing = read_json(OUT_DIR / slug / "deck.json")
        thumb = OUT_DIR / slug / "thumb.webp"

        if existing and existing.get("source_sha1") == sha and thumb.exists():
            with Image.open(thumb) as t:
                width, height = t.size
            links = sum(len(p["links"]) for p in existing["pages"])
            print(f"Unchanged {pdf.name}")
            index.append({
                "slug": slug, "school": school, "program": program,
                "pages": len(existing["pages"]), "links": links,
                "thumb": "thumb.webp", "width": width, "height": height,
            })
            # keep label edits from a renamed file in sync
            existing["school"], existing["program"] = school, program
            (OUT_DIR / slug / "deck.json").write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
            continue

        try:
            index.append(build_deck(pdf, slug, school, program, sha))
        except Exception as error:  # keep going so one bad PDF does not block the rest
            print(f"::error::Could not build {pdf.name}: {error}")

    # remove output for decks whose PDF is gone
    for folder in OUT_DIR.iterdir():
        if folder.is_dir() and folder.name not in used:
            shutil.rmtree(folder)
            print(f"Removed {folder.name} (no matching PDF)")

    (OUT_DIR / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote generated/index.json with {len(index)} deck(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
