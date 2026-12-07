"""The refusals the listing, search, tree and metadata tools give for a path they cannot serve."""

from app_kit.tool import Refusal
from world_contract.envelope import ErrorCode

_CODES: dict[str, ErrorCode] = {
    "access denied": "forbidden",
    "permission denied": "forbidden",
    "not found": "not_found",
    "not a directory": "wrong_state",
}


def path_refusal(reason: str, path: str) -> Refusal:
    return Refusal(_CODES[reason], f"{reason.capitalize()}: {path}")
