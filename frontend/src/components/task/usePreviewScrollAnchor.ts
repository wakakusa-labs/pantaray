import { useContext, useLayoutEffect, useRef, type MouseEvent } from 'react';

import { OpenFileLinkContext } from '@/components/agent-overlay/openFileLinkContext';
import { BARE_FILE_URL_START } from '../../../electron/src/actions/pantarayFileLinks';

type PreviewAnchor = {
  scroll: HTMLDivElement;
  control: Element;
  top: number;
};

export function usePreviewScrollAnchor(previewOpen: boolean) {
  const openFileLink = useContext(OpenFileLinkContext);
  const anchor = useRef<PreviewAnchor | null>(null);

  useLayoutEffect(() => {
    const saved = anchor.current;
    anchor.current = null;
    if (!previewOpen || !saved || !saved.scroll.contains(saved.control)) return;

    // The narrower split pane rewraps the conversation while keeping the same scrollTop.
    // Keep the control that opened the preview at its previous position in the viewport.
    const top =
      saved.control.getBoundingClientRect().top - saved.scroll.getBoundingClientRect().top;
    saved.scroll.scrollTop += top - saved.top;
  }, [previewOpen]);

  return (event: MouseEvent<HTMLDivElement>) => {
    if (previewOpen || !(event.target instanceof Element)) return;
    const control =
      event.target.closest('.task-file-chip') ??
      (openFileLink &&
        event.target.closest(`a[href^="${BARE_FILE_URL_START}"], [data-frozen-commentary]`));
    if (!control) return;

    const scroll = event.currentTarget;
    const top = control.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
    anchor.current = { scroll, control, top };
  };
}
