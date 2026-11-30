#!/usr/bin/env python3
"""MapleLeaf M-Demo: build the replay bundle from artifact ARCHIVES (macOS path).

For machines without the Ubuntu ``artifacts/`` directory (e.g. a Mac).  Give it
the archives copied off the Ubuntu host, in any of these forms:

    .zip  .tar  .tar.gz  .tgz  .tar.bz2  .tar.xz   (or an already-unpacked folder)

    python3 demo/import_archive.py ~/Downloads/mapleleaf-artifacts.tar.gz
    python3 demo/import_archive.py m3.2-run-006.tar.gz m3.2-run-007.tar.gz \
        mapleleaf-m33-figures.tar.gz mapleleaf-m4b-study.tar.gz

The conventional run directories are optional: without them the conventional
results come from ``comparison_data.json`` in the M3.3 figures archive (and
scene 2 shows the measured ``cmp-bottleneck-utilization.png``); the reactive
replay always comes from the recorded reactive run logs.

What it does, read-only with respect to the archives and the research code:

1. Unpacks every archive into ``demo/data/imported/`` (git-ignored), refusing
   absolute paths, ``..`` components, links and device files, and skipping
   macOS ``__MACOSX/`` and ``._*`` resource-fork entries.
2. Finds the recorded run directories (any folder holding ``summary.json``
   plus ``raw/``), the M4B study (``study.json``) and the M3.3 figures folder
   (``comparison_data.json``, ``captions.md``, ``cmp-*.png``).
3. Copies ``comparison_data.json``, ``captions.md`` and the two figures the
   demo and deck use into ``demo/data/figures/`` (git-ignored).
4. Runs ``demo/export_replay.py`` on exactly those runs (plus
   ``--comparison-data``), so the replay bundle, the VERIFICATION table and
   every number on screen come from the same code path as on Ubuntu.
   Non-live runs or a synthetic comparison_data.json are watermarked
   automatically.  The slide-3 insertion script separately refuses a figure
   whose ``captions.md`` carries the synthetic-data CAVEAT line.

Standard library only; works with the macOS system ``python3`` (3.9+).
"""

from __future__ import annotations

import argparse
import shutil
import stat
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import List, Optional

DEMO_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEMO_DIR.parent
DEFAULT_WORK = DEMO_DIR / "data" / "imported"
DEFAULT_OUT = DEMO_DIR / "data" / "replay.json"
DEFAULT_FIG_DIR = DEMO_DIR / "data" / "figures"
CONVENTIONAL_RUNS = ("m2b-run-001", "m2b-run-002")
REACTIVE_RUNS = ("m3.2-run-006", "m3.2-run-007")
FIGURE_NAME = "cmp-route-timeline.png"
CONV_FIGURE_NAME = "cmp-bottleneck-utilization.png"
COMPARISON_DATA = "comparison_data.json"
CAVEAT_MARK = "CAVEAT"
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")


class ArchiveError(Exception):
    pass


# ---------------------------------------------------------------- extraction


def _safe_member_path(name: str) -> Optional[PurePosixPath]:
    """Validated relative path for an archive member, or None to skip it."""
    name = name.replace("\\", "/")
    path = PurePosixPath(name)
    if path.is_absolute() or name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise ArchiveError(f"refusing absolute path in archive: {name!r}")
    parts = [p for p in path.parts if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ArchiveError(f"refusing '..' path in archive: {name!r}")
    if not parts:
        return None
    if parts[0] == "__MACOSX" or parts[-1].startswith("._") or parts[-1] == ".DS_Store":
        return None
    return PurePosixPath(*parts)


def _extract_zip(archive: Path, dest: Path) -> int:
    count = 0
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            rel = _safe_member_path(info.filename)
            if rel is None:
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode and stat.S_ISLNK(mode):
                raise ArchiveError(f"refusing symlink in archive: {info.filename!r}")
            target = dest.joinpath(*rel.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def _extract_tar(archive: Path, dest: Path) -> int:
    count = 0
    with tarfile.open(archive, "r:*") as tf:
        for member in tf:
            rel = _safe_member_path(member.name)
            if rel is None:
                continue
            if member.issym() or member.islnk():
                raise ArchiveError(f"refusing link in archive: {member.name!r}")
            if not (member.isfile() or member.isdir()):
                raise ArchiveError(f"refusing special file in archive: {member.name!r}")
            target = dest.joinpath(*rel.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def unpack(source: Path, work: Path) -> Path:
    """Unpack one archive (or copy one folder) into its own subfolder of work."""
    if not source.exists():
        raise ArchiveError(f"not found: {source}")
    base = source.name
    for suffix in TAR_SUFFIXES + (".zip",):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    dest = work / base
    n = 1
    while dest.exists():
        n += 1
        dest = work / f"{base}-{n}"
    dest.mkdir(parents=True)
    if source.is_dir():
        shutil.copytree(source, dest, dirs_exist_ok=True, symlinks=False)
        print(f"copied folder  {source} -> {dest}")
    elif zipfile.is_zipfile(source):
        print(f"unzipped       {source} ({_extract_zip(source, dest)} files) -> {dest}")
    elif tarfile.is_tarfile(source):
        print(f"untarred       {source} ({_extract_tar(source, dest)} files) -> {dest}")
    else:
        raise ArchiveError(f"not a .zip / .tar(.gz|.bz2|.xz) archive or folder: {source}")
    return dest


# ------------------------------------------------------------------ discovery


def find_run_dirs(root: Path) -> List[Path]:
    runs = [p.parent for p in root.rglob("summary.json")
            if (p.parent / "raw").is_dir()]
    return sorted(set(runs), key=lambda p: (p.name, str(p)))


def find_study_dir(root: Path) -> Optional[Path]:
    hits = sorted(p.parent for p in root.rglob("study.json"))
    preferred = [h for h in hits if h.name == "m4b-study-001"]
    return (preferred or hits or [None])[0]


def find_figures_dir(root: Path) -> Optional[Path]:
    """The M3.3 figures folder: the one holding comparison_data.json."""
    hits = sorted(p.parent for p in root.rglob(COMPARISON_DATA))
    preferred = [h for h in hits if (h / "captions.md").is_file()]
    if preferred or hits:
        return (preferred or hits)[0]
    timeline = find_route_timeline(root)  # figures without comparison_data.json
    return timeline.parent if timeline is not None else None


def find_route_timeline(root: Path) -> Optional[Path]:
    hits = sorted(root.rglob(FIGURE_NAME))
    preferred = [h for h in hits if h.parent.name == "figures-m3.3"]
    return (preferred or hits or [None])[0]


def figure_is_measured(figure: Path) -> tuple:
    """(ok, reason): the figure's own captions.md must exist and carry no CAVEAT."""
    captions = figure.parent / "captions.md"
    if not captions.is_file():
        return False, f"no captions.md next to {figure} (cannot confirm it is measured)"
    head = captions.read_text(encoding="utf-8", errors="replace").splitlines()[:5]
    if any(CAVEAT_MARK in line for line in head):
        return False, f"{captions} carries the synthetic-data CAVEAT"
    return True, f"captions.md has no CAVEAT ({captions})"


# ----------------------------------------------------------------------- main


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build demo/data/replay.json from MapleLeaf artifact archives (macOS-friendly).")
    parser.add_argument("archives", nargs="+",
                        help="artifact archives (.zip/.tar.gz/...) or unpacked folders")
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help=f"replay bundle to write (default: {DEFAULT_OUT})")
    parser.add_argument("--work", default=str(DEFAULT_WORK),
                        help=f"extraction folder, emptied first (default: {DEFAULT_WORK})")
    parser.add_argument("--figures-out", default=str(DEFAULT_FIG_DIR),
                        help=f"where the measured route-timeline figure is copied (default: {DEFAULT_FIG_DIR})")
    parser.add_argument("--fixture", action="store_true",
                        help="mark the bundle as synthetic TEST FIXTURE data (tests only)")
    args = parser.parse_args(argv)

    work = Path(args.work).resolve()
    if work == Path("/") or work == Path.home() or work == REPO_ROOT:
        raise SystemExit(f"error: refusing to use {work} as the extraction folder")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    try:
        for source in args.archives:
            unpack(Path(source).expanduser().resolve(), work)
    except (ArchiveError, zipfile.BadZipFile, tarfile.TarError, OSError) as error:
        raise SystemExit(f"error: {error}")

    runs = find_run_dirs(work)
    names = [r.name for r in runs]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise SystemExit(f"error: the same run appears more than once: {dupes}; pass each archive once")
    print(f"runs found     {', '.join(names) if names else 'none'}")

    figures_dir = find_figures_dir(work)
    print(f"M3.3 figures   {figures_dir if figures_dir else 'not found'}")
    missing_reactive = [r for r in REACTIVE_RUNS if r not in names]
    if missing_reactive:
        print(f"WARNING        reactive runs not in the archives: {', '.join(missing_reactive)}")
    has_conventional_runs = any(r in names for r in CONVENTIONAL_RUNS)
    if not has_conventional_runs:
        if figures_dir is None or not (figures_dir / COMPARISON_DATA).is_file():
            raise SystemExit("error: no conventional run directories and no "
                             f"{COMPARISON_DATA} (M3.3 figures archive) in {args.archives}")
        print(f"conventional   from {COMPARISON_DATA} (run directories not supplied; "
              "no conventional time series will be shown)")

    # Copy the M3.3 files the demo and the deck use (all, CAVEAT or not:
    # a synthetic set is watermarked by the export and refused by the deck tool).
    fig_out = Path(args.figures_out)
    conv_figure: Optional[Path] = None
    comparison_data: Optional[Path] = None
    if figures_dir is not None:
        if fig_out.exists():
            shutil.rmtree(fig_out)
        fig_out.mkdir(parents=True)
        for name in (COMPARISON_DATA, "captions.md", CONV_FIGURE_NAME, FIGURE_NAME):
            if (figures_dir / name).is_file():
                shutil.copy2(figures_dir / name, fig_out / name)
        if (fig_out / COMPARISON_DATA).is_file():
            comparison_data = fig_out / COMPARISON_DATA
        if (fig_out / CONV_FIGURE_NAME).is_file():
            conv_figure = fig_out / CONV_FIGURE_NAME
        ok, reason = figure_is_measured(fig_out / FIGURE_NAME) if (fig_out / FIGURE_NAME).is_file() \
            else (False, f"{FIGURE_NAME} not in the figures archive")
        print(f"figures        copied to {fig_out} ({'measured' if ok else reason})")

    # Stage exactly the discovered runs side by side for export_replay.py.
    stage = work / "_runs"
    stage.mkdir()
    for run in runs:
        shutil.copytree(run, stage / run.name, symlinks=False)

    study = find_study_dir(work)
    print(f"M4B study      {study if study else 'not found (scene 5 will print: not checked)'}")

    sys.path.insert(0, str(DEMO_DIR))
    import export_replay  # noqa: E402  (same exporter as on Ubuntu)

    export_argv = ["--artifacts", str(stage), "--out", str(Path(args.out).resolve())]
    if comparison_data is not None:
        export_argv += ["--comparison-data", str(comparison_data)]
    if conv_figure is not None and not has_conventional_runs:
        export_argv += ["--conventional-figure", str(conv_figure)]
    if study is not None:
        export_argv += ["--study", str(study)]
    if args.fixture:
        export_argv.append("--fixture")
    status = export_replay.main(export_argv)

    print("=" * 100)
    timeline = fig_out / FIGURE_NAME
    if timeline.is_file():
        ok, reason = figure_is_measured(timeline)
        if ok:
            print(f"slide 3 next:  python3 presentation/assets/insert_route_timeline.py {timeline}")
        else:
            print(f"slide 3:       {FIGURE_NAME} NOT usable for the deck: {reason}")
    else:
        print(f"slide 3:       {FIGURE_NAME} not in the archives (slide 3 stays a placeholder)")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
