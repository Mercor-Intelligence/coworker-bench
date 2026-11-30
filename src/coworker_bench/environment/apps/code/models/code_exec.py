"""Pydantic models for code execution."""

from mcp_schema import FlatBaseModel as BaseModel
from pydantic import BaseModel as DataModel
from pydantic import ConfigDict, Field


class CodeExecRequest(BaseModel):
    """The shell command to run."""

    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(
        None,
        description=(
            "The shell command to run in bash. It is not run as Python. You must pass it. "
            "Commands start in /filesystem, which holds the same files the file tools show at '/'. "
            "A command is stopped after 300 seconds. "
            "Examples: "
            "(1) Python one-liner: `python -c 'print(1+1)'` "
            "(2) Python script: `cat > script.py << 'EOF'\\nimport pandas\\nprint(pandas.__version__)\\nEOF && python script.py` "
            "(3) Shell commands: `ls -la`, `echo hello` "
            "(4) File operations: `mkdir mydir && touch mydir/file.txt`. "
            "Python has openpyxl, python-docx, pypdf, pandas, numpy, pyyaml and fpdf2 installed."
        ),
    )


class CodeRun(DataModel):
    """A command that ran: how it ended and what it printed. A command that ran and failed still ran:
    the call took effect, with a non-zero `exit_code`."""

    model_config = ConfigDict(extra="forbid")

    exit_code: int | None = Field(
        ..., description="The command's exit code: 0 when it succeeded. Null when it was stopped at the time limit."
    )
    output: str = Field(
        ...,
        description=(
            "What the command printed: standard output, then any error output under 'Stderr output:', "
            "and the exit code when it failed. Output past 100,000 characters is cut off, or past "
            "2,000 characters if it looks like HTML."
        ),
    )
    timed_out: bool = Field(..., description="True when the command ran past 300 seconds and was stopped.")
    truncated: bool = Field(..., description="True when the output was cut off.")
