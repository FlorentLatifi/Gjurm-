import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "@/shared/api/client";

/** A server that asks for a longer wait than this is not asked again by itself. */
const PATIENCE_SECONDS = 60;

/**
 * Whether a failed request is worth repeating. Not after a client error: a 404 or a 422 will not
 * change by asking again. Nor when the server says it needs long (Retry-After): repeating only
 * keeps the reader waiting for the explanation.
 */
export function shouldRetry(count: number, error: unknown): boolean {
  if (count >= 2) return false;
  if (!(error instanceof ApiError)) return true;
  if ((error.retryAfter ?? 0) > PATIENCE_SECONDS) return false;
  return error.status < 400 || error.status >= 500;
}

/** Freshness is set per query (shared/query/apiQuery.ts). */
export const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: shouldRetry } },
});
