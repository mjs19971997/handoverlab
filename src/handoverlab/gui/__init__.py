# SPDX-License-Identifier: MIT
"""Browser dashboard (optional extra ``gui``): ``pip install handoverlab[gui]``, then ``handoverlab gui``.

The dashboard runs on your own computer: ``handoverlab gui`` starts a local
Streamlit server (http://127.0.0.1:8501, or the next free port) and opens it in the browser.
No account, server or domain is needed.  It lets you choose a scenario
(street grid or open area, speed profile, carrier frequency, path loss,
users, run length, seeds) and up to four handover rules with their
parameters, runs them with a progress bar, shows the users moving on the
layout coloured by their serving cell, charts of handovers, failures and
rate, a table of metrics, and offers the results (CSV, JSON, event logs,
traces), the figures (PNG) and an experiment file for ``handoverlab run``
as downloads.

Only :mod:`handoverlab.gui.app` imports Streamlit; the logic behind it
(:mod:`handoverlab.gui.logic`) needs NumPy and matplotlib only, and the core
package does not depend on either.
"""
from __future__ import annotations

import os
import sys
from typing import List, Optional, Sequence

from .ports import DEFAULT_PORT, PortError, browser_host, choose_port

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
DEFAULT_ADDRESS = "127.0.0.1"


def streamlit_args(port: int = DEFAULT_PORT, headless: bool = False, address: str = DEFAULT_ADDRESS,
                   extra: Sequence[str] = ()) -> List[str]:
    """Command-line arguments of ``streamlit run`` for the dashboard; ``extra`` options come last and win."""
    return ["run", APP, "--server.port", str(int(port)), "--server.address", address,
            "--server.headless", "true" if headless else "false", "--browser.gatherUsageStats", "false",
            "--theme.base", "light", "--global.developmentMode", "false",
            "--client.toolbarMode", "minimal"] + list(extra)


def _option(extra: Sequence[str], name: str) -> Optional[str]:
    """Value of a Streamlit option in ``extra`` (``--name value`` or ``--name=value``), None if it is not there."""
    value = None
    for i, a in enumerate(extra):
        if a == name:
            value = extra[i + 1] if i + 1 < len(extra) else ""
        elif a.startswith(name + "="):
            value = a[len(name) + 1:]
    return value


def dashboard_url(port: int, address: str = DEFAULT_ADDRESS, extra: Sequence[str] = ()) -> str:
    """The address to open in the browser."""
    host = browser_host(address)
    base = (_option(extra, "--server.baseUrlPath") or "").strip("/")
    return "%s://%s:%d%s" % ("https" if _option(extra, "--server.sslCertFile") else "http",
                             "[%s]" % host if ":" in host else host, port, "/" + base if base else "")


def launch(port: Optional[int] = None, headless: bool = False, address: str = DEFAULT_ADDRESS,
           argv: Optional[List[str]] = None, extra: Sequence[str] = ()) -> int:
    """Start the dashboard server in this process (blocks until it is stopped with Ctrl+C).

    Without ``port`` it uses 8501 or, if that cannot be opened, the next free port.  ``extra`` holds more options
    of ``streamlit run``; ``argv`` replaces all arguments of Streamlit (nothing is checked then).
    """
    try:
        from streamlit.web import cli as stcli
    except ImportError as e:
        print("error: the dashboard needs Streamlit and matplotlib: pip install \"handoverlab[gui]\" (%s)" % e,
              file=sys.stderr)
        return 2
    if argv is None:
        for name, own in (("--server.port", "--port"), ("--server.address", "--address")):
            if _option(extra, name) is not None:
                print("error: use %s instead of %s" % (own, name), file=sys.stderr)
                return 2
        try:
            port, note = choose_port(port, address)
        except PortError as e:
            print("error: %s" % e, file=sys.stderr)
            return 2
        if note:
            print(note, flush=True)
        if not address.startswith("unix:"):
            print("Dashboard: %s (stop it with Ctrl+C)" % dashboard_url(port, address, extra), flush=True)
        argv = streamlit_args(port, headless, address, extra)
    sys.argv = ["streamlit"] + argv
    try:
        stcli.main()
    except SystemExit as e:                                   # click ends with SystemExit
        return int(e.code or 0)
    return 0


__all__ = ["APP", "dashboard_url", "launch", "streamlit_args"]
