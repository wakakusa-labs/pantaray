import { useLayoutEffect, useState, type ReactNode } from 'react';

import { OpenFileLinkContext } from '@/components/agent-overlay/openFileLinkContext';
import type { TodoPlaceName } from '@/todos/groupTodosByProject';

import type { ConversationInterlude } from '@/components/action-conversation/ActionConversationView';

import { ActionTaskPane } from './ActionTaskPane';
import { BrowserViewPane } from './BrowserViewPane';
import { FileChips } from './FileChips';
import { FilePreviewPane } from './FilePreviewPane';
import {
  deriveTaskFiles,
  latestCompletion,
  taskFileAt,
  type TaskFile,
  type TaskPreview,
} from './taskFiles';

type TaskWorkspaceProps = {
  /** The workspace holds one Action's preview, so the page keys it by this id. */
  actionId: string;
  title: string;
  /** Where the Action's TODO sits, named under the title. */
  place?: TodoPlaceName | null;
  /** The file the suggestion this Action started from had open, which stays open. */
  initialPreview?: TaskPreview | null;
  onAddProject: () => void;
  /** Told while a file or page is open beside the conversation, and once it closes. */
  onPreviewOpenChange?: (open: boolean) => void;
  /** The page's controls for the pane (close), last in its header. */
  pageControls?: ReactNode;
  /** What the conversation opens with, above its messages. */
  conversationStart?: ReactNode;
  /** What follows its messages, such as Pantaray's comment on the TODO. */
  conversationEnd?: ReactNode;
  /** Messages from outside the Action shown among its turns, such as what Pantaray added. */
  interludes?: readonly ConversationInterlude[];
};

/**
 * What the left of the conversation shows: a file, or the app's page the Action works on. Each
 * request to view the page counts up, so it watches afresh, as after that page has closed.
 */
type WorkspacePreview =
  | Readonly<{ kind: 'file' } & TaskPreview>
  | Readonly<{ kind: 'browser'; request: number }>;

/**
 * One Action with the documents it produced: the conversation alone, or a document's preview
 * on the left with the conversation narrowed to a column on the right. A file link in an answer
 * opens its preview, as its chip does.
 */
export function TaskWorkspace({
  actionId,
  title,
  place,
  initialPreview = null,
  onAddProject,
  onPreviewOpenChange,
  pageControls,
  conversationStart,
  conversationEnd,
  interludes,
}: TaskWorkspaceProps) {
  const [preview, setPreview] = useState<WorkspacePreview | null>(
    initialPreview && { kind: 'file', ...initialPreview }
  );
  // Before paint, so the page's layout changes with the preview, not a frame after it.
  const previewOpen = preview !== null;
  useLayoutEffect(() => {
    if (!previewOpen || !onPreviewOpenChange) return;
    onPreviewOpenChange(true);
    return () => onPreviewOpenChange(false);
  }, [previewOpen, onPreviewOpenChange]);
  const open = (file: TaskFile) =>
    setPreview({ kind: 'file', target: { kind: 'action', id: actionId }, file });
  const watchBrowser = () =>
    setPreview((current) => ({
      kind: 'browser',
      request: current?.kind === 'browser' ? current.request + 1 : 0,
    }));
  const filePath = preview?.kind === 'file' ? preview.file.path : null;
  const pane = (
    <ActionTaskPane
      actionId={actionId}
      title={title}
      place={place}
      onAddProject={onAddProject}
      pageControls={pageControls}
      conversationStart={conversationStart}
      interludes={interludes}
      renderUnderConversation={() => conversationEnd}
      onWatchBrowser={watchBrowser}
      renderPreview={(view) =>
        preview?.kind === 'browser' ? (
          <BrowserViewPane
            key={`browser:${preview.request}`}
            actionId={actionId}
            onClose={() => setPreview(null)}
          />
        ) : preview ? (
          <FilePreviewPane
            key={preview.file.path}
            target={preview.target}
            file={preview.file}
            revision={view ? latestCompletion(view) : null}
            onClose={() => setPreview(null)}
          />
        ) : null
      }
      renderFileChips={(view) => (
        <FileChips
          owner="action"
          files={deriveTaskFiles(view)}
          selectedPath={filePath}
          onOpen={(file) => (file.path === filePath ? setPreview(null) : open(file))}
        />
      )}
    />
  );
  return (
    <OpenFileLinkContext.Provider value={(path) => open(taskFileAt(path))}>
      {pane}
    </OpenFileLinkContext.Provider>
  );
}
