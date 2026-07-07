#!/usr/bin/env python3
"""
Build script for THE HOME DUMBBELL BLUEPRINT.

Fully data-driven publishing pipeline:
  - Renders the Jinja2 book template from data/exercises.json + data/program.json
  - Auto-generates every exercise's QR code from its video URL (unless a manual
    override PNG is supplied in assets/qr/)
  - Falls back gracefully to placeholders if an illustration/QR asset is missing
  - Two-pass build: pass 1 discovers real page numbers from the PDF outline,
    pass 2 re-renders the Table of Contents with those exact numbers baked in

Usage:
    python3 scripts/build.py
"""
import json
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML
import qrcode
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
STYLES = ROOT / "styles"
DATA = ROOT / "data"
EXPORT = ROOT / "export"
EXPORT.mkdir(exist_ok=True)

ILLUSTRATIONS_DIR = ROOT / "assets" / "illustrations"
QR_MANUAL_DIR = ROOT / "assets" / "qr"
QR_GENERATED_DIR = ROOT / "assets" / "generated" / "qr"

# Bookmark label -> TOC entry order, used to build the page-number map after pass 1.
TOC_CHAPTER_LABELS = [
    "Welcome", "Blueprint Principles", "How to Use This Book", "Equipment",
    "Warm-Up", "Mobility", "Science of Muscle Growth", "Progressive Overload",
    "Nutrition", "Recovery", "Weekly Schedule", "The 12-Week Program",
    "Push Chapter", "Pull Chapter", "Leg Chapter", "Core Chapter", "Stretching",
    "Exercise Encyclopedia", "Workout Logs", "Progress Tracker",
    "Body Measurements", "Progress Photos", "FAQs", "Glossary", "Resources",
    "Final Notes",
]


def load_css(name):
    return (STYLES / name).read_text(encoding="utf-8")


def resolve_illustrations(exercises):
    """Verify manually-referenced illustration files actually exist; fall back
    to the AI-prompt placeholder otherwise so a bad filename never breaks the
    build."""
    for ex in exercises:
        img = ex["illustration"].get("image")
        if img and not (ILLUSTRATIONS_DIR / img).exists():
            print(f"  NOTE: illustration '{img}' for '{ex['id']}' not found on disk — using placeholder.")
            ex["illustration"]["image"] = None


def resolve_qr_codes(exercises):
    """Data-driven QR pipeline: a manually-supplied PNG in assets/qr/ always
    wins; otherwise generate the QR automatically from the video URL and cache
    it in assets/generated/qr/. Adding a new exercise never requires touching
    a QR image by hand."""
    QR_GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    for ex in exercises:
        video = ex.get("video", {})
        manual = video.get("qr")
        if manual and (QR_MANUAL_DIR / manual).exists():
            ex["qr_path"] = f"assets/qr/{manual}"
            continue
        url = video.get("url")
        slug = video.get("slug", ex["id"])
        if not url:
            ex["qr_path"] = None
            continue
        out_file = QR_GENERATED_DIR / f"{slug}.png"
        try:
            img = qrcode.make(url)
            img.save(out_file)
            ex["qr_path"] = f"assets/generated/qr/{slug}.png"
        except Exception as e:
            print(f"  WARNING: QR generation failed for '{ex['id']}': {e}")
            ex["qr_path"] = None


def load_data():
    exercises = json.loads((DATA / "exercises.json").read_text(encoding="utf-8"))
    program = json.loads((DATA / "program.json").read_text(encoding="utf-8"))

    resolve_illustrations(exercises)
    resolve_qr_codes(exercises)

    ex_by_id = {e["id"]: e for e in exercises}
    exercises_by_category = {}
    for e in exercises:
        exercises_by_category.setdefault(e["category"], []).append(e)

    # Render order matches the category loop in book.html.j2: Push, Pull, Legs, Core
    category_order = ["Push", "Pull", "Legs", "Core"]
    render_order = []
    for cat in category_order:
        render_order.extend(exercises_by_category.get(cat, []))

    for i, ex in enumerate(render_order):
        ex["prev_id"] = render_order[i - 1]["id"] if i > 0 else None
        ex["prev_name"] = render_order[i - 1]["name"] if i > 0 else None
        ex["next_id"] = render_order[i + 1]["id"] if i < len(render_order) - 1 else None
        ex["next_name"] = render_order[i + 1]["name"] if i < len(render_order) - 1 else None

    alphabetical_exercises = sorted(exercises, key=lambda e: e["name"].lower())
    index_by_letter = {}
    for e in alphabetical_exercises:
        letter = e["name"][0].upper()
        index_by_letter.setdefault(letter, []).append(e)

    return exercises, program, ex_by_id, exercises_by_category, index_by_letter


def build_html(format_name, mode, toc_pages=None):
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)))
    template = env.get_template("book.html.j2")
    exercises, program, ex_by_id, exercises_by_category, index_by_letter = load_data()

    html_out = template.render(
        format=format_name,
        mode=mode,
        up="..",  # relative prefix from /export back to the project root, used for all asset paths
        toc_pages=toc_pages or {},
        tokens_css=load_css("tokens.css"),
        base_css=load_css("base.css"),
        components_css=load_css("components.css"),
        print_css=load_css("print.css"),
        exercises=exercises,
        ex_by_id=ex_by_id,
        exercises_by_category=exercises_by_category,
        index_by_letter=index_by_letter,
        program=program,
    )
    return html_out


def discover_page_numbers(pdf_path):
    """Read the PDF outline produced by pass 1 and map each top-level chapter
    bookmark label to its real 1-indexed page number, so the TOC never has to
    be hand-typed or guessed again."""
    reader = PdfReader(str(pdf_path))
    outline = reader.outline
    pages = {}

    def walk(items):
        for item in items:
            if isinstance(item, list):
                walk(item)
            else:
                title = getattr(item, "title", None)
                if title in TOC_CHAPTER_LABELS and title not in pages:
                    try:
                        page_num = reader.get_destination_page_number(item) + 1
                        pages[title] = page_num
                    except Exception:
                        pass

    walk(outline)
    return pages


def render_pdf(html_str, out_path):
    HTML(string=html_str, base_url=str(EXPORT) + "/").write_pdf(str(out_path))


def main():
    variants = [
        ("a4", "light", "The-Home-Dumbbell-Blueprint-A4.pdf"),
        ("letter", "light", "The-Home-Dumbbell-Blueprint-Letter.pdf"),
    ]
    for fmt, mode, filename in variants:
        out_path = EXPORT / filename

        print(f"[{fmt}] Pass 1: rendering draft to discover real page numbers...")
        draft_html = build_html(fmt, mode, toc_pages=None)
        draft_path = EXPORT / f"_draft-{fmt}.pdf"
        render_pdf(draft_html, draft_path)
        toc_pages = discover_page_numbers(draft_path)
        draft_path.unlink(missing_ok=True)

        print(f"[{fmt}] Pass 2: rendering final with accurate Table of Contents...")
        final_html = build_html(fmt, mode, toc_pages=toc_pages)
        html_path = EXPORT / f"book-{fmt}.html"
        html_path.write_text(final_html, encoding="utf-8")
        render_pdf(final_html, out_path)
        print(f"  Done: {out_path} ({out_path.stat().st_size / 1024:.0f} KB)")

    print("\nBuild complete.")


if __name__ == "__main__":
    main()
