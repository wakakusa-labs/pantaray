"""The immutable text presented to the independent Suggestion reviewer."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VerifiedSuggestionFile:
    filename: str
    content: bytes
