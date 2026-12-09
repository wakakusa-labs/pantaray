import { createContext } from 'react';

import type { ActionCommentaryFileRequest } from '../../../electron/src/ipc/schemas/actionFiles';

/**
 * Where a `pantaray-file:///` link in Markdown opens. A host with a preview provides it; without
 * one (the Overlay), the link selects the file in Finder.
 */
export const OpenFileLinkContext = createContext<
  ((path: string, commentary?: ActionCommentaryFileRequest) => void) | null
>(null);
