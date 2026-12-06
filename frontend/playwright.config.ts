import { defineConfig } from '@playwright/test';

// UI E2E. `tests/e2e/**/*.spec.ts` matches neither vitest's include (`src/**`) nor node --test's
// (`tests/*.test.js`).
const RENDERER_SPECS = '**/*.renderer.spec.ts';

export default defineConfig({
  testDir: './tests/e2e',
  // The macOS CI runner's cores.
  workers: 3,
  // The first Electron test cold-starts the local backend (uv run) and the Vite dev server.
  timeout: 240_000,
  expect: { timeout: 30_000 },
  reporter: [['list']],
  outputDir: './test-results',
  use: {
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    // Headless Chromium against a Vite dev server per worker, with stubbed IPC: nothing shared.
    { name: 'renderer', testMatch: RENDERER_SPECS, fullyParallel: true },
    // Each test launches the app, which binds the loopback auth port 32100, and some measure its
    // windows on the display, so these run one at a time and after the renderer tests rather than
    // beside them. Any spec not named `*.renderer.spec.ts` runs here. `--no-deps` runs them alone.
    { name: 'electron', testIgnore: RENDERER_SPECS, workers: 1, dependencies: ['renderer'] },
  ],
});
