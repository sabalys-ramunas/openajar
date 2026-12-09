/**
 * Paste from this computer into the far browser while you drive it, with the keys you already use.
 *
 * Cmd+V (Ctrl+V off a Mac) types this computer's clipboard text into the lane, key by key, so every letter
 * arrives ("š", "ė", "€"). On a Mac, Cmd+C, Cmd+X and Cmd+A work as Ctrl inside the lane, because the lane is a
 * Linux browser. After a copy made in the lane, Cmd+V pastes the lane's own clipboard (Ctrl+V there) until this
 * page loses focus, the only time this computer's clipboard can change. The same rules as the node's own viewer
 * (src/openajar/node/viewer/assets/viewer.js).
 */
import { useEffect } from 'react';
import type RFB from '@novnc/novnc';
import { KEYSYM } from './keys';

/** Longer text is not typed key by key. */
export const PASTE_LIMIT = 5000;

const XK = { ControlL: 0xffe3, ControlR: 0xffe4, ShiftL: 0xffe1, AltL: 0xffe9, v: 0x76 };
const CMD_AS_CTRL: Record<string, number> = { KeyC: 0x63, KeyX: 0x78, KeyA: 0x61 };

const isMac = () => typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

/** The keys that type `text`: a line break as Shift+Enter (a new line, never a send), a tab as a space. */
export function pasteKeys(text: string): { keysym: number; shift?: boolean }[] {
  const out: { keysym: number; shift?: boolean }[] = [];
  for (const ch of text.replace(/\r\n?/g, '\n')) {
    const point = ch.codePointAt(0) ?? 0;
    if (ch === '\n') out.push({ keysym: KEYSYM.Enter, shift: true });
    else if (ch === '\t') out.push({ keysym: 0x20 });
    else if (point >= 0x20 && point !== 0x7f) out.push({ keysym: point < 0x100 ? point : 0x01000000 + point });
  }
  return out;
}

function typeInto(session: RFB, text: string) {
  for (const key of pasteKeys(text)) {
    if (key.shift) session.sendKey(XK.ShiftL, 'ShiftLeft', true);
    session.sendKey(key.keysym, null);
    if (key.shift) session.sendKey(XK.ShiftL, 'ShiftLeft', false);
  }
}

/**
 * While `driving`, keyboard paste on the live screen (inside `root`) goes to the lane. A text box of this page
 * pastes as usual. `onTooLong` hears of text over PASTE_LIMIT, which is not typed.
 */
export function useKeyboardPaste(
  root: React.RefObject<HTMLElement | null>,
  session: React.RefObject<RFB | null>,
  driving: boolean,
  onTooLong: () => void,
) {
  useEffect(() => {
    if (!driving) return;
    const mac = isMac();
    const cmd = { sent: false };
    let laneCopyAt = 0;
    let leftPageAt = Date.now();
    const onScreen = () => {
      const active = document.activeElement;
      return Boolean(root.current && active && root.current.contains(active) && active.tagName === 'CANVAS');
    };
    const liftCmd = (rfb: RFB) => {
      if (cmd.sent) rfb.sendKey(XK.AltL, 'AltLeft', false);
      cmd.sent = false;
    };
    const sendCtrl = (rfb: RFB, keysym: number, code: string) => {
      liftCmd(rfb);
      rfb.sendKey(XK.ControlL, 'ControlLeft', true);
      rfb.sendKey(keysym, code);
      rfb.sendKey(XK.ControlL, 'ControlLeft', false);
    };

    // Capture phase on window: before noVNC's keyboard handler, which would swallow the paste.
    const onKeyDown = (event: KeyboardEvent) => {
      const rfb = session.current;
      if (!rfb || !onScreen()) return;
      if (mac && (event.code === 'MetaLeft' || event.code === 'MetaRight')) {
        event.stopPropagation(); // not sent yet: Cmd+C is a copy, not the lane's Alt+C
        return;
      }
      const mod = mac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;
      const plain = mod && !event.altKey && !event.shiftKey;
      if (plain && event.code === 'KeyV') {
        event.stopPropagation(); // no preventDefault: the browser's own paste follows, and onPaste takes it
        return;
      }
      if (plain && (event.code === 'KeyC' || event.code === 'KeyX')) laneCopyAt = Date.now();
      if (!mac || !event.metaKey) return;
      if (plain && CMD_AS_CTRL[event.code]) {
        event.preventDefault();
        event.stopPropagation();
        sendCtrl(rfb, CMD_AS_CTRL[event.code]!, event.code);
        return;
      }
      if (!cmd.sent) {
        // any other Command combination reaches the lane as Alt, as it did before
        rfb.sendKey(XK.AltL, 'AltLeft', true);
        cmd.sent = true;
      }
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (!mac || (event.code !== 'MetaLeft' && event.code !== 'MetaRight')) return;
      if (session.current) liftCmd(session.current);
    };
    const onPaste = (event: ClipboardEvent) => {
      const rfb = session.current;
      if (!rfb || !onScreen()) return;
      event.preventDefault();
      if (laneCopyAt > leftPageAt) {
        sendCtrl(rfb, XK.v, 'KeyV'); // the lane's own copy is the newest one
        return;
      }
      const text = event.clipboardData?.getData('text/plain') ?? '';
      if (!text) return;
      liftCmd(rfb);
      if (!mac) {
        // the Ctrl of Ctrl+V is still down in the lane: typed under it, every letter would be a shortcut
        rfb.sendKey(XK.ControlL, 'ControlLeft', false);
        rfb.sendKey(XK.ControlR, 'ControlRight', false);
      }
      if (text.length > PASTE_LIMIT) {
        onTooLong();
        return;
      }
      typeInto(rfb, text);
    };
    const onBlur = () => {
      leftPageAt = Date.now();
      if (session.current) liftCmd(session.current);
    };
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('keyup', onKeyUp, true);
    document.addEventListener('paste', onPaste, true);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('keyup', onKeyUp, true);
      document.removeEventListener('paste', onPaste, true);
      window.removeEventListener('blur', onBlur);
    };
  }, [root, session, driving, onTooLong]);
}
