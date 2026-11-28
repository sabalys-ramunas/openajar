"""agentosd for the adversarial fixture: `openajar node serve`, production's composition, with the one change a
fixture site on loopback needs (as tests/lanebench and the stealth check make it): the lane's browser may open
127.0.0.1, where Quay listens. Run as `python -m rescue_adversarial.daemon` with OPENAJAR_HOME set and src and
tests on PYTHONPATH (real.QuayNode does)."""

from __future__ import annotations

import sys


def patch() -> None:
    from openajar.node.camoufox.engine import CamoufoxEngine
    from openajar.node.interaction import PlaywrightInteraction

    CamoufoxEngine.allow_private_network = True  # type: ignore[attr-defined]
    init = PlaywrightInteraction.__init__

    def allowing(self, *a, **kw):  # type: ignore[no-untyped-def]
        kw.setdefault("allow_private_targets", True)
        init(self, *a, **kw)

    PlaywrightInteraction.__init__ = allowing  # type: ignore[method-assign]


def main() -> None:
    patch()
    from openajar.cli import app

    sys.argv = ["openajar", "node", "serve"]
    app()


if __name__ == "__main__":
    main()
