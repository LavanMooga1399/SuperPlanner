"""Pure eDHR assembly (M10-DESIGN 0.1, 4.1): sections from one snapshot -> content, section hashes, content hash
and exceptions.

`content_sha256` = sha256 of the canonical JSON of the eleven source sections plus the `review` section; `review`
holds the exception list (code, severity, fingerprint, reference) - derived from the sources, so the hash moves only
when the sources move (dispositions and signatures live in their own rows and in the signed snapshot). The record's
own `dhr` hold is not part of the `holds` section (releasing it must not change the record).
"""

from __future__ import annotations

from typing import Any

from ..esig.content import content_hash, plain
from .exceptions import Rules, evaluate
from .model import SECTIONS


def section_hashes(content: dict[str, Any]) -> dict[str, str]:
    return {k: content_hash(content[k]) for k in SECTIONS}


def assemble(sections: dict[str, Any], rules: Rules, post_release_of: dict[str, Any] | None = None
             ) -> tuple[dict[str, Any], dict[str, str], str, list[dict[str, Any]]]:
    """(content, section_hashes, content_sha256, exceptions) of the source sections (all but `review`)."""
    content = plain({k: sections[k] for k in SECTIONS if k != "review"})
    exc = evaluate(content, rules, post_release_of)
    content["review"] = {"exceptions": [{"code": x["code"], "severity": x["severity"], "fingerprint": x["fingerprint"],
                                         "ref_type": x["ref_type"], "ref_id": x["ref_id"]} for x in exc]}
    hashes = section_hashes(content)
    return content, hashes, content_hash(content), exc


def ranges(serials: list[str]) -> list[list[str]]:
    """Consecutive numeric-suffix runs of sorted serials: [[first, last], ...] (serials as ranges, 5)."""
    import re

    out: list[list[str]] = []
    prev: tuple[str, int, int] | None = None          # (prefix, number, width)
    for sn in sorted(serials):
        m = re.fullmatch(r"(.*?)(\d+)", sn)
        cur = (m.group(1), int(m.group(2)), len(m.group(2))) if m else (sn, -2, 0)
        if prev is not None and out and cur[0] == prev[0] and cur[2] == prev[2] and cur[1] == prev[1] + 1:
            out[-1][1] = sn
        else:
            out.append([sn, sn])
        prev = cur
    return out


__all__ = ["assemble", "ranges", "section_hashes"]
