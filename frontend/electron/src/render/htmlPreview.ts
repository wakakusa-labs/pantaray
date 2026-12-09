/**
 * An HTML file in the task preview, printed to PDF in a browser session of its own, so a chart
 * its script draws shows. The session opens for the one print and is closed after it, whatever
 * happened. The preview's frame then loads the PDF from `pantaray-action-file`
 * (actionFileProtocol), which checks the file's owner again and serves these bytes from memory:
 * no PDF is written to disk.
 *
 * The page loads files from its own folder only and nothing from the network, as the preview
 * never has, and nothing in private app storage outside its folder.
 */

import { randomUUID } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { PDF_SIGNATURE } from '../actions/actionFileAccess';
import { navigate } from '../browser/browserResponder';
import {
  BROWSER_NAVIGATION_BUDGET_MS,
  type BrowserFailureCode,
  type BrowserSessions,
} from '../browser/browserSession';
import { printPage } from '../browser/capture';
import {
  isWithinRoot,
  sameDirectoryOnDisk,
  type FileAccessScope,
  type SameDirectory,
} from '../browser/pagePolicy';

/**
 * Long enough for the frame to load the PDF, and to load it again (a reload, the viewer asking
 * twice) without printing again; short enough not to hold every PDF the pane showed. Opening
 * the file again prints it anew.
 */
const RENDERED_PDF_KEPT_MS = 60_000;

export type HtmlPreviewRender =
  | Readonly<{ kind: 'rendered'; renderId: string }>
  | Readonly<{ kind: 'failed'; code: BrowserFailureCode }>;

export type HtmlPreviewPdfs = Readonly<{
  /** Prints the real path `resolveTaskFile` returned. */
  render: (realPath: string) => Promise<HtmlPreviewRender>;
  /** The PDF printed from `realPath` under `renderId` while it is kept, or null. */
  readRendered: (renderId: string, sourceKey: string) => Buffer | null;
  /** Prepares only the captured bytes as a PDF, under an owner-qualified key. */
  prepareCaptured: (
    bytes: ArrayBuffer,
    format: 'html' | 'pdf',
    sourceKey: string
  ) => Promise<string | null>;
}>;

/**
 * Pantaray's private app storage as the runtime's `app_owned_roots` names it: the app data
 * folder, which holds the database and the artifact root, and the command temp parent.
 */
export function appPrivateRoots(userDataDir: string): string[] {
  const home = fs.realpathSync.native(os.homedir());
  return [
    fs.realpathSync.native(userDataDir),
    path.join(home, 'Library', 'Caches', 'pantaray-command-temp'),
  ];
}

/**
 * The page's own folder. A folder in private storage is the owner's own (an Action's workspace,
 * a Suggestion's folder: the only places either writes there), so it stays loadable there, as
 * the runtime lets an Action read its workspace. Private storage below any other folder does not.
 */
export function previewFileScope(
  htmlPath: string,
  privateRoots: string[],
  sameDirectory: SameDirectory
): FileAccessScope {
  const folder = path.dirname(htmlPath);
  const inPrivateStorage = privateRoots.some((root) => isWithinRoot(folder, root, sameDirectory));
  return {
    fileRoots: [folder],
    privateRoots,
    privateRootExceptions: inPrivateStorage ? [folder] : [],
    // The user reads the preview, not an agent; files holding secrets are kept from agents.
    secretPaths: [],
  };
}

export function createHtmlPreviewPdfs(params: {
  userDataDir: string;
  sessions: BrowserSessions;
}): HtmlPreviewPdfs {
  const kept = new Map<string, Readonly<{ sourceKey: string; pdf: Buffer }>>();
  const remember = (pdf: Buffer, sourceKey: string) => {
    const renderId = randomUUID();
    kept.set(renderId, { sourceKey, pdf });
    setTimeout(() => kept.delete(renderId), RENDERED_PDF_KEPT_MS).unref();
    return renderId;
  };
  const render = async (realPath: string, sourceKey: string): Promise<HtmlPreviewRender> => {
    const scope = previewFileScope(
      realPath,
      appPrivateRoots(params.userDataDir),
      sameDirectoryOnDisk
    );
    const operation = { action: 'navigate', target: { kind: 'file', path: realPath } } as const;
    const sessionId = `html-preview-${randomUUID()}`;
    let settled;
    try {
      // Loading and printing share one budget, as long as a navigation may take.
      settled = await params.sessions.run(
        {
          session_id: sessionId,
          // The user's own preview, which no Action's chat shows.
          action_id: null,
          operation,
          policy: {
            allow_network: false,
            file_roots: scope.fileRoots,
            private_roots: scope.privateRoots,
            private_root_exceptions: scope.privateRootExceptions,
            secret_paths: scope.secretPaths,
            write_hosts: [],
          },
        },
        BROWSER_NAVIGATION_BUDGET_MS,
        async (page) => {
          await navigate(page.contents, operation.target);
          // A font is fetched only once text uses it, which can be after `load`.
          await page.contents.executeJavaScript('document.fonts.ready.then(() => undefined)');
          return (await printPage(page.contents)).bytes;
        }
      );
    } finally {
      params.sessions.close(sessionId);
    }
    if (settled.status === 'failed') {
      console.error('Failed to render an HTML file for preview', settled.code);
      return { kind: 'failed', code: settled.code };
    }
    return { kind: 'rendered', renderId: remember(settled.value, sourceKey) };
  };
  return {
    render: (realPath) => render(realPath, realPath),
    readRendered: (renderId, sourceKey) => {
      const entry = kept.get(renderId);
      return entry?.sourceKey === sourceKey ? entry.pdf : null;
    },
    prepareCaptured: async (bytes, format, sourceKey) => {
      const content = Buffer.from(bytes);
      if (format === 'pdf') {
        return content.subarray(0, PDF_SIGNATURE.length).equals(PDF_SIGNATURE)
          ? remember(content, sourceKey)
          : null;
      }
      // mkdtemp makes a private (0700) directory. Only the frozen file is available to the printer.
      const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'pantaray-commentary-'));
      try {
        const htmlPath = path.join(await fs.promises.realpath(directory), 'document.html');
        await fs.promises.writeFile(htmlPath, content, { mode: 0o600, flag: 'wx' });
        const rendered = await render(htmlPath, sourceKey);
        return rendered.kind === 'rendered' ? rendered.renderId : null;
      } finally {
        await fs.promises.rm(directory, { recursive: true, force: true });
      }
    },
  };
}
