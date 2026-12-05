"""Build the submission paper as DOCX and PDF from paper/paper.md.

The Markdown source is the reference copy; the exported files are generated
and not committed. Requires the pins in requirements-paper.txt (pandoc via
pypandoc_binary, Typst via the typst package, python-docx).

    python3 scripts/build_paper.py --output-dir dist/paper

Writes AdaptiveFlow_Research_Paper.docx, AdaptiveFlow_Research_Paper.pdf and figures/ (PNG, PDF, SVG copies of the
committed simulated figures). Exit status 0 on success.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PAPER = REPO / "paper" / "paper.md"
FIGURES = REPO / "analysis" / "simulated" / "figures"
FIGURE_LINK = re.compile(r"\]\(\.\./analysis/simulated/figures/([\w.-]+\.png)\)")

TYPST_PREAMBLE = """\
#set page(paper: "us-letter", margin: (x: 2.2cm, y: 2.4cm),
  numbering: "1", number-align: center)
#set text(font: "Libertinus Serif", size: 10.5pt, lang: "en")
#set par(justify: true, leading: 0.62em, spacing: 1.0em)
#show heading: set block(above: 1.4em, below: 0.8em)
#show heading.where(level: 1): set text(size: 13pt)
#show heading.where(level: 2): set text(size: 11pt)
#show raw: set text(font: "DejaVu Sans Mono", size: 0.86em)
#show table: set text(size: 8pt)
#set table(stroke: 0.4pt + luma(160), inset: 4pt)
#show figure.caption: set text(size: 9pt)
#show figure: set block(breakable: false)
#set figure(numbering: none)
#show link: set text(fill: rgb("#1a4f8a"))
"""


def _split_title(markdown: str) -> tuple[str, str]:
    first, _, rest = markdown.partition("\n")
    if not first.startswith("# "):
        raise SystemExit("paper.md must start with a level-1 title")
    return first[2:].strip(), rest


def _prepare_source(build: Path) -> tuple[str, Path]:
    title, body = _split_title(PAPER.read_text(encoding="utf-8"))
    missing = [m for m in FIGURE_LINK.findall(body) if not (FIGURES / m).is_file()]
    if missing:
        raise SystemExit(f"missing figures: {missing}")
    body = FIGURE_LINK.sub(r"](figures/\1)", body)
    shutil.copytree(FIGURES, build / "figures")
    source = build / "paper.md"
    source.write_text(body, encoding="utf-8")
    return title, source


def _fix_typst(source: str) -> str:
    """Correct pandoc's Typst output where it misrenders the paper's math and tables."""
    # LaTeX \! (negative thin space) comes out as a full -1em kern, which
    # makes "max(" and "min(" overlap the bracket.
    source = source.replace("#h(-1em)", "")
    # A value with its interval, x\;[a, b], is one unbreakable equation that
    # overflows narrow table columns; put the interval on its own line.
    source = re.sub(r"\$([^$\n]*?) #h\(0em\) (\\\[[^$\n]*?)\$", r"$\1$ \\ $\2$", source)
    # LaTeX \; (thick space) comes out as a zero-width kern.
    source = source.replace("#h(0em)", "thick")
    # \text{ s} becomes upright(" s"): a full space before the unit. Use a
    # thin space as in the LaTeX rendering.
    source = re.sub(r'upright\(" ([^"]+)"\)', r'thin upright("\1")', source)
    # |R| comes out as \| R \| with loose spacing; use Typst's abs().
    source = re.sub(r"\\\| (\S+) \\\|", r"abs(\1)", source)
    # Equal fixed-percentage columns overflow with bracketed intervals; let
    # Typst size columns to their content.
    source = re.sub(r"columns: \(([^)]*)\),",
                    lambda m: f"columns: {m.group(1).count(',') + 1},", source)
    # Set the reference list slightly smaller, as is usual for bibliographies.
    source = source.replace("\n= References\n", "\n= References\n#set text(size: 9.5pt)\n", 1)
    # Keep each "Table N." caption paragraph on the same page as its table.
    source = re.sub(r"(?ms)^(#strong\[Table \d+\.\].*?)\n\n(#figure\(\n  align\(center\)\[#table\(.*?\n  , kind: table\n  \))",
                    r"#block(breakable: false)[\n\1\n\n\2\n]", source)
    return source


def _style_docx(path: Path) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document(str(path))
    for name, font, size in (("Normal", "Cambria", 10.5), ("Body Text", "Cambria", 10.5),
                             ("First Paragraph", "Cambria", 10.5), ("Compact", "Cambria", 9),
                             ("Title", "Calibri", 18), ("Heading 1", "Calibri", 14),
                             ("Heading 2", "Calibri", 12), ("Heading 3", "Calibri", 11),
                             ("Image Caption", "Cambria", 9)):
        try:
            style = doc.styles[name]
        except KeyError:
            continue
        style.font.name = font
        style.font.size = Pt(size)
        if name.startswith("Heading") or name == "Title":
            style.font.color.rgb = RGBColor(0x1F, 0x2A, 0x44)
    for table in doc.tables:
        props = table._tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            element = OxmlElement(f"w:{edge}")
            element.set(qn("w:val"), "single")
            element.set(qn("w:sz"), "4")
            element.set(qn("w:color"), "A0A0A0")
            borders.append(element)
        props.append(borders)
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        run.font.size = Pt(8.5)
    for paragraph in doc.paragraphs:
        if paragraph.style.name == "Captioned Figure":
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.save(str(path))


STEM = "AdaptiveFlow_Research_Paper"


def build(output_dir: Path) -> None:
    import pypandoc
    import typst

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        build_dir = Path(tmp)
        title, source = _prepare_source(build_dir)
        common = ["--standalone", f"--metadata=title:{title}", "--shift-heading-level-by=-1",
                  f"--resource-path={build_dir}"]
        docx_path = output_dir / f"{STEM}.docx"
        pypandoc.convert_file(str(source), "docx", format="commonmark_x+implicit_figures",
                              outputfile=str(docx_path), extra_args=common)
        _style_docx(docx_path)

        typ_body = pypandoc.convert_file(str(source), "typst", format="commonmark_x+implicit_figures",
                                         extra_args=common)
        typ = build_dir / "paper.typ"
        typ.write_text(TYPST_PREAMBLE + _fix_typst(typ_body), encoding="utf-8")
        (output_dir / f"{STEM}.pdf").write_bytes(typst.compile(str(typ), root=str(build_dir)))

    figures_out = output_dir / "figures"
    if figures_out.exists():
        shutil.rmtree(figures_out)
    shutil.copytree(FIGURES, figures_out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    build(args.output_dir)
    print(f"wrote {args.output_dir / (STEM + '.docx')}, {args.output_dir / (STEM + '.pdf')}, "
          f"{args.output_dir / 'figures'}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
