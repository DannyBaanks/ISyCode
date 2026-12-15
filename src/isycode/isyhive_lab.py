"""Allowlisted verbs for the local two-office simulator only."""

import re


def parse_lab_command(line: str) -> tuple[str, dict[str, str | int]]:
    words = line.split(maxsplit=2)
    if len(words) == 1 and words[0] in {"link", "status", "unlink"}:
        return "isyco_" + words[0], {}
    if len(words) == 2 and words[0] == "accept" and re.fullmatch(r"[0-9]{6}", words[1]):
        return "isyco_accept", {"code": words[1]}
    if len(words) == 3 and words[0] == "send" and max(map(len, words[1:])) <= 500:
        return "isyco_send", {"ref": words[1], "title": words[2]}
    if len(words) >= 2 and re.fullmatch(r"[1-9][0-9]{0,14}", words[1]):
        if len(words) == 2 and words[0] == "claim":
            return "isyco_claim", {"id": int(words[1])}
        if len(words) == 3 and words[0] == "reply" and len(words[2]) <= 500:
            return "isyco_reply", {"id": int(words[1]), "result": words[2]}
    raise ValueError("/isyco link | accept CODE | status | send REF TITLE | claim ID | reply ID TEXT | unlink")
