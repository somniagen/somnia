import os
import socket
import time

# ops metal lacks run on the cpu instead of failing, must be set before torch loads
os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")


def _wait_port(port: int, limit: float = 20) -> None:
    # a restarting server may still be shutting down on the same port
    end = time.time() + limit
    while time.time() < end:
        with socket.socket() as s:
            try:
                s.bind(("0.0.0.0", port))
                return
            except OSError:
                time.sleep(0.5)


def main() -> None:
    from . import updater

    updater.sync_pending()

    import uvicorn

    from . import config, net
    from .app import create_app

    tls = net.tls_files()
    kw = {}
    if tls:
        net.SCHEME = "https"
        kw = {"ssl_certfile": tls[0], "ssl_keyfile": tls[1]}
    port = config.settings().port
    _wait_port(port)
    server = uvicorn.Server(uvicorn.Config(create_app(), host="0.0.0.0", port=port, log_level="info", **kw))
    updater.attach(server)
    server.run()
    if updater.restart_requested():
        updater.respawn()


if __name__ == "__main__":
    main()
