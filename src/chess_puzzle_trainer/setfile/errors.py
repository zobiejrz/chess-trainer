"""Error type for malformed or invalid `.wpset` data. See SPEC.md §3."""


class SetFileError(ValueError):
    """Raised when a set cannot be encoded or a file fails any check of SPEC §3."""
