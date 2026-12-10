"""In-memory acquisition and validation of company financial statements."""

from .acquisition import acquire_financials
from .silver import to_silver

__all__ = ["acquire_financials", "to_silver"]
