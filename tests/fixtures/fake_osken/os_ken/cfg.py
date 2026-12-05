"""Fake os_ken.cfg: CONF(args=[...]) stores the two listener options."""


class _Conf:
    ofp_listen_host = "0.0.0.0"
    ofp_tcp_listen_port = 6653

    def __call__(self, args=None, **_kwargs):
        args = list(args or [])
        for flag, attr, cast in (
            ("--ofp-listen-host", "ofp_listen_host", str),
            ("--ofp-tcp-listen-port", "ofp_tcp_listen_port", int),
        ):
            if flag in args:
                setattr(self, attr, cast(args[args.index(flag) + 1]))


CONF = _Conf()
