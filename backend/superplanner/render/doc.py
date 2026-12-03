"""Document blocks laid out by `render.pdf` (M10 5). Plain data, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Union


@dataclass(frozen=True)
class Heading:
    text: str
    level: int = 1


@dataclass(frozen=True)
class Para:
    text: str
    size: float = 9.0
    bold: bool = False


@dataclass(frozen=True)
class KeyValues:
    rows: list[tuple[str, str]]
    label_width: float = 0.32          # fraction of the text width


@dataclass(frozen=True)
class Table:
    columns: list[str]
    rows: list[list[str]]
    widths: list[float] | None = None  # fractions; equal when None
    size: float = 8.0


@dataclass(frozen=True)
class Signature:
    """A signature manifestation line ("Released by ... on ... - meaning: released")."""
    text: str


@dataclass(frozen=True)
class Modules:
    """A vector barcode: `matrix` rows of 0/1 modules (one row for linear symbols, drawn `height_mm` tall)."""
    matrix: list[list[int]]
    module_mm: float = 0.33
    height_mm: float | None = None
    hri: str | None = None
    quiet: int = 2


@dataclass(frozen=True)
class PageBreak:
    pass


@dataclass(frozen=True)
class Spacer:
    mm: float = 3.0


Block = Union[Heading, Para, KeyValues, Table, Signature, Modules, PageBreak, Spacer]


@dataclass
class Document:
    title: str
    plant: str
    number: str
    content_sha256: str
    created_at: datetime               # record time (PDF CreationDate)
    generated_at_local: str            # "2026-11-23 14:05:12 EST (UTC-05:00)"
    blocks: list[Block] = field(default_factory=list)
    version: int | None = None
    paper: Literal["letter", "a4"] = "letter"
    footer_note: str = "Generated from the electronic record; the electronic record is authoritative."
