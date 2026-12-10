/** Show the first automatic suggestion panel during this app launch. */
export function createSuggestionPanelGate(openPanel: (suggestionId: string) => void) {
  let opened = false;
  let deferredSuggestion: string | null = null;

  const openOnce = (suggestionId: string): void => {
    if (opened) return;
    openPanel(suggestionId);
    opened = true;
  };

  return {
    offer(suggestionId: string, defer: boolean): void {
      if (opened) return;
      if (defer) {
        deferredSuggestion ??= suggestionId;
        return;
      }
      openOnce(suggestionId);
    },
    showDeferred(): void {
      const suggestionId = deferredSuggestion;
      deferredSuggestion = null;
      if (suggestionId !== null) openOnce(suggestionId);
    },
    discardDeferred(): void {
      deferredSuggestion = null;
    },
  };
}
