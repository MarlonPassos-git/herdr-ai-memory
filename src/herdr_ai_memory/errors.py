"""User-facing failures with safe CLI rendering."""


class PluginError(Exception):
    """Represent an expected plugin failure.

    Usage example: ``raise PluginError("database missing")``.
    """

