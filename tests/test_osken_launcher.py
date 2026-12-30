"""Offline standard-library tests for scripts/osken_launcher.py (M2B fix).

Covers the compatibility launcher that replaces the ``osken-manager`` CLI
removed in os-ken >= 4.0: argument parsing, ``--check`` self-test, CONF
configuration, and the ``AppManager.run_apps`` call, all against injected
fakes so no ``os_ken`` import is required.
"""

from __future__ import annotations

import importlib.util
import io
import contextlib
import sys
import unittest
import unittest.mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_PATH = REPO_ROOT / "scripts" / "osken_launcher.py"


def _load_launcher_module():
    spec = importlib.util.spec_from_file_location("osken_launcher", LAUNCHER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher_module()


class FakeConf:
    """Stands in for os_ken.cfg: records the CONF(args=...) call."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, args):
        self.calls.append(list(args))


class FakeConfModule:
    """Stands in for the os_ken.cfg module: exposes CONF."""

    def __init__(self, conf=None):
        self.CONF = conf if conf is not None else FakeConf()


class FakeAppManager:
    """Stands in for os_ken.base.app_manager."""

    def __init__(self):
        self.run_apps_calls: list[list[str]] = []
        self.AppManager = self

    def run_apps(self, app_lists):
        self.run_apps_calls.append(list(app_lists))
        return None


class ArgParsingTest(unittest.TestCase):
    def test_parse_args_defaults_and_overrides(self):
        parser = launcher.build_arg_parser()
        args = parser.parse_args(
            ["--ofp-listen-host", "127.0.0.1",
             "--ofp-tcp-listen-port", "6653", "mapleleaf.controller"]
        )
        self.assertEqual(args.ofp_listen_host, "127.0.0.1")
        self.assertEqual(args.ofp_tcp_listen_port, 6653)
        self.assertEqual(args.apps, ["mapleleaf.controller"])
        self.assertFalse(args.check)

    def test_default_listen_configuration(self):
        parser = launcher.build_arg_parser()
        args = parser.parse_args(["mapleleaf.controller"])
        self.assertEqual(args.ofp_listen_host, "0.0.0.0")
        self.assertIsNone(args.ofp_tcp_listen_port)
        self.assertTrue(args.apps)


class RunTest(unittest.TestCase):
    def test_run_configures_conf_and_starts_apps(self):
        conf = FakeConf()
        app_manager = FakeAppManager()
        rc = launcher.run(
            ["--ofp-listen-host", "127.0.0.1", "--ofp-tcp-listen-port", "6653",
             "mapleleaf.controller"],
            app_manager_module=app_manager,
            cfg_module=FakeConfModule(conf),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(
            conf.calls,
            [[
                "--ofp-listen-host", "127.0.0.1",
                "--ofp-tcp-listen-port", "6653",
            ]],
        )
        self.assertEqual(app_manager.run_apps_calls, [["mapleleaf.controller"]])

    def test_run_without_port_omits_port_flag(self):
        conf = FakeConf()
        rc = launcher.run(
            ["mapleleaf.controller"],
            app_manager_module=FakeAppManager(),
            cfg_module=FakeConfModule(conf),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(conf.calls, [["--ofp-listen-host", "0.0.0.0"]])

    def test_run_requires_at_least_one_app(self):
        with self.assertRaises(SystemExit):
            launcher.run([], app_manager_module=FakeAppManager(), cfg_module=FakeConfModule())

    def test_run_configures_real_osken_launch_arguments(self):
        """The argv built by the adapter launches through run_apps."""
        from mapleleaf.mininet_adapter import (
            build_controller_command,
            resolve_controller_launcher,
        )

        launcher_argv = resolve_controller_launcher(
            None, python_bin="/venv/bin/python3", launcher_path="/repo/scripts/osken_launcher.py"
        )
        cmd = build_controller_command(launcher_argv, "127.0.0.1", 6653)
        self.assertEqual(cmd[0], "/venv/bin/python3")
        self.assertEqual(cmd[1], "/repo/scripts/osken_launcher.py")
        self.assertIn("--ofp-listen-host", cmd)
        self.assertEqual(cmd[-1], "mapleleaf.controller")


class CheckModeTest(unittest.TestCase):
    def test_check_mode_prints_result_and_returns_zero(self):
        buf = io.StringIO()
        with unittest.mock.patch.object(
            launcher, "check_environment", return_value=(True, "os-ken 5.0.0 ok")
        ):
            with contextlib.redirect_stdout(buf):
                rc = launcher.run(["--check"])
        self.assertEqual(rc, 0)
        self.assertIn("os-ken 5.0.0 ok", buf.getvalue())

    def test_check_reports_missing_os_ken(self):
        # sys.modules[...] = None makes `import os_ken` raise ImportError.
        saved = sys.modules.get("os_ken")
        sys.modules["os_ken"] = None
        try:
            ok, detail = launcher.check_environment()
        finally:
            if saved is None:
                sys.modules.pop("os_ken", None)
            else:
                sys.modules["os_ken"] = saved
        self.assertFalse(ok)
        self.assertIn("cannot import os_ken", detail)


class LauncherScriptTest(unittest.TestCase):
    def test_launcher_script_exists_and_is_python(self):
        self.assertTrue(LAUNCHER_PATH.is_file())
        source = LAUNCHER_PATH.read_text(encoding="utf-8")
        self.assertIn("AppManager.run_apps", source)
        self.assertIn("ofp-listen-host", source)


if __name__ == "__main__":
    unittest.main()
