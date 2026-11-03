"""Query attribute extraction: catalog rules plus an optional fine-tuned span model.

`extract(query)` is the entry point the Flask layer uses. It answers with ranked
attribute assertions and the evidence behind each one; it never returns products.
"""
from .extract_hybrid import (extract, model_available, models_available, spell_units,
                             trained_families)
from .family import classify as classify_family
from .train import family_names

__all__ = ["extract", "model_available", "models_available", "spell_units", "trained_families",
           "classify_family", "family_names"]
