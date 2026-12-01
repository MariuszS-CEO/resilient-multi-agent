"""Failures raised by simulated tools."""


class SimulatedAPIError(Exception):
    """A tool call failed the way a remote API would.

    Workers catch this and record it. The graph keeps running so the recovery
    router can retry, switch lanes, or replan.
    """

    def __init__(
        self,
        tool: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.tool = tool
        self.status_code = status_code
        self.retryable = retryable
