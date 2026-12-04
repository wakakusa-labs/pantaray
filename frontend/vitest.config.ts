import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import path from 'path';

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  test: {
    // Vitest は React/renderer 側（src配下）のみを対象にする
    // - Electron(main) の node:test（frontend/tests/*）は node --test で実行する
    include: ['src/**/*.{test,spec}.{ts,tsx}'],
    exclude: ['tests/**', '**/node_modules/**'],
    // jsdom は依存ツリー内で CJS→ESM require が発生しやすいため、happy-dom を採用する
    environment: 'happy-dom',
    setupFiles: ['./src/tests/setup.ts'],
    // Files run in parallel, each in its own isolated child process (the default forks pool).
    // Half the cores leaves room for the main process and other work: 2 workers on a 4-vCPU
    // CI runner, 4 on an 8-core Mac. Pass --maxWorkers to change it for one run.
    maxWorkers: '50%',
    silent: true,
  },
});
