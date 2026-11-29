"""Exception types. Each carries the process exit code the CLI should use."""


class ProvexError(Exception):
    """Base class for errors that should be reported to the user without a traceback."""

    exit_code = 3


class InputError(ProvexError):
    """Bad user input: invalid dates, not a git repository, bad config, missing token."""

    exit_code = 2


class GitError(ProvexError):
    """The git CLI failed in an unexpected way."""

    exit_code = 3


class GitHubError(ProvexError):
    """The GitHub API failed or refused a request."""

    exit_code = 3

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # HTTP status, when the API answered with an error
