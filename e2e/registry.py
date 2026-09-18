"""Scenario registry used by the E2E CLI."""

SCENARIOS: dict[str, object] = {}


def scenario(name: str):
    """Register one scenario function; example: ``@scenario("doctor")``."""
    def register(function):
        SCENARIOS[name] = function
        return function
    return register
