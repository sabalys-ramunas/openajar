import { render } from '@testing-library/react';
import { useRef } from 'react';
import type RFB from '@novnc/novnc';
import { pasteKeys, PASTE_LIMIT, useKeyboardPaste } from './paste';

describe('pasteKeys', () => {
  it('types each letter, a line break as Shift+Enter and a tab as a space', () => {
    expect(pasteKeys('aš\r\n\t')).toEqual([
      { keysym: 0x61 },
      { keysym: 0x01000000 + 0x161 },
      { keysym: 0xff0d, shift: true },
      { keysym: 0x20 },
    ]);
  });
});

function Screen({ session, driving, onTooLong }: { session: RFB; driving: boolean; onTooLong: () => void }) {
  const root = useRef<HTMLDivElement>(null);
  const rfb = useRef<RFB | null>(session);
  useKeyboardPaste(root, rfb, driving, onTooLong);
  return (
    <div ref={root}>
      <canvas data-testid="screen" tabIndex={0} />
    </div>
  );
}

function paste(text: string) {
  const event = new Event('paste', { bubbles: true, cancelable: true }) as ClipboardEvent;
  Object.defineProperty(event, 'clipboardData', { value: { getData: () => text } });
  document.activeElement?.dispatchEvent(event);
  return event;
}

describe('useKeyboardPaste', () => {
  it('types the clipboard into the lane while you drive, from the screen only', () => {
    const sent: number[] = [];
    const session = { sendKey: (keysym: number) => sent.push(keysym) } as unknown as RFB;
    const { getByTestId } = render(<Screen session={session} driving onTooLong={() => {}} />);
    getByTestId('screen').focus();
    const event = paste('hi');
    expect(event.defaultPrevented).toBe(true);
    expect(sent).toContain(0x68);
    expect(sent).toContain(0x69);
  });

  it('leaves paste alone when you are not driving', () => {
    const sent: number[] = [];
    const session = { sendKey: (keysym: number) => sent.push(keysym) } as unknown as RFB;
    const { getByTestId } = render(<Screen session={session} driving={false} onTooLong={() => {}} />);
    getByTestId('screen').focus();
    expect(paste('hi').defaultPrevented).toBe(false);
    expect(sent).toEqual([]);
  });

  it('says so instead of typing text that is too long', () => {
    const sent: number[] = [];
    const tooLong = vi.fn();
    const session = { sendKey: (keysym: number) => sent.push(keysym) } as unknown as RFB;
    const { getByTestId } = render(<Screen session={session} driving onTooLong={tooLong} />);
    getByTestId('screen').focus();
    paste('x'.repeat(PASTE_LIMIT + 1));
    expect(tooLong).toHaveBeenCalledOnce();
    expect(sent.filter((k) => k === 0x78)).toEqual([]);
  });
});
