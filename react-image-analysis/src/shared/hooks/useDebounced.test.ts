// @vitest-environment jsdom
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useDebounced } from './useDebounced';

// Advance fake timers inside act() so React flushes the state update the timer triggers.
const advance = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

describe('useDebounced', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('holds the initial value until the delay elapses', () => {
    const { result } = renderHook(({ v }) => useDebounced(v, 350), {
      initialProps: { v: 'a' },
    });
    expect(result.current).toBe('a');
  });

  it('collapses a burst of rapid changes into ONE settled value', () => {
    const { result, rerender } = renderHook(({ v }) => useDebounced(v, 350), {
      initialProps: { v: '' },
    });

    // Simulate typing "monish" one char at a time, faster than the delay.
    for (const v of ['m', 'mo', 'mon', 'moni', 'monis', 'monish']) {
      rerender({ v });
      advance(50); // 50ms between keystrokes < 350ms delay
    }
    // Still not settled — every keystroke cancelled the previous timer.
    expect(result.current).toBe('');

    // Let typing settle.
    advance(350);
    expect(result.current).toBe('monish'); // one settled value, not six intermediate ones
  });

  it('settles immediately (next tick) when delay is 0 — used for clearing', () => {
    const { result, rerender } = renderHook(({ v, d }) => useDebounced(v, d), {
      initialProps: { v: 'monish', d: 350 },
    });
    advance(350);
    expect(result.current).toBe('monish');

    // Clear with delay 0 (how WorkspaceList resets on empty / workspace switch).
    rerender({ v: '', d: 0 });
    advance(0);
    expect(result.current).toBe('');
  });
});
