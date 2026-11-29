"""The words the rescue checks read (openajar.core.action_words holds them, so the lane's egress guard reads a URL's
path with the same lists: docs/design/rescue.md 13, round 7)."""

from openajar.core.action_words import (
    ATTACHES,
    CLOSES,
    COMMITS,
    DESTRUCTIVE,
    MONEY,
    VERIFICATION,
    attaches,
    closes_only,
    commits,
    destructive_words,
    money_words,
    normal,
    path_words,
    sends,
    twin,
    twin_key,
    verification_words,
)

__all__ = ["ATTACHES", "CLOSES", "COMMITS", "DESTRUCTIVE", "MONEY", "VERIFICATION", "attaches", "closes_only",
           "commits", "destructive_words", "money_words", "normal", "path_words", "sends", "twin", "twin_key",
           "verification_words"]
