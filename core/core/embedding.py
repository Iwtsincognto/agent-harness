from dataclasses import dataclass
from math import isfinite

EMBEDDING_DIMENSIONS = 1024


@dataclass(frozen=True, slots=True)
class Embedding:
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.values, tuple):
            raise TypeError("embedding values must be a tuple")
        if len(self.values) != EMBEDDING_DIMENSIONS:
            raise ValueError(f"embedding must have {EMBEDDING_DIMENSIONS} dimensions")
        if not all(type(value) in (int, float) and isfinite(value) for value in self.values):
            raise ValueError("embedding values must be finite numbers")
        if not any(self.values):
            raise ValueError("embedding must contain a nonzero value")
