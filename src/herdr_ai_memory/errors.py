"""User-facing failures with safe CLI rendering."""


class PluginError(Exception):
    """Represent an expected plugin failure with an optional diagnostic code.

    Usage example: ``raise PluginError("database missing", code="missing_database")``.
    """

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code

