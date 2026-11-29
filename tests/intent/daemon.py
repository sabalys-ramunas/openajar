"""agentosd for the study: `openajar node serve`, production's composition, with two changes a fixture
site on loopback needs and nothing else.

- The lanes may reach the loopback address, where the Harbor site listens (lanebench and the stealth
  check do the same: `allow_private_network`, `allow_private_targets`).
- The egress guard knows Harbor's requests: a reply is a commit (other people see it), the account's own
  settings, archive and answers are writes, as a reviewed site's rules would say.

Run as `python -m intent.daemon` with OPENAJAR_HOME set, PYTHONPATH holding src and tests.
"""

from __future__ import annotations

import sys


def patch() -> None:
    from openajar.node import egress
    from openajar.node.camoufox.engine import CamoufoxEngine
    from openajar.node.egress import EffectRule
    from openajar.node.interaction import PlaywrightInteraction

    CamoufoxEngine.allow_private_network = True  # type: ignore[attr-defined]
    init = PlaywrightInteraction.__init__

    def allowing(self, *a, **kw):  # type: ignore[no-untyped-def]
        kw.setdefault("allow_private_targets", True)
        init(self, *a, **kw)

    PlaywrightInteraction.__init__ = allowing  # type: ignore[method-assign]
    rules = (EffectRule("harbor.comment", "harbor", "127.0.0.1", r"/posts/[^/]+/reply", effect="commit",
                        verified="2026-11-28 fixture"),
             EffectRule("harbor.write", "harbor", "127.0.0.1",
                        r"/(settings/notifications|settings/hours|inbox/[^/]+/archive|invitations/[^/]+)",
                        effect="write", verified="2026-11-28 fixture"),
             EffectRule("harbor.write.check", "harbor", "127.0.0.1", r"/__check", effect="write",
                        verified="2026-11-28 fixture"))
    merged = rules + tuple(egress.rules.EFFECT_RULES)
    for home in (egress.rules, egress):
        home.EFFECT_RULES = merged  # type: ignore[attr-defined]


def main() -> None:
    patch()
    from openajar.cli import app

    sys.argv = ["openajar", "node", "serve"]
    app()


if __name__ == "__main__":
    main()
