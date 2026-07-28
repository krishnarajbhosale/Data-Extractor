"""JAIKO proforma-invoice extractor.

Layer 1 (deterministic) is the only path into the trusted output. Layer 2 (local Ollama
vision) is an optional second witness on borderline rows and can never approve a number
on its own.
"""

__version__ = "0.1.0"
