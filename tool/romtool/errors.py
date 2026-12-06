"""Typed failures. The CLI turns these into one actionable line, never a traceback."""


class RomToolError(Exception):
    """Base error: message is shown to the user verbatim."""


class ToolMissing(RomToolError):
    """A required external binary is absent or does not run."""


class UnknownImage(RomToolError):
    """The file is not an image kind this build understands."""


class MetadataMissing(RomToolError):
    """The per-partition config trio needed for repack is incomplete."""


class ExternalToolFailed(RomToolError):
    """An external binary exited nonzero; carries its captured tail."""

    def __init__(self, tool: str, code: int, tail: str) -> None:
        self.tool = tool
        self.code = code
        self.tail = tail
        detail = tail.strip()
        message = f"{tool} exited with code {code}"
        if detail:
            message += chr(10) + "  " + detail.replace(chr(10), chr(10) + "  ")
        super().__init__(message)
