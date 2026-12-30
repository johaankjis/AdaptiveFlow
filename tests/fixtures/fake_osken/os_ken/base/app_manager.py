"""Fake os_ken.base.app_manager: instantiate apps, listen, block."""
import importlib
import socket
import time

from os_ken import cfg


class OSKenApp:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        return None


class AppManager:
    @staticmethod
    def run_apps(app_lists):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((cfg.CONF.ofp_listen_host, int(cfg.CONF.ofp_tcp_listen_port)))
        sock.listen(8)
        apps = []
        for name in app_lists:
            module = importlib.import_module(name)
            for obj in vars(module).values():
                if (
                    isinstance(obj, type)
                    and issubclass(obj, OSKenApp)
                    and obj is not OSKenApp
                    and obj.__module__ == module.__name__
                ):
                    apps.append(obj())
        for app in apps:
            app.start()
        while True:
            time.sleep(3600)
