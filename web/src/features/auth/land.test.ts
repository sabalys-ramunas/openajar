import { describe, expect, it, vi } from 'vitest';
import { land } from './land';

describe('land', () => {
  it('loads the live view, which the node serves, and opens this app\'s own pages in place', () => {
    const push = vi.fn();
    const load = vi.fn();
    land('/view/personal/reddit', push, load);
    expect(load).toHaveBeenCalledWith('/view/personal/reddit');
    expect(push).not.toHaveBeenCalled();
    land('/local/needs-you#ap_1', push, load);
    land(undefined, push, load);
    expect(push.mock.calls).toEqual([['/local/needs-you#ap_1'], ['/']]);
    expect(load).toHaveBeenCalledTimes(1);
  });
});
