"""TLS verification against the bundled Freebox root CAs."""

from __future__ import annotations

import ssl
from functools import lru_cache


@lru_cache(maxsize=4)
def freebox_ssl_context(cafile: str) -> ssl.SSLContext:
    """An SSL context that trusts the Freebox root CAs (and only the system +
    those). Used for verified HTTPS to the box.

    The chain and the host name are checked as usual. Only ``VERIFY_X509_STRICT`` is
    turned off: Python 3.13 made it the default, and it rejects the certificate the box
    presents, which carries no Authority Key Identifier.
    """
    context = ssl.create_default_context(cafile=cafile)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context
