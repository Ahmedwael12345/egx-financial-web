"""In-memory acquisition, validation, and canonical financial observations."""

from .acquisition import acquire_financials
from .gold import to_gold
from .silver import to_silver

__all__ = ["acquire_financials", "to_gold", "to_silver"]
