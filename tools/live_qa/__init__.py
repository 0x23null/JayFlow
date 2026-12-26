"""Credential-free cloud-only private Windows live-model QA harness.

Public CI runs offline unit tests and --mode stub checks only. Live Gemini calls
are strictly gated to an explicit private environment with a spend-capped key.
"""
