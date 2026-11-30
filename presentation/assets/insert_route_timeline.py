#!/usr/bin/env python3
"""Insert the MEASURED route-timeline figure into slide 3 of AdaptiveFlow.pptx.

    python3 presentation/assets/insert_route_timeline.py demo/data/figures/cmp-route-timeline.png

The only change made to the deck: on slide 3 the dashed placeholder frame
"PLACEHOLDER cmp-route-timeline" and its "Figure pending" text are replaced by
the picture, scaled to fit that frame with its aspect ratio kept, and the one
speaker-notes sentence that says the frame is reserved is updated to say the
figure is shown (also in presentation/speaker-notes.md).  Every other shape,
slide, value and note is left exactly as it is.

Safety: the figure's own ``captions.md`` (same folder) must exist and must not
carry the synthetic-data CAVEAT line; otherwise nothing is written.  Running
it again replaces the picture it inserted before.

Needs python-pptx (``python3 -m pip install python-pptx``).  Afterwards
re-export the PDF from PowerPoint/Keynote, or pass ``--pdf`` to use
LibreOffice if it is installed.
"""

from __future__ import annotations

import argparse
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
PRES = HERE.parent
DECK = PRES / "AdaptiveFlow.pptx"
NOTES_MD = PRES / "speaker-notes.md"
FRAME_NAME = "PLACEHOLDER cmp-route-timeline"
PENDING_PREFIX = "Figure pending: cmp-route-timeline"
PICTURE_NAME = "cmp-route-timeline (measured)"
OLD_NOTE = ("The frame on the right is reserved for the measured route timeline figure, "
            "cmp-route-timeline.png, which is produced on the experiment machine and will "
            "be dropped in here.")
NEW_NOTE = ("The figure on the right is the measured route timeline from those reactive "
            "runs, cmp-route-timeline.png from our Mininet experiments.")
PAD_IN = 0.05
EMU = 914400
SOFFICE_CANDIDATES = ["soffice", "libreoffice",
                      "/Applications/LibreOffice.app/Contents/MacOS/soffice"]


def png_size(path: Path) -> tuple:
    head = path.read_bytes()[:24]
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit(f"error: {path} is not a PNG file")
    return struct.unpack(">II", head[16:24])


def check_measured(figure: Path) -> None:
    captions = figure.parent / "captions.md"
    if not captions.is_file():
        raise SystemExit(f"error: no captions.md next to {figure}; cannot confirm the "
                         "figure is measured (copy the whole figures-m3.3 folder)")
    head = captions.read_text(encoding="utf-8", errors="replace").splitlines()[:5]
    if any("CAVEAT" in line for line in head):
        raise SystemExit(f"error: {captions} says the figures are rendered from synthetic "
                         "test data; refusing to put them in the deck")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("figure", help="measured cmp-route-timeline.png (with captions.md beside it)")
    parser.add_argument("--deck", default=str(DECK), help=f"deck to update in place (default: {DECK})")
    parser.add_argument("--notes-md", default=str(NOTES_MD),
                        help="speaker-notes markdown to keep in step ('' to skip)")
    parser.add_argument("--pdf", action="store_true",
                        help="re-export the PDF next to the deck with LibreOffice (if installed)")
    args = parser.parse_args(argv)

    figure = Path(args.figure).expanduser().resolve()
    if not figure.is_file():
        raise SystemExit(f"error: {figure} not found")
    check_measured(figure)
    px_w, px_h = png_size(figure)

    try:
        from pptx import Presentation
    except ImportError:
        raise SystemExit("error: python-pptx is missing: python3 -m pip install python-pptx")

    deck = Path(args.deck).resolve()
    prs = Presentation(str(deck))
    slide = prs.slides[2]
    frame = next((s for s in slide.shapes if s.name == FRAME_NAME), None)
    old_pic = next((s for s in slide.shapes if s.name == PICTURE_NAME), None)
    if frame is not None:
        box = (frame.left, frame.top, frame.width, frame.height)
    elif old_pic is not None:
        # Re-run: recover the original frame from the descr stored on insert.
        descr = old_pic._element.xpath("./p:nvPicPr/p:cNvPr")[0].get("descr", "")
        if "frame=" not in descr:
            raise SystemExit("error: cannot recover the slide 3 frame from the inserted picture")
        box = tuple(int(v) for v in descr.split("frame=", 1)[1].split()[0].split(","))
    else:
        raise SystemExit("error: slide 3 has neither the placeholder frame nor an inserted figure")

    removed = []
    for shape in list(slide.shapes):
        # python-pptx returns new proxy objects per iteration: match by name/text.
        is_pending = shape.has_text_frame and shape.text_frame.text.startswith(PENDING_PREFIX)
        if shape.name in (FRAME_NAME, PICTURE_NAME) or is_pending:
            removed.append(shape.name)
            shape._element.getparent().remove(shape._element)

    left, top, width, height = box
    pad = int(PAD_IN * EMU)
    avail_w, avail_h = width - 2 * pad, height - 2 * pad
    scale = min(avail_w / px_w, avail_h / px_h)
    pic_w, pic_h = int(px_w * scale), int(px_h * scale)
    pic = slide.shapes.add_picture(str(figure), left + (width - pic_w) // 2,
                                   top + (height - pic_h) // 2, pic_w, pic_h)
    pic.name = PICTURE_NAME
    pic._element.xpath("./p:nvPicPr/p:cNvPr")[0].set(
        "descr", "Measured reactive route timeline (Mininet), cmp-route-timeline.png "
                 f"frame={left},{top},{width},{height}")

    notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
    notes_changed = False
    if notes is not None and OLD_NOTE in notes.text:
        for para in notes.paragraphs:
            for run in para.runs:
                if OLD_NOTE in run.text:
                    run.text = run.text.replace(OLD_NOTE, NEW_NOTE)
                    notes_changed = True
        if not notes_changed:  # sentence spans runs: rewrite the paragraph text
            for para in notes.paragraphs:
                text = "".join(r.text for r in para.runs)
                if OLD_NOTE in text and para.runs:
                    para.runs[0].text = text.replace(OLD_NOTE, NEW_NOTE)
                    for run in para.runs[1:]:
                        run.text = ""
                    notes_changed = True

    tmp = deck.with_suffix(".pptx.tmp")
    prs.save(str(tmp))
    tmp.replace(deck)
    print(f"slide 3: removed {removed}; inserted {figure.name} "
          f"({px_w}x{px_h}px -> {pic_w / EMU:.2f}x{pic_h / EMU:.2f} in) into {deck}")
    print(f"slide 3 speaker note updated: {notes_changed}")

    if args.notes_md:
        md = Path(args.notes_md)
        if md.is_file() and OLD_NOTE in md.read_text(encoding="utf-8"):
            md.write_text(md.read_text(encoding="utf-8").replace(OLD_NOTE, NEW_NOTE), encoding="utf-8")
            print(f"updated {md}")

    if args.pdf:
        soffice = next((c for c in SOFFICE_CANDIDATES if shutil.which(c) or Path(c).is_file()), None)
        if soffice is None:
            print("LibreOffice not found: export the PDF from PowerPoint or Keynote "
                  "(File > Export > PDF) to presentation/AdaptiveFlow.pdf")
        else:
            subprocess.run([soffice, "--headless", "--convert-to", "pdf",
                            "--outdir", str(deck.parent), str(deck)], check=True)
            print(f"re-exported {deck.with_suffix('.pdf')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
