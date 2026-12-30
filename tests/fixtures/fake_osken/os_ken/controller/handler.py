CONFIG_DISPATCHER, MAIN_DISPATCHER, DEAD_DISPATCHER = "config", "main", "dead"


def set_ev_cls(ev_cls, dispatchers=None):
    def decorator(fn):
        return fn

    return decorator
