"""Query attribute extraction: catalog rules plus an optional fine-tuned span model.

`extract(query)` is the entry point the Flask layer uses. It answers with ranked
attribute assertions and the evidence behind each one; it never returns products.
"""
from .extract_hybrid import extract, model_available
from .family import classify as classify_family

__all__ = ["extract", "model_available", "classify_family"]
