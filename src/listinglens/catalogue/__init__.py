"""Import the historical sales catalogue into PostgreSQL."""

from .importer import ImportResult, initialize_catalogue

__all__ = ["ImportResult", "initialize_catalogue"]
