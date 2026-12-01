// @vitest-environment jsdom
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';

// The provider fetches /authz/me via the api client and reads the signed-in user from
// AuthContext — mock both so the test drives the grants directly.
const getMock = vi.fn();
vi.mock('@/api/client', () => ({ default: { get: (...a: unknown[]) => getMock(...a) } }));
vi.mock('@/context/AuthContext', () => ({ useAuth: () => ({ user: { username: 'EMP_1' } }) }));

const { AbilityProvider, Can } = await import('./AbilityContext');

// /authz/me returns "module:action" strings (subject:action).
const grants = (pairs: [string, string][]) => pairs.map(([action, subject]) => `${subject}:${action}`);

describe('AbilityContext', () => {
  afterEach(() => { cleanup(); getMock.mockReset(); });

  it('unpacks server rules so a Can wrapper shows only what is granted', async () => {
    getMock.mockResolvedValue({ data: { error: false, result: { grants: grants([['EDIT', 'dealer'], ['LIST', 'product']]) } } });

    render(
      <AbilityProvider>
        <Can I="EDIT" a="dealer"><span>edit-dealer</span></Can>
        <Can I="LIST" a="product"><span>list-product</span></Can>
        <Can I="EDIT" a="product"><span>edit-product</span></Can>
      </AbilityProvider>,
    );

    await waitFor(() => expect(screen.getByText('edit-dealer')).toBeTruthy());
    expect(screen.getByText('list-product')).toBeTruthy();
    // Not granted -> the child must not render.
    expect(screen.queryByText('edit-product')).toBeNull();
  });

  it('lets a SUPER_ADMIN through with no grants, as the CRM does', async () => {
    getMock.mockResolvedValue({ data: { error: false, result: { grants: [], isSuperAdmin: true } } });

    render(
      <AbilityProvider>
        <Can I="VIEW" a="VISIT_VERIFICATION"><span>console</span></Can>
      </AbilityProvider>,
    );

    await waitFor(() => expect(screen.getByText('console')).toBeTruthy());
  });

  it('fails closed when /authz/me errors (deny-all)', async () => {
    getMock.mockRejectedValue(new Error('network'));

    render(
      <AbilityProvider>
        <Can I="LIST" a="dealer"><span>list-dealer</span></Can>
      </AbilityProvider>,
    );

    // Give the rejected fetch a tick to settle, then confirm nothing is granted.
    await waitFor(() => expect(getMock).toHaveBeenCalled());
    expect(screen.queryByText('list-dealer')).toBeNull();
  });
});
