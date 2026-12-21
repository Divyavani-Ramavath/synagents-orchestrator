"""The one exception type the Monitoring Agent raises."""


class MonitoringError(Exception):
    """A problem that means we have no trustworthy metrics to show.

    code     short, stable name that programs can check
    message  what went wrong, in plain words
    hint     what the user can do about it
    """

    def __init__(self, code: str, message: str, hint: str):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}
