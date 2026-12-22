"""Fuzzing the composed API from the OpenAPI document it publishes.

``installation`` builds a synthetic vault and puts it back after each request,
``generation`` turns an operation and a seed into requests, ``rules`` judges the
answers, and ``campaign`` runs them within a time budget. The tests that drive it
are in ``tests/integration/main/test_api_schema.py``.
"""
