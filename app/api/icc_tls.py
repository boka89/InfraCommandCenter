"""TLS client contexts.

Python 3.13 turned on OpenSSL's strict RFC 5280 checks by default. They refuse certificates without an
Authority Key Identifier, which is what Samba, older AD CS and most home-made CAs issue. ICC keeps the normal
verification (chain, host name, dates) and leaves only that extra strictness out.
ICC_CA_FILE adds a private CA for every connection ICC makes."""
import os
import ssl

CA_FILE = os.environ.get("ICC_CA_FILE", "")   # PEM bundle trusted on top of the public CAs
_create = ssl.create_default_context


def context(*a, **kw):
    ctx = _create(*a, **kw)
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    if CA_FILE:
        ctx.load_verify_locations(CA_FILE)
    return ctx


def install():
    """use it for urllib too (SSO, chat webhook, AI agent, metrics)"""
    ssl._create_default_https_context = context
