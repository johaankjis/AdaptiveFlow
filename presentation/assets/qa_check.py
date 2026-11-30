"""Programmatic QA for presentation/AdaptiveFlow.pptx.

Usage: python presentation/assets/qa_check.py   (needs python-pptx)
Exits non-zero on any failed check.
"""
import re
import sys
import zipfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER

DECK = Path(__file__).resolve().parents[1] / "AdaptiveFlow.pptx"
TITLES = ["AdaptiveFlow", "Introduction", "Motivation & Challenges", "Literature Review", "Contributions",
          "Implementation", "Demo", "Results", "Conclusion", "References"]
SLIDE8 = ["9.59", "14.68", "31.70%", "0%", "770.79", "57.79", "872", "258.5", "0", "15", "0", "180", "Route changes / trial", "Flow mods / trial",
          "15.10%", "7.75%", "58.48", "1.87", "702", "22", "96.8%",
          "MEASURED — MININET", "SIMULATED — OFFLINE MODEL",
          "Two trials per policy, seed 42, congested phase. Reactive totals: 30 route changes, 360 mid-trial flow mods.",
          "Four topologies, six workloads, 30 seeds per case. Synthetic demand; not measurements.",
          "fewer modeled route changes"]
REFS = [
    "[1] N. McKeown et al., “OpenFlow: Enabling Innovation in Campus Networks,” ACM SIGCOMM CCR, 2008.",
    "[2] M. Al-Fares et al., “Hedera: Dynamic Flow Scheduling for Data Center Networks,” USENIX NSDI, 2010.",
    "[3] B. Lantz, B. Heller, and N. McKeown, “A Network in a Laptop: Rapid Prototyping for Software-Defined Networks,” ACM HotNets, 2010.",
    "[4] S. Jain et al., “B4: Experience with a Globally Deployed Software Defined WAN,” ACM SIGCOMM, 2013.",
    "[5] C. Y. Hong et al., “Achieving High Utilization with Software-Driven WAN,” ACM SIGCOMM, 2013.",
]
fails = []


def check(ok, msg):
    print(("PASS  " if ok else "FAIL  ") + msg)
    if not ok:
        fails.append(msg)


def texts_and_sizes(slide):
    """Yield (text, size_pt) for every non-empty run on the slide, tables included."""
    def frames(shapes):
        for sh in shapes:
            if sh.has_text_frame:
                yield sh.text_frame
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    for cell in row.cells:
                        yield cell.text_frame
    for tf in frames(slide.shapes):
        for p in tf.paragraphs:
            for r in p.runs:
                if r.text.strip():
                    yield r.text, (r.font.size.pt if r.font.size else None)


prs = Presentation(str(DECK))
slides = list(prs.slides)
check(len(slides) == 10, f"slide count == 10 (got {len(slides)})")
check(abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01, "16:9 slide size")
def title_of(slide):
    # pptxgenjs gives the title placeholder idx 101, so python-pptx's shapes.title (idx 0 only) misses it.
    for sh in slide.placeholders:
        if sh.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE):
            return sh.text_frame.text
    return None


got = [title_of(s) for s in slides]
check(got == TITLES, f"titles in mandatory order: {got}")

for i, s in enumerate(slides, 1):
    notes = s.notes_slide.notes_text_frame.text if s.has_notes_slide else ""
    check(len(notes.strip()) > 40, f"slide {i}: speaker notes present ({len(notes)} chars)")
    sizes = [sz for _, sz in texts_and_sizes(s)]
    unsized = [t for t, sz in texts_and_sizes(s) if sz is None]
    title_only = all(t == got[i - 1] for t in unsized)
    known = [x for x in sizes if x is not None]
    # Titles inherit their size from the layout (34 pt / 60 pt); footer and slide number are 12 pt on the layout.
    check(title_only, f"slide {i}: every non-title run has an explicit size")
    check(min(known) >= 14, f"slide {i}: min font size on slide body = {min(known):g} pt (footer/slide number on layout = 12 pt)")
    pics = [sh.name for sh in s.shapes if sh.shape_type == 13]
    # The only picture allowed: the measured route timeline on slide 3,
    # inserted by insert_route_timeline.py (which refuses synthetic figures).
    allowed = ["cmp-route-timeline (measured)"] if i == 3 else []
    check(pics in ([], allowed), f"slide {i}: embedded pictures {pics} (allowed: {allowed or 'none'})")

s8 = [t.strip() for t, _ in texts_and_sizes(slides[7])]
for v in SLIDE8:
    check(v in s8, f"slide 8 contains exactly {v!r}")
nums8 = sorted(t for t in s8 if re.fullmatch(r"[\d.]+%?", t))
check(nums8 == sorted(v for v in SLIDE8 if re.fullmatch(r"[\d.]+%?", v)), f"slide 8 has no other numeric cells: {nums8}")

all10 = " ".join(t for t, _ in texts_and_sizes(slides[9]))
for i, ref in enumerate(REFS, 1):
    check(ref[4:] in all10 and f"[{i}]" in all10, f"reference [{i}] verbatim")
s3 = " ".join(t for t, _ in texts_and_sizes(slides[2]))
S3_FIGURE = any(sh.name == "cmp-route-timeline (measured)" for sh in slides[2].shapes)
if S3_FIGURE:
    check("Figure pending" not in s3, "slide 3: measured route timeline inserted, placeholder removed")
else:
    check("Figure pending: cmp-route-timeline.png (measured, artifacts/figures-m3.3)" in s3, "slide 3 placeholder label")
s7 = " ".join(t for t, _ in texts_and_sizes(slides[6]))
check("Recorded demo / terminal screenshot — to be inserted" in s7, "slide 7 demo placeholder label")
s5 = [t for t, _ in texts_and_sizes(slides[4])]
check(s5.count("[Individual contributions]") == 3, "slide 5: three '[Individual contributions]' placeholders")
s4 = " ".join(t for t, _ in texts_and_sizes(slides[3]))
check(all(c in s4 for c in ["[1]", "[2]", "[4]", "[5]"]), "slide 4 citations [1] [2] [4] [5]")
check("Mininet [3]" in " ".join(t for t, _ in texts_and_sizes(slides[5])), "slide 6 cites Mininet [3]")

with zipfile.ZipFile(DECK) as z:
    media = [n for n in z.namelist() if n.startswith("ppt/media/") and not n.endswith("/")]
    blob = b"".join(z.read(n) for n in z.namelist() if n.endswith((".xml", ".rels")))
check(len(media) == (1 if S3_FIGURE else 0) and all(n.endswith(".png") for n in media),
      f"media files in package: {media} (expected {'one PNG' if S3_FIGURE else 'none'})")
check(b"/tmp/m33" not in blob and b"/tmp/opencode" not in blob, "no reference to /tmp/m33-* or /tmp/opencode/*")
src = (Path(__file__).parent / "build_deck.js").read_text()
check("/tmp/" not in src, "build script reads nothing from /tmp")

print("\nRESULT:", "ALL CHECKS PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
