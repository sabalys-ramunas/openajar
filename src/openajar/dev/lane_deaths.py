"""A fake lane's browser process dying, as the node's does (openajar.node.lanes.launch): the next call into the lane
starts it on a new tab, counts the restart (browser_restarted) and keeps the address the dead tab was on
(browsers_list's was_on). FakeLaneManager takes it in; tests and the paths replay kill a lane with kill()."""

from __future__ import annotations

from collections import Counter
from typing import Any


class Deaths:
    pages: dict[str, Any]

    def kill(self, lane_id: str) -> None:
        """The browser process dies: the next call into the lane starts it on a new tab and counts it, as the node does."""
        self.__dict__.setdefault("dead", set()).add(lane_id)

    def _revive(self, info: Any) -> None:
        if info.spec.id in self.__dict__.get("dead", ()):
            self.__dict__["dead"].discard(info.spec.id)
            url = str(getattr(self.pages.pop(info.spec.id, None), "url", "") or "")
            self.__dict__.setdefault("was_on", {})[info.spec.id] = url if url and not url.startswith("about:") else None
            self.__dict__.setdefault("restart_counts", Counter())[info.spec.id] += 1

    def restarts(self, lane_id: str) -> int:
        return self.__dict__.get("restart_counts", Counter())[lane_id]

    def page_before_restart(self, lane_id: str) -> str | None:
        return self.__dict__.get("was_on", {}).get(lane_id)
