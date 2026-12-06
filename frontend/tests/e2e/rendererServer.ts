import { test } from '@playwright/test';
import { createServer, type Plugin, type ViteDevServer } from 'vite';

/**
 * Serves the production renderer entries from a Vite dev server on a free loopback port.
 *
 * Renderer specs run in parallel workers, so nothing here may be shared between servers:
 * - Vite reads port 0 as unset, so each server takes the first free port from Vite's default
 *   (5173) rather than the app's dev port from vite.config.ts.
 * - Vite's dependency optimizer replaces its cache directory without locking it against other
 *   processes, so each worker slot optimizes into its own directory, one per plugin set, since
 *   the plugins are part of the cache's key.
 */
export async function startRendererServer(plugins: Plugin[] = []): Promise<ViteDevServer> {
  const cacheKey = [test.info().parallelIndex, ...plugins.map((plugin) => plugin.name)].join('-');
  const vite = await createServer({
    cacheDir: `node_modules/.vite-e2e/${cacheKey}`,
    server: { host: '127.0.0.1', port: 5173, strictPort: false },
    plugins,
  });
  await vite.listen();
  return vite;
}
