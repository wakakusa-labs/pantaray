/**
 * todos:* IPC handlers: the main window's TODO list and its progress.
 *
 * Sender trust keeps every `todos:*` channel main-only, as for the chat, but `todos:create`, as the
 * Option+Space panel adds a TODO too, `todos:delete`, as a suggestion's panel deletes its TODO,
 * and the pending deletion request of the TODO whose conversation an Overlay shows, which it reads
 * (`todos:readDeletionRequest`, the Overlay's only TODO read) and answers.
 */

import type { MainContext } from '../context';
import type { IpcRegistrar } from '../registrar';
import {
  ProgressRecordCreateRequestSchema,
  TodoActionRefRequestSchema,
  ProgressRecordRefRequestSchema,
  TodoCheckRequestSchema,
  TodoCreateRequestSchema,
  TodoDeletionAnswerRequestSchema,
  TodoDueRequestSchema,
  TodoGoalRequestSchema,
  TodoListQuerySchema,
  TodoPlaceRequestSchema,
  TodoProgressQuerySchema,
  TodoProjectRefRequestSchema,
  TodoRefRequestSchema,
  TodoReplyRequestSchema,
  TodoScopeQuerySchema,
  TodoStartRequestSchema,
} from '../../todos/todoContracts';
import { ReadyItemRequestSchema } from '../../todos/readyFetch';
import { parseInput } from '../schemas/error';

export function registerTodoHandlers(ctx: MainContext, registrar: IpcRegistrar): void {
  registrar.handle('todos:listReady', async () => ctx.todos.listReady());
  for (const method of [
    'readReadyFile',
    'adoptReady',
    'discardReady',
    'readAdoptedFileName',
    'downloadAdoptedFile',
  ] as const) {
    const channel = `todos:${method}` as const;
    registrar.handle(channel, async (_event, request) =>
      ctx.todos[method](parseInput(ReadyItemRequestSchema, channel, request))
    );
  }
  registrar.handle('todos:list', async (_event, query) =>
    ctx.todos.list(parseInput(TodoListQuerySchema, 'todos:list', query))
  );
  registrar.handle('todos:create', async (_event, request) =>
    ctx.todos.create(parseInput(TodoCreateRequestSchema, 'todos:create', request))
  );
  registrar.handle('todos:setCheck', async (_event, request) =>
    ctx.todos.setCheck(parseInput(TodoCheckRequestSchema, 'todos:setCheck', request))
  );
  registrar.handle('todos:setDue', async (_event, request) =>
    ctx.todos.setDue(parseInput(TodoDueRequestSchema, 'todos:setDue', request))
  );
  registrar.handle('todos:setStart', async (_event, request) =>
    ctx.todos.setStart(parseInput(TodoStartRequestSchema, 'todos:setStart', request))
  );
  registrar.handle('todos:setPlace', async (_event, request) =>
    ctx.todos.setPlace(parseInput(TodoPlaceRequestSchema, 'todos:setPlace', request))
  );
  registrar.handle('todos:delete', async (_event, request) =>
    ctx.todos.delete(parseInput(TodoRefRequestSchema, 'todos:delete', request))
  );
  registrar.handle('todos:answerDeletion', async (_event, request) =>
    ctx.todos.answerDeletion(
      parseInput(TodoDeletionAnswerRequestSchema, 'todos:answerDeletion', request)
    )
  );
  registrar.handle('todos:readDeletionRequest', async (_event, request) =>
    ctx.todos.deletionRequestOf(
      parseInput(TodoActionRefRequestSchema, 'todos:readDeletionRequest', request)
    )
  );
  registrar.handle('todos:reply', async (_event, request) =>
    ctx.todos.reply(parseInput(TodoReplyRequestSchema, 'todos:reply', request))
  );
  registrar.handle('todos:restore', async (_event, request) =>
    ctx.todos.restore(parseInput(TodoRefRequestSchema, 'todos:restore', request))
  );
  registrar.handle('todos:listDeleted', async (_event, query) =>
    ctx.todos.listDeleted(parseInput(TodoScopeQuerySchema, 'todos:listDeleted', query))
  );
  registrar.handle('todos:progress', async (_event, query) =>
    ctx.todos.progress(parseInput(TodoProgressQuerySchema, 'todos:progress', query))
  );
  registrar.handle('todos:setGoal', async (_event, request) =>
    ctx.todos.setGoal(parseInput(TodoGoalRequestSchema, 'todos:setGoal', request))
  );
  registrar.handle('todos:clearGoal', async (_event, request) =>
    ctx.todos.clearGoal(parseInput(TodoProjectRefRequestSchema, 'todos:clearGoal', request))
  );
  // A user record: the renderer names it with `client_record_id`, so a resend adds nothing.
  registrar.handle('todos:addProgressRecord', async (_event, request) =>
    ctx.todos.addProgressRecord(
      parseInput(ProgressRecordCreateRequestSchema, 'todos:addProgressRecord', request)
    )
  );
  registrar.handle('todos:deleteProgressRecord', async (_event, request) =>
    ctx.todos.deleteProgressRecord(
      parseInput(ProgressRecordRefRequestSchema, 'todos:deleteProgressRecord', request)
    )
  );
}
