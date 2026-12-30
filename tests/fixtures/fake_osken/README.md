# Fake `os_ken` package (test fixture — NOT real OS-Ken)

A minimal stand-in for the `os_ken` import surface used by
`mapleleaf/controller.py` and `scripts/osken_launcher.py`. It lets the
offline suite launch the controller as a real subprocess (through the real
launcher, command line and environment contract) so that
`scripts/verify_controller_startup.py` itself is tested.

It speaks no OpenFlow and proves nothing about real OS-Ken 5.0.0 behaviour.
It is only ever put on `PYTHONPATH` by `tests/test_controller_startup.py`.
