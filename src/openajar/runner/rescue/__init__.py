"""Rescue and repairs (docs/design/rescue.md): a run that waits at a broken step, the fix a rescuer
sends, and the repair that carries the fix back to the flow's source.

`patch` is the contract the rest builds on: the five operations a fix becomes, `apply` (pure), the
rebase onto a newer version, and the checks that keep a fix to where a step finds its element and
what stands in the way.
"""
