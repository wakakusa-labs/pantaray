import type { Locator, Page, PageScreenshotOptions, TestInfo } from '@playwright/test';

/**
 * Whether the renderer specs save screenshots of what they check, for a person to look at.
 * No test compares them, so they are taken only on request: `PANTARAY_E2E_SCREENSHOTS=1`.
 * A failing test's screenshot and trace come from the config's `use` either way.
 */
export const screenshotsRequested = process.env.PANTARAY_E2E_SCREENSHOTS === '1';

/** Saves `<name>.png` in the test's output directory when screenshots are requested. */
export async function saveScreenshot(
  target: Page | Locator,
  info: TestInfo,
  name: string,
  options: Pick<PageScreenshotOptions, 'clip' | 'omitBackground'> = {}
): Promise<void> {
  if (!screenshotsRequested) return;
  await target.screenshot({ ...options, path: info.outputPath(`${name}.png`) });
}
