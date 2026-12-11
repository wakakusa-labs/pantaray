import type { LocalRuntimeState } from '../auth/localRuntimeState';

type LoopbackBackendUrlModule = {
  parseLoopbackBackendUrl: (value: unknown, fieldName?: string) => URL;
};

// CommonJS SSOT is also consumed by pre-build JavaScript configuration scripts.
const loopbackBackendUrlModule =
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  require('../../loopback_backend_url.js') as LoopbackBackendUrlModule;
const { parseLoopbackBackendUrl } = loopbackBackendUrlModule;

type BackendErrorPayload = {
  type?: unknown;
  detail?:
    | string
    | {
        error_code?: unknown;
        message?: unknown;
      };
};

type HttpMethod = 'DELETE' | 'GET' | 'HEAD' | 'POST' | 'PUT';

type QueryValue = string | number | boolean;

export type LocalBackendRequest = {
  path: string;
  method: HttpMethod;
  query?: Record<string, QueryValue | null | undefined>;
  body?: unknown;
  timeoutMs?: number;
};

type RuntimeStateAccessor = () => LocalRuntimeState;

const AUTHENTICATION_REQUIRED_ERROR_CODE = 'AUTHENTICATION_REQUIRED';
const AUTHENTICATION_REQUIRED_FALLBACK_MESSAGE = 'Authentication required. Please sign in again.';
const LOCAL_BACKEND_REQUEST_TIMEOUT_ERROR_CODE = 'LOCAL_BACKEND_REQUEST_TIMEOUT';

const ALLOWED_LOCAL_BACKEND_ROUTES: ReadonlyArray<{
  path: RegExp;
  methods: ReadonlySet<HttpMethod>;
}> = [
  { path: /^\/local\/action-screen-capture$/, methods: new Set(['POST']) },
  { path: /^\/local\/action-browser$/, methods: new Set(['POST']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/context-source$/, methods: new Set(['GET']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/context-source\/transitions$/, methods: new Set(['POST']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/suggestions\/welcome$/, methods: new Set(['POST']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/suggestions\/[^/]+\/rating$/,
    methods: new Set(['GET', 'PUT']),
  },
  { path: /^\/api\/agent\/history$/, methods: new Set(['GET']) },
  {
    path: /^\/api\/agent\/history\/items\/(conversation|suggestion)\/[^/]+$/,
    methods: new Set(['GET', 'DELETE']),
  },
  {
    path: /^\/api\/agent\/history\/[^/]+\/overlay-bootstrap$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/feedback-result$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/feedback-result\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/feedback-result\/[^/]+\/files\/\d+$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/approvals$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/commentary-files\/read$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/messages$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/resume$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/cancel$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/unadopted-messages\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/chat\/messages$/, methods: new Set(['POST']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/chat\/items$/, methods: new Set(['GET']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/chat\/turns\/retry$/, methods: new Set(['POST']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/ready\/suggestions$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/ready\/suggestions\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/ready\/suggestions\/[^/]+\/adopt$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/ready\/suggestions\/[^/]+\/file$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+\/ready-file$/,
    methods: new Set(['GET', 'HEAD']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/todos$/, methods: new Set(['GET', 'POST']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/(deleted|progress)$/,
    methods: new Set(['GET']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+$/, methods: new Set(['DELETE']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+\/(check|due|start|place)$/,
    methods: new Set(['PUT']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+\/restore$/, methods: new Set(['POST']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/actions\/[^/]+\/deletion-request$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+\/deletion-requests\/[^/]+\/answer$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/projects\/[^/]+\/goal$/,
    methods: new Set(['PUT', 'DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/[^/]+\/progress-records$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/progress-records\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todos\/suggestions\/[^/]+\/opened$/,
    methods: new Set(['POST']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/todo-imports$/, methods: new Set(['GET', 'POST']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/todo-imports\/[^/]+$/, methods: new Set(['GET', 'PUT']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/todo-imports\/[^/]+\/(register|cancel)$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/state$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/actions\/[^/]+\/steps\/[^/]+\/output$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/(read-access-scope|command-network)$/,
    methods: new Set(['GET', 'PUT']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/projects\/order$/,
    methods: new Set(['PUT']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/(organizations|projects|folders)$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/(organizations|projects|folders)\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/organizations\/[^/]+$/,
    methods: new Set(['PUT']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/(projects|folders)\/[^/]+\/links$/,
    methods: new Set(['PUT']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/workspace-settings\/projects\/[^/]+\/name$/,
    methods: new Set(['PUT']),
  },
  { path: /^\/v1\/agents\/users\/[^/]+\/hooks$/, methods: new Set(['GET']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/hooks\/[^/]+\/enabled$/, methods: new Set(['PUT']) },
  { path: /^\/v1\/agents\/users\/[^/]+\/integrations$/, methods: new Set(['GET']) },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/[^/]+\/(connect|accounts\/[^/]+\/reconnect)$/,
    methods: new Set(['POST']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/[^/]+\/accounts\/[^/]+$/,
    methods: new Set(['DELETE']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/connections\/[^/]+$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/[^/]+\/accounts\/[^/]+\/access$/,
    methods: new Set(['PUT']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/[^/]+\/accounts\/[^/]+\/tools$/,
    methods: new Set(['GET']),
  },
  {
    path: /^\/v1\/agents\/users\/[^/]+\/integrations\/[^/]+\/accounts\/[^/]+\/tools\/[^/]+\/block$/,
    methods: new Set(['PUT', 'DELETE']),
  },
];

export class LocalBackendRequestError extends Error {
  readonly status: number | null;
  readonly errorCode: string | null;
  /** The error response's JSON body, for a caller whose contract puts more than a code in it. */
  readonly payload: unknown;

  constructor(
    message: string,
    status: number | null = null,
    errorCode: string | null = null,
    payload: unknown = null
  ) {
    super(message);
    this.name = 'LocalBackendRequestError';
    this.status = status;
    this.errorCode = errorCode;
    this.payload = payload;
  }
}

function asTimeoutRequestError(error: unknown, url: string): LocalBackendRequestError | null {
  if (!(error instanceof Error)) return null;
  if (error.name !== 'AbortError' && error.name !== 'TimeoutError') return null;
  return new LocalBackendRequestError(
    `Failed to reach local backend endpoint: ${url} (${error.message})`,
    null,
    LOCAL_BACKEND_REQUEST_TIMEOUT_ERROR_CODE
  );
}

function buildRequestUrl(
  runtimeBackendUrl: string | null,
  path: string,
  method: HttpMethod,
  query?: Record<string, QueryValue | null | undefined>
): string {
  let baseUrl: URL;
  try {
    baseUrl = parseLoopbackBackendUrl(runtimeBackendUrl, 'Local backend URL');
  } catch (error) {
    throw new LocalBackendRequestError(
      error instanceof Error ? error.message : 'Local backend URL is invalid.'
    );
  }
  const isAllowedRoute = ALLOWED_LOCAL_BACKEND_ROUTES.some(
    (route) => route.path.test(path) && route.methods.has(method)
  );
  if (!isAllowedRoute) {
    throw new LocalBackendRequestError('Local backend route is not allowed.');
  }
  baseUrl.pathname = path;
  baseUrl.search = '';
  baseUrl.hash = '';
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value === null || value === undefined) {
      continue;
    }
    params.set(key, String(value));
  }
  baseUrl.search = params.toString();
  return baseUrl.toString();
}

function extractErrorDetail(
  payload: unknown,
  fallback: string
): {
  errorCode: string | null;
  message: string;
} {
  const backendPayload =
    payload && typeof payload === 'object' ? (payload as BackendErrorPayload) : null;
  const topLevelErrorCode = typeof backendPayload?.type === 'string' ? backendPayload.type : null;
  if (backendPayload && typeof backendPayload.detail === 'object' && backendPayload.detail) {
    const detail = backendPayload.detail as {
      error_code?: unknown;
      message?: unknown;
    };
    return {
      errorCode: typeof detail.error_code === 'string' ? detail.error_code : topLevelErrorCode,
      message: typeof detail.message === 'string' ? detail.message : fallback,
    };
  }
  if (typeof backendPayload?.detail === 'string') {
    return {
      errorCode: topLevelErrorCode,
      message: backendPayload.detail,
    };
  }
  return { errorCode: topLevelErrorCode, message: fallback };
}

/**
 * The local API token belongs to the running helper, so a request is only
 * addressable once the runtime is configured and that helper still holds it.
 */
function requireLocalApiToken(runtimeState: LocalRuntimeState, token: string | null): string {
  if (runtimeState.status === 'degraded') {
    throw new LocalBackendRequestError(runtimeState.message ?? 'Local runtime is unavailable.');
  }
  if (runtimeState.status !== 'ready' || !token) {
    throw new LocalBackendRequestError('Local runtime is initializing.');
  }
  return token;
}

export function createLocalBackendClient(params: {
  getRuntimeBackendUrl: () => string | null;
  getLocalApiToken: () => string | null;
  getRuntimeState: RuntimeStateAccessor;
}) {
  const requestBody = async <T>(
    request: LocalBackendRequest,
    accept: string,
    read: (response: Response) => Promise<T>
  ): Promise<T> => {
    const localApiToken = requireLocalApiToken(params.getRuntimeState(), params.getLocalApiToken());
    const url = buildRequestUrl(
      params.getRuntimeBackendUrl(),
      request.path,
      request.method,
      request.query
    );

    let response: Response;
    try {
      response = await fetch(url, {
        method: request.method,
        redirect: 'error',
        headers: {
          Authorization: `Bearer ${localApiToken}`,
          Accept: accept,
          ...(request.body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(request.body === undefined ? {} : { body: JSON.stringify(request.body) }),
        ...(request.timeoutMs === undefined
          ? {}
          : { signal: AbortSignal.timeout(request.timeoutMs) }),
      });
    } catch (error) {
      const timeoutError = asTimeoutRequestError(error, url);
      if (timeoutError) throw timeoutError;
      const detail = error instanceof Error ? error.message : String(error);
      throw new LocalBackendRequestError(
        `Failed to reach local backend endpoint: ${url} (${detail})`
      );
    }

    if (!response.ok) {
      let errorPayload: unknown = null;
      try {
        errorPayload = (await response.json()) as unknown;
      } catch (error) {
        const timeoutError = asTimeoutRequestError(error, url);
        if (timeoutError) throw timeoutError;
        errorPayload = null;
      }
      if (response.status === 401) {
        const detail = extractErrorDetail(errorPayload, AUTHENTICATION_REQUIRED_FALLBACK_MESSAGE);
        throw new LocalBackendRequestError(
          detail.message,
          response.status,
          detail.errorCode ?? AUTHENTICATION_REQUIRED_ERROR_CODE
        );
      }
      const fallback = 'Local backend request failed.';
      const detail = extractErrorDetail(errorPayload, fallback);
      throw new LocalBackendRequestError(
        detail.message,
        response.status,
        detail.errorCode,
        errorPayload
      );
    }
    try {
      return await read(response);
    } catch (error) {
      throw asTimeoutRequestError(error, url) ?? error;
    }
  };

  return {
    requestJson: <T>(request: LocalBackendRequest): Promise<T> =>
      requestBody(
        request,
        'application/json',
        async (response) =>
          // 204 carries no body; its callers type the result as void.
          (response.status === 204 ? undefined : await response.json()) as T
      ),
    requestHeaders: (request: LocalBackendRequest & { method: 'HEAD' }): Promise<Headers> =>
      requestBody(request, 'application/octet-stream', async (response) => response.headers),
    requestBytes: (request: LocalBackendRequest, maxBytes: number): Promise<ArrayBuffer> =>
      requestBody(request, 'application/octet-stream', (response) =>
        readBinaryResponse(response, maxBytes)
      ),
  };
}

async function readBinaryResponse(response: Response, maxBytes: number): Promise<ArrayBuffer> {
  const reader = response.body?.getReader();
  if (!reader) throw new LocalBackendRequestError('Missing local backend binary response.');
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    if (response.headers.get('Content-Type') !== 'application/octet-stream') {
      throw new LocalBackendRequestError('Unexpected local backend binary content type.');
    }
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxBytes) {
        throw new LocalBackendRequestError('Local backend binary response exceeds the byte limit.');
      }
      chunks.push(value);
    }
  } finally {
    // The reader also owns cleanup when the stream is rejected before being fully read.
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }

  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes.buffer;
}
