"""Fake os_ken.lib.hub backed by daemon threads."""
import threading
import time


def spawn(fn, *args, **kwargs):
    thread = threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True)
    thread.start()
    return thread


def sleep(seconds):
    time.sleep(seconds)
