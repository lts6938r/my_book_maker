from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TranslationResponse:
    """
    Result of one external translation API request.
    """

    completion: Any
    key_id: str