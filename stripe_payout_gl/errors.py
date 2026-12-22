"""User-facing input errors. Messages are printed as-is by the CLI."""


class InputError(Exception):
    """The export, settings, or chart of accounts cannot be used as given."""
