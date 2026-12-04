import socket


def port_available(host: str, port: int) -> bool:
    """Return True when a TCP socket can bind to host:port.

    Starting a second bot copy used to end with a long uvicorn traceback about
    WinError 10048.  A short preflight check lets main.py print a readable
    "port is already in use" message instead.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
        return True
    except OSError:
        return False
