import { useEffect, useRef } from 'react';
import { useChromeVisibility } from '@/context/ChromeVisibilityContext';

// Hides the console's top header while `ref`'s element scrolls down, and brings it back on
// scroll-up or once back near the top — reclaiming that strip for pages with a dense table.
// Resets the header visible on unmount, so navigating away never leaves it hidden for other
// pages/modules that don't opt into this.
const SHOW_NEAR_TOP_PX = 8;
// A raw scroll event fires on every pixel of movement — reacting to each one directly caused a
// visible stutter on a long table (mouse-wheel/trackpad delivers many tiny, jittery deltas, so
// "direction" was flipping — and re-rendering the header — several times a frame). Two fixes:
// only look at the latest position per animation frame, and require a minimum delta before
// trusting it as a real direction change rather than jitter.
const MIN_DELTA_PX = 4;

export function useHideHeaderOnScroll(ref: React.RefObject<HTMLElement | null>) {
  const { setTopHeaderHidden } = useChromeVisibility();
  const lastScrollTop = useRef(0);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    let ticking = false;
    const evaluate = () => {
      ticking = false;
      const top = el.scrollTop;
      const delta = top - lastScrollTop.current;
      if (top <= SHOW_NEAR_TOP_PX) {
        lastScrollTop.current = top;
        setTopHeaderHidden(false);
      } else if (Math.abs(delta) >= MIN_DELTA_PX) {
        lastScrollTop.current = top;
        setTopHeaderHidden(delta > 0);
      }
    };
    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      requestAnimationFrame(evaluate);
    };

    el.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      el.removeEventListener('scroll', onScroll);
      setTopHeaderHidden(false);
    };
  }, [ref, setTopHeaderHidden]);
}
