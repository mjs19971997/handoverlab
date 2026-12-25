# SPDX-License-Identifier: MIT
"""Choice of the dashboard port: test it before Streamlit starts, name the real cause when it cannot be used.

Streamlit reports every port it cannot open as "not available".  Two different causes hide behind that message:
another program uses the port, or the operating system does not hand it out (Windows reserves whole port ranges for
Hyper-V, WSL and Docker and answers with WinError 10013).  :func:`choose_port` tells them apart.  Without a requested
port it takes 8501 or, when that cannot be opened, the next free one.
"""
from __future__ import annotations

import errno
import os
import socket
import sys
from typing import Optional, Tuple

DEFAULT_PORT = 8501
#: the development port of Streamlit: up to version 1.40 a page served from it connects to port 8501 instead
STREAMLIT_DEV_PORT = 3000
SEARCH = 20                                    # ports tried after the default one before the system picks a port
#: ports from 1024 that browsers refuse to open; never picked automatically
BROWSER_BLOCKED = frozenset((1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667,
                             6668, 6669, 6679, 6697, 10080))
SHOW_RESERVED = "netsh interface ipv4 show excludedportrange protocol=tcp"

_WSAEACCES = 10013


class PortError(Exception):
    """The dashboard cannot listen on the requested address and port; the text is the message for the user."""


def _bind(address: str, port: int) -> int:
    """Open ``address:port`` the way Streamlit does, close it again and return the port (OSError if impossible)."""
    v6 = ":" in address
    with socket.socket(socket.AF_INET6 if v6 else socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":                    # on Windows this option would hide a port in use
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if v6:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        s.bind((address, port))
        return int(s.getsockname()[1])


def _probe(address: str, port: int) -> Optional[OSError]:
    """None if the port is free, else the error."""
    try:
        _bind(address, port)
    except OSError as e:
        return e
    # Windows and macOS let one program listen on 127.0.0.1 and another on all addresses with the same port:
    # the dashboard would then take over the page of the other program.
    if sys.platform in ("win32", "darwin") and address not in ("0.0.0.0", "::"):
        for wildcard in ("0.0.0.0", "::"):
            try:
                _bind(wildcard, port)
            except OSError as e:
                if e.errno == errno.EADDRINUSE:
                    return e
    return None


def _answers(address: str, port: int) -> bool:
    """True if a program accepts connections on the port."""
    try:
        with socket.create_connection((browser_host(address), port), timeout=1.0):
            return True
    except OSError:
        return False


def _is_address_error(error: OSError) -> bool:
    return isinstance(error, socket.gaierror) or error.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT)


def _cause(error: OSError, address: str, port: int) -> Tuple[str, str]:
    """Kind of the problem (used, reserved, rights or other) and its description, to be read after "port N"."""
    if error.errno == errno.EADDRINUSE:
        return "used", "is in use by another program"
    if error.errno == errno.EACCES:
        if _answers(address, port):            # Windows also reports 10013 for a port opened for exclusive use
            return "used", "is in use by another program"
        if getattr(error, "winerror", None) == _WSAEACCES:
            return "reserved", "is reserved by Windows (WinError 10013)"
        return "rights", "needs administrator rights (%s)" % (error.strerror or error)
    return "other", "cannot be opened (%s)" % (error.strerror or error)


def _address_message(address: str, error: OSError) -> str:
    return "cannot listen on the address %s (%s); use --address 127.0.0.1" % (address, error.strerror or error)


def _free_port(address: str) -> int:
    """A free port picked by the system, without the ports that do not work in a browser."""
    for _ in range(50):
        port = _bind(address, 0)
        if port != STREAMLIT_DEV_PORT and port not in BROWSER_BLOCKED:
            return port
    raise PortError("no free port found; name one with --port")


def choose_port(port: Optional[int], address: str) -> Tuple[int, Optional[str]]:
    """The port to use and, if it is not the default one, a line that says why.

    ``port`` None: 8501 or the next free port.  ``port`` 0: any free port.  Any other port is used as it is; a
    :class:`PortError` tells why it cannot be.
    """
    if port is not None and not 0 <= port <= 65535:
        raise PortError("port %d does not exist; ports go from 1 to 65535" % port)
    if port == STREAMLIT_DEV_PORT:
        raise PortError("port %d cannot be used: Streamlit keeps it for its development mode, and with Streamlit "
                        "1.40 or older the browser then connects to port %d instead (\"Connection failed\").\n"
                        "Use another port, for example --port 9000, or leave --port out."
                        % (port, DEFAULT_PORT))
    if address.startswith("unix:"):            # no port; left to Streamlit
        return port or DEFAULT_PORT, None
    error = _probe(address, DEFAULT_PORT if port is None else port)
    if error is None and port != 0:
        return DEFAULT_PORT if port is None else port, None
    if error is not None and _is_address_error(error):
        raise PortError(_address_message(address, error))
    if port:
        kind, why = _cause(error, address, port)
        text = "port %d %s.\nUse another port, for example --port %d, or leave --port out: a free one is then found." \
            % (port, why, 9000 if port != 9000 else 9100)
        if kind == "reserved":
            text += "\nThe reserved ranges are listed by: " + SHOW_RESERVED
        raise PortError(text)
    near = range(DEFAULT_PORT + 1, DEFAULT_PORT + 1 + SEARCH) if port is None else ()
    try:
        free = next((p for p in near if _probe(address, p) is None), None) or _free_port(address)
    except OSError as e:
        raise PortError("no free port found on %s (%s)" % (address, e.strerror or e))
    if error is None:                          # port 0
        return free, None
    return free, "port %d %s; using port %d instead" % (DEFAULT_PORT, _cause(error, address, DEFAULT_PORT)[1], free)


def browser_host(address: str) -> str:
    """The address to open in the browser for a server that listens on ``address``."""
    return {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(address, address)
