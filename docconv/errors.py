"""errors.py - the error type for problems we can explain to the user."""


class ConversionError(Exception):
    """A problem described in plain words, safe to show to the user.

    Any other kind of error is unexpected. The app reports those
    with a general message and prints details for the developer.
    """