import { describe, expect, it } from 'vitest';

import { helpText } from './app-page';

describe('helpText', () => {
  it("joins a setting's comment lines with spaces", () => {
    // As Saltbox's sonarr defaults wrap it, and as the daemon sends it: one entry per line.
    expect(
      helpText([
        'Allow External authentication without Traefik SSO. External authentication',
        'bypasses the application login.',
      ]),
    ).toBe(
      'Allow External authentication without Traefik SSO. External authentication bypasses the application login.',
    );
    expect(helpText([])).toBe('');
    expect(helpText(['  ', 'One line. '])).toBe('One line.');
  });
});
