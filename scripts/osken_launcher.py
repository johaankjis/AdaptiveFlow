#!/usr/bin/env python3
"""Compatibility launcher for OS-Ken >= 4.0.0 (including 5.0.0).

Upstream removed the ``osken-manager`` CLI entirely in os-ken 4.0.0
("CLI tools osken and osken-manager are removed completely" — os_ken
2026.1 release notes, 4.0.0) and the os-ken 5.0.0 wheel ships zero
console-script entry points.  The supported application launch
mechanism is the public :meth:`os_ken.base.app_manager.AppManager.run_apps`
API, which is exactly what the removed ``osken-manager`` main() used to
call.  This script reproduces the tiny subset of ``osken-manager``
behaviour MapleLeaf needs:

- ``--ofp-listen-host`` / ``--ofp-tcp-listen-port`` configure the
  ``os_ken.cfg.CONF`` OpenFlow listener options (registered by
  ``os_ken.controller``), and
- one or more application module names (e.g. ``mapleleaf.controller``)
  are loaded and run via ``AppManager.run_apps``.

It is launched by ``MininetBackend`` as::

    <venv python> scripts/osken_launcher.py --ofp-listen-host 127.0.0.1 \
        --ofp-tcp-listen-port 6653 mapleleaf.controller

``--check`` performs a read-only self-test used by
``scripts/verify_ubuntu_env.py``: it imports ``os_ken``, verifies the
``AppManager.run_apps`` launch API exists, and prints the os-ken
version.  Only the Python standard library is required to import this
module; ``os_ken`` is imported lazily inside :func:`run`.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

USAGE = (
    "osken_launcher.py [--ofp-listen-host HOST] [--ofp-tcp-listen-port PORT] "
    "app [app ...]"
)


def build_arg_parser() -> argparse.ArgumentParser:
    """Argument parser mirroring the removed osken-manager CLI subset."""
    parser = argparse.ArgumentParser(
        prog="osken_launcher.py",
        description=(
            "Launch OS-Ken applications via AppManager.run_apps "
            "(replacement for the os-ken >= 4.0 'osken-manager' CLI)."
        ),
    )
    parser.add_argument(
        "--ofp-listen-host",
        default="0.0.0.0",
        help="OpenFlow listen host (default: %(default)s)",
    )
    parser.add_argument(
        "--ofp-tcp-listen-port",
        type=int,
        default=None,
        help="OpenFlow TCP listen port (default: os-ken default 6653)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Read-only self-test: import os_ken, verify the "
            "AppManager.run_apps launch API, print the os-ken version."
        ),
    )
    parser.add_argument(
        "apps",
        nargs="*",
        metavar="app",
        help="Application module path(s), e.g. mapleleaf.controller",
    )
    return parser


def check_environment() -> tuple[bool, str]:
    """Import os_ken and verify the supported launch API. Returns (ok, detail)."""
    try:
        import os_ken
        from os_ken.base import app_manager
    except ImportError as exc:
        return False, f"cannot import os_ken: {type(exc).__name__}: {exc}"
    if not hasattr(app_manager.AppManager, "run_apps"):
        return False, "os_ken.base.app_manager.AppManager.run_apps is missing"
    version = getattr(os_ken, "__version__", "unknown")
    return True, f"os-ken {version} (AppManager.run_apps available)"


def run(
    argv: Sequence[str] | None = None,
    *,
    app_manager_module: Any = None,
    cfg_module: Any = None,
    argv_provider: Any = None,
) -> int:
    """Parse ``argv``, configure os_ken CONF and run the requested apps.

    ``app_manager_module`` and ``cfg_module`` are injection points for the
    offline unit tests (fakes standing in for ``os_ken.base.app_manager``
    and ``os_ken.cfg``).
    """
    parser = build_arg_parser()
    args = parser.parse_args(argv if argv is not None else None)

    if args.check:
        ok, detail = check_environment()
        print(detail)
        return 0 if ok else 1

    if not args.apps:
        parser.error("at least one application module is required")

    if app_manager_module is None:
        from os_ken.base import app_manager as app_manager_module  # noqa: PLC0415
        # Ensure the OpenFlow listener CLI options are registered before
        # CONF() parses our overrides.
        importlib.import_module("os_ken.controller")
    if cfg_module is None:
        from os_ken import cfg as cfg_module  # noqa: PLC0415

    conf_args = ["--ofp-listen-host", args.ofp_listen_host]
    if args.ofp_tcp_listen_port is not None:
        conf_args += ["--ofp-tcp-listen-port", str(args.ofp_tcp_listen_port)]
    cfg_module.CONF(args=conf_args)

    app_manager_module.AppManager.run_apps(list(args.apps))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    if REPO_ROOT not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
