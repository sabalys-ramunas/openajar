"""Runs on an environment's machine, never on the node: the keyboard and the hand on its browser's screen.

The control script (vmbrowser_ctl.py) starts it with the browser and stops it with it; the node sends this file
with the launch (openajar.environments.vmkeys.request), as it sends the control script, so the machine never
runs an older copy. Its arguments: the screen's layout, its socket, the file its characters go to once it
listens, and the other layouts it may type on.

The keyboard: the screen gets the browser's language's layout, and this presses the keys for the characters it
types, through XTest, for the node's relay on a socket of its own: one line "<code point> <hold ms>" in, "ok"
or "no" out. Only characters past ASCII (the rest stay on Playwright). A letter the screen's layout has no key
for is typed on another layout that has it, as the screen's second one ("plan <code point>..." before a text
picks the one that types the most of it).

The hand, for a click Playwright's input cannot make (a check's checkbox in a frame Playwright does not reach:
openajar.node.interaction.checks): "glide <x0> <y0> <x1> <y1> <ms>" puts the pointer at x0, y0 when it is
elsewhere and moves it along a hand's curve to x1, y1 in about ms; "press <hold ms>" presses and releases the
left button; "key <name> <hold ms>" presses Down, Up, Return or Escape, for a dropdown's own open list, which
takes real keys only. The timing is kept here, on the machine, not over the connection.

Standard library only (ctypes on libX11, libXtst and libxkbcommon).
"""

import ctypes
import json
import math
import os
import random
import socket
import subprocess
import sys
import time

NAMED_KEYS = ("Down", "Up", "Return", "Escape")


def setxkbmap(layouts):
    return subprocess.run(["setxkbmap", "-layout", layouts], timeout=15, check=False).returncode == 0


class Screen:
    """The X screen through libX11 and libXtst: its keyboard map, and keys, the pointer and its button as real
    X input."""

    def __init__(self):
        x11, xtst, xkb = (ctypes.CDLL(n) for n in ("libX11.so.6", "libXtst.so.6", "libxkbcommon.so.0"))
        x11.XOpenDisplay.restype, x11.XOpenDisplay.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
        x11.XGetKeyboardMapping.restype = ctypes.POINTER(ctypes.c_ulong)
        x11.XGetKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        x11.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        x11.XKeysymToKeycode.restype, x11.XKeysymToKeycode.argtypes = ctypes.c_ubyte, [ctypes.c_void_p, ctypes.c_ulong]
        x11.XFlush.argtypes = x11.XFree.argtypes = [ctypes.c_void_p]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XkbLockGroup.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        x11.XDefaultRootWindow.restype, x11.XDefaultRootWindow.argtypes = ctypes.c_ulong, [ctypes.c_void_p]
        x11.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, *[ctypes.c_void_p] * 7]
        xkb.xkb_keysym_to_utf32.restype, xkb.xkb_keysym_to_utf32.argtypes = ctypes.c_uint32, [ctypes.c_uint32]
        x11.XStringToKeysym.restype, x11.XStringToKeysym.argtypes = ctypes.c_ulong, [ctypes.c_char_p]
        self.x11, self.xtst, self.xkb = x11, xtst, xkb
        self.d = x11.XOpenDisplay(None)
        if not self.d:
            sys.exit("cannot open the display")
        lo, hi = ctypes.c_int(), ctypes.c_int()
        x11.XDisplayKeycodes(self.d, ctypes.byref(lo), ctypes.byref(hi))
        self.lo, self.n = lo.value, hi.value - lo.value + 1
        self.shift, self.level3 = x11.XKeysymToKeycode(self.d, 0xffe1), x11.XKeysymToKeycode(self.d, 0xfe03)

    def letters(self, columns, known=()):
        """{code point: (keycode, modifier keycodes)} of the characters past ASCII in these columns of the core
        keyboard map (`columns`: (column, modifiers) pairs), the first key of each, without those in `known`."""
        self.sync()
        per = ctypes.c_int()
        syms = self.x11.XGetKeyboardMapping(self.d, self.lo, self.n, ctypes.byref(per))
        found = {}
        for i in range(self.n):
            for col, mods in columns:
                sym = syms[i * per.value + col] if col < per.value else 0
                cp = self.xkb.xkb_keysym_to_utf32(sym) if sym else 0
                if cp > 127 and cp not in found and cp not in known and all(mods):
                    found[cp] = (self.lo + i, mods)
        self.x11.XFree(syms)
        return found

    def sync(self):
        self.x11.XSync(self.d, 0)

    def key(self, code, down):
        self.xtst.XTestFakeKeyEvent(self.d, code, 1 if down else 0, 0)
        self.x11.XFlush(self.d)

    def group(self, index):
        self.x11.XkbLockGroup(self.d, 0x100, index)  # the core keyboard's layout: 0 its own, 1 its second
        self.sync()

    def named(self, name, hold):
        """Press and release a key by its name (Down, Return): for a list the browser itself has open, which
        takes real keys only."""
        if name not in NAMED_KEYS:
            raise ValueError(name)
        code = self.x11.XKeysymToKeycode(self.d, self.x11.XStringToKeysym(name.encode()))
        if not code:
            raise ValueError(name)
        self.key(code, True)
        time.sleep(hold)
        self.key(code, False)
        self.sync()

    def pointer(self):
        w, i = ctypes.c_ulong(), ctypes.c_int()
        xs, ys, m = ctypes.c_int(), ctypes.c_int(), ctypes.c_uint()
        self.x11.XQueryPointer(self.d, self.x11.XDefaultRootWindow(self.d), ctypes.byref(w), ctypes.byref(w),
                               ctypes.byref(xs), ctypes.byref(ys), ctypes.byref(i), ctypes.byref(i), ctypes.byref(m))
        return xs.value, ys.value

    def move(self, x, y):
        self.xtst.XTestFakeMotionEvent(self.d, -1, int(x), int(y), 0)
        self.x11.XFlush(self.d)

    def button(self, down):
        self.xtst.XTestFakeButtonEvent(self.d, 1, 1 if down else 0, 0)
        self.sync()


class Keyboard:
    """The screen's layout and the others it may type on. A letter the screen's layout has no key for (Lithuanian
    text at a German exit) is typed as a person with two layouts types it: on the layout that has it, as the
    screen's second one, with the keyboard switched to it for that key. So each other layout is read once, as
    second to the screen's own: its letters on their keys (plain and with Shift). A page cannot see the switch,
    only the key: `ą` from Digit1."""

    def __init__(self, screen, layout, others):
        self.screen, self.first = screen, layout or "us"
        if not setxkbmap(self.first):
            sys.exit("setxkbmap could not set the layout " + self.first)
        s = screen
        # the core map's columns: plain, Shift, (the second layout's two), AltGr, AltGr and Shift
        self.table = s.letters(((0, ()), (1, (s.shift,)), (4, (s.level3,)), (5, (s.shift, s.level3))))
        self.second = {}
        for o in others:
            if o and o != self.first and setxkbmap(self.first + "," + o):
                found = s.letters(((2, ()), (3, (s.shift,))), self.table)
                if found:
                    self.second[o] = found
        if self.second:
            setxkbmap(self.first)
        self.paired = None  # the second layout the screen has now

    def chars(self):
        return "".join(chr(c) for c in {*self.table, *(c for found in self.second.values() for c in found)})

    def pair(self, o):
        if o != self.paired:
            if not setxkbmap(self.first + "," + o):
                return False
            self.screen.sync()
            self.paired = o
        return True

    def plan(self, cps):
        """The one second layout that types the most of a text's letters the screen's own cannot."""
        need = {c for c in cps if c not in self.table}
        best = max(self.second, key=lambda o: len(need & self.second[o].keys()), default=None)
        if best is not None and need & self.second[best].keys():
            self.pair(best)

    def where(self, cp):
        """(keycode, modifiers, layout: 0 the screen's own, 1 its second) for a character; KeyError for none."""
        if cp in self.table:
            return (*self.table[cp], 0)
        o = self.paired if self.paired in self.second and cp in self.second[self.paired] else None
        o = o or next((o for o in self.second if cp in self.second[o]), None)
        if o is None or not self.pair(o):
            raise KeyError(cp)
        return (*self.second[o][cp], 1)

    def press(self, cp, hold):
        code, mods, group = self.where(cp)
        s = self.screen
        if group:
            s.group(group)
        for m in mods:  # Shift or AltGr goes down before its letter and comes up after it, as under a hand
            s.key(m, True)
            time.sleep(random.uniform(0.04, 0.11))
        s.key(code, True)
        time.sleep(hold)
        s.key(code, False)
        for m in reversed(mods):
            time.sleep(random.uniform(0.015, 0.05))
            s.key(m, False)
        if group:
            s.group(0)
        s.sync()


def glide(screen, x0, y0, x1, y1, ms):
    """The pointer leaves from where the page last saw it, along a curve that bows a little, slow at both ends."""
    if screen.pointer() != (x0, y0):
        screen.move(x0, y0)
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / dist, dx / dist
    b1, b2 = random.uniform(-0.15, 0.15) * dist, random.uniform(-0.1, 0.1) * dist
    c1 = (x0 + dx * 0.3 + nx * b1, y0 + dy * 0.3 + ny * b1)
    c2 = (x0 + dx * 0.7 + nx * b2, y0 + dy * 0.7 + ny * b2)
    steps, began, last = max(4, int(ms / 12)), time.monotonic(), None
    for k in range(1, steps + 1):
        u = k / steps
        t = u * u * u * (10 - 15 * u + 6 * u * u)
        v = 1 - t
        p = (round(v ** 3 * x0 + 3 * v * v * t * c1[0] + 3 * v * t * t * c2[0] + t ** 3 * x1),
             round(v ** 3 * y0 + 3 * v * v * t * c1[1] + 3 * v * t * t * c2[1] + t ** 3 * y1))
        if k == steps:
            p = (x1, y1)
        if p != last:
            screen.move(*p)
            last = p
        wait = began + u * ms / 1000 - time.monotonic()
        if wait > 0:
            time.sleep(wait)


def answer(screen, keyboard, words):
    """One line of the node's: the hand's glide or press, a text's plan, or a key. Raises for a line it cannot do."""
    name = words[0] if words else b""
    if name == b"glide" and len(words) == 6:
        x0, y0, x1, y1 = (int(float(w)) for w in words[1:5])
        glide(screen, x0, y0, x1, y1, min(max(float(words[5]), 50.0), 3000.0))
    elif name == b"press" and len(words) == 2:
        screen.button(True)
        time.sleep(min(max(float(words[1]), 20.0), 500.0) / 1000)
        screen.button(False)
    elif name == b"plan":
        keyboard.plan({int(w) for w in words[1:]})
    elif name == b"key" and len(words) == 3:
        screen.named(words[1].decode(), min(max(float(words[2]), 20.0), 500.0) / 1000)
    elif len(words) == 2 and name not in (b"glide", b"press", b"key"):
        keyboard.press(int(words[0]), min(max(float(words[1]), 0.0), 1000.0) / 1000)
    else:
        raise ValueError(name)


def main(argv):
    layout, sock_path, table_path = argv[1], argv[2], argv[3]
    screen = Screen()
    keyboard = Keyboard(screen, layout, argv[4].split(",") if len(argv) > 4 else [])
    try:
        os.unlink(sock_path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX)
    old = os.umask(0o177)
    srv.bind(sock_path)
    os.umask(old)
    srv.listen(2)
    with open(table_path + ".tmp", "w") as f:
        json.dump(keyboard.chars(), f)
    os.replace(table_path + ".tmp", table_path)
    while True:
        conn, _ = srv.accept()
        io = conn.makefile("rwb", buffering=0)
        for line in io:
            try:
                answer(screen, keyboard, line.split())
                io.write(b"ok\n")
            except (ValueError, KeyError, IndexError, subprocess.SubprocessError):
                io.write(b"no\n")
        conn.close()


if __name__ == "__main__":  # run by vmbrowser_ctl on the machine, as `python3 -I -c <this file>`; never on import
    main(sys.argv)
