import { describe, expect, it } from 'vitest';
import { landingOf } from './code-login';

describe('landingOf', () => {
  it('keeps a path on this panel, the approval after the # included', () => {
    expect(landingOf('/local/needs-you#ap_1')).toBe('/local/needs-you#ap_1');
  });

  it('never sends a person to another site', () => {
    expect(landingOf('https://evil.example/')).toBeUndefined();
    expect(landingOf('//evil.example/')).toBeUndefined();
    expect(landingOf('/\\evil.example')).toBeUndefined();
    expect(landingOf(null)).toBeUndefined();
  });
});
