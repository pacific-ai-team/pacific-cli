"""The ``pacific`` command line: a client of a Pacific server's public API.

It uploads documents, writes access policies, and attaches them to people and
agents. It signs in with an API key or in the
browser through the server's own OAuth broker, and keeps one profile per server
and identity (``pacific profile``).

A standalone project: it talks to the server only over HTTP and imports nothing
from ``pacific``. Its wire models are checked against the server's published
OpenAPI document by ``contract_test.py``.
"""
