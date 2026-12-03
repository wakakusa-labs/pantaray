import { useEffect, useRef, useState } from 'react';

/**
 * Whether a view's rating box is open, for the view to hide its reply field meanwhile. When the
 * box closes and took the focus with it, the reply field that comes back takes it.
 */
export function useRatingBoxOpen(
  replyField: () => HTMLElement | null | undefined
): [boolean, (open: boolean) => void] {
  const [open, setOpen] = useState(false);
  const wasOpen = useRef(false);
  const replyFieldRef = useRef(replyField);
  useEffect(() => {
    replyFieldRef.current = replyField;
  });
  useEffect(() => {
    if (wasOpen.current && !open && document.activeElement === document.body)
      replyFieldRef.current()?.focus();
    wasOpen.current = open;
  }, [open]);
  return [open, setOpen];
}
