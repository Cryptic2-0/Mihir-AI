// @vitest-environment jsdom
import { useRef } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom';

import { useScrollMemory } from './useScrollMemory';

// jsdom has no layout: the scroll box is stubbed. `height` is how tall the
// content is, so a test can make it arrive late.
let height = 3000;

function Harness() {
  const ref = useRef<HTMLElement | null>(null);
  const location = useLocation();
  const navigate = useNavigate();
  useScrollMemory(ref);
  return (
    <>
      <button onClick={() => navigate('/b')}>Go to b</button>
      <button onClick={() => navigate('/a?open=c1', { replace: true })}>Open a row</button>
      <button onClick={() => navigate(-1)}>Back</button>
      <main
        data-testid="main"
        ref={(node) => {
          if (node && !Object.prototype.hasOwnProperty.call(node, 'scrollHeight')) {
            Object.defineProperty(node, 'scrollTop', { value: 0, writable: true });
            Object.defineProperty(node, 'scrollHeight', { get: () => height });
            Object.defineProperty(node, 'clientHeight', { get: () => 500 });
          }
          ref.current = node;
        }}
      >
        {location.pathname}
      </main>
    </>
  );
}

function mount() {
  render(<MemoryRouter initialEntries={['/a']}><Harness /></MemoryRouter>);
  return screen.getByTestId('main') as HTMLElement;
}

function scrollTo(main: HTMLElement, top: number) {
  main.scrollTop = top;
  fireEvent.scroll(main);
}

beforeEach(() => {
  height = 3000;
  vi.useFakeTimers();
  window.sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('scroll position per history entry', () => {
  it('restores the scroll position on Back', () => {
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Go to b'));
    expect(main.scrollTop).toBe(0);
    fireEvent.click(screen.getByText('Back'));
    act(() => { vi.advanceTimersByTime(100); });
    expect(main.scrollTop).toBe(800);
  });

  it('waits for slow content before restoring', () => {
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Go to b'));
    height = 300;
    fireEvent.click(screen.getByText('Back'));
    act(() => { vi.advanceTimersByTime(200); });
    expect(main.scrollTop).toBe(0);
    height = 2000;
    act(() => { vi.advanceTimersByTime(300); });
    expect(main.scrollTop).toBe(800);
  });

  it('starts a new page at the top', () => {
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Go to b'));
    act(() => { vi.advanceTimersByTime(100); });
    expect(main.scrollTop).toBe(0);
  });

  it('leaves the scroll alone when only the query is replaced', () => {
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Open a row'));
    act(() => { vi.advanceTimersByTime(100); });
    expect(main.scrollTop).toBe(800);
  });

  it('still works when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Go to b'));
    fireEvent.click(screen.getByText('Back'));
    act(() => { vi.advanceTimersByTime(200); });
    expect(main.scrollTop).toBe(800);
  });

  it('restores it on Back when a row was opened just before leaving', () => {
    const main = mount();
    scrollTo(main, 800);
    fireEvent.click(screen.getByText('Open a row'));
    fireEvent.click(screen.getByText('Go to b'));
    fireEvent.click(screen.getByText('Back'));
    act(() => { vi.advanceTimersByTime(100); });
    expect(main.scrollTop).toBe(800);
  });
});
