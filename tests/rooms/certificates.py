"""Self-signed certificates for the TLS tests, made by the ``openssl`` command."""

from __future__ import annotations

import shutil
import ssl
import subprocess
from pathlib import Path

import pytest


def make_certificate(folder: Path) -> Path:
    """Write ``fullchain.pem`` and ``privkey.pem`` for ``localhost`` to a folder.

    Args:
        folder (Path): Where to write; the files there are replaced.

    Returns:
        Path: The same folder.
    """
    if shutil.which("openssl") is None:
        pytest.skip("the openssl command is not installed")
    subprocess.run(
        [
            *("openssl", "req", "-x509", "-nodes", "-days", "2"),
            *("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"),
            *("-subj", "/CN=localhost"),
            *("-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"),
            *("-keyout", str(folder / "privkey.pem")),
            *("-out", str(folder / "fullchain.pem")),
        ],
        check=True,
        capture_output=True,
    )
    return folder


def trusting(folder: Path) -> ssl.SSLContext:
    """Return a client context that trusts only the certificate of a folder.

    Args:
        folder (Path): The folder :func:`make_certificate` filled.

    Returns:
        ssl.SSLContext: The client's side of TLS.
    """
    return ssl.create_default_context(cafile=folder / "fullchain.pem")


__all__: list[str] = ["make_certificate", "trusting"]
