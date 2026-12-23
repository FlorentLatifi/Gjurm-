import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { shouldRetry } from "@/app/queryClient";
import { AppRoutes } from "@/app/router";
import { isStale, noticeFor } from "@/features/system";
import { ApiError } from "@/shared/api/client";
import type { PublicStatus } from "@/shared/api/types";

// The notice is a chunk of its own: as on a phone, it arrives after the last answer (once per file).
vi.mock("@/features/system/pages/Outage", async (original) => {
  await new Promise((resolve) => setTimeout(resolve, 150));
  return original();
});

const TITLE = "The news cannot be shown right now";
const EMPTY_FEED = "No story was covered by two or more outlets in this period yet. Try a longer period.";

const status: PublicStatus = {
  status: "ok", last_run_at: null, last_run_status: "succeeded", last_success_at: new Date().toISOString(),
  minutes_since_success: 3, scheduler_heartbeat_at: null, articles_last_24h: 10, enrichment_backlog: 0, sources: [],
  analysis: {
    mode: "ai", rule_based_share: 0, model: "m",
    front_page: { days: 3, min_sources: 2, stories: 0, articles: 0, ai_share: null, headline_ai_share: null },
  },
  demo_data: false, version: "test",
};

const answer = (code: number, body: unknown, headers = {}) => new Response(JSON.stringify(body), { status: code, headers });
const down = () => answer(503, { error: { code: "database_unavailable", message: "x" } }, { "Retry-After": "1800" });
const broken = () => answer(503, { error: { code: "overloaded", message: "x" } });
const up = (url: string) => {
  if (url.includes("/status")) return answer(200, status);
  if (url.includes("/taxonomy") || url.includes("/sources")) return answer(200, []);
  return answer(200, { items: [], total: 0, page: 1, page_size: 20, days: 3 });
};

describe("while the database is down", () => {
  let api: (url: string) => Response;
  const asked: string[] = [];
  beforeEach(() => {
    asked.length = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      asked.push(String(input));
      // the status is asked last, and answered last
      if (String(input).includes("/status")) await new Promise((resolve) => setTimeout(resolve, 30));
      return api(String(input));
    }));
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function open(path: string) {
    const client = new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: false, retry: shouldRetry, retryDelay: 1 } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}><AppRoutes /></MemoryRouter>
      </QueryClientProvider>,
    );
    return client;
  }

  // first in the file: only here is the notice's code still on its way
  it("offers to ask again also when the notice's code arrives after the last answer", async () => {
    api = down;
    open("/");
    expect(await screen.findByRole("button", { name: "Ask now" })).toHaveAttribute("aria-disabled", "false");
  });

  it.each(["/", "/stories/7", "/sources", "/articles", "/status"])("explains it once on %s, and asks each question once", async (path) => {
    api = down;
    open(path);
    expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(document.title).toContain(TITLE);
    expect(asked).toEqual([...new Set(asked)]);
  });

  it("shows the news when the reader asks again and it is back", async () => {
    api = down;
    open("/");
    const button = await screen.findByRole("button", { name: "Ask now" });
    api = up;
    await userEvent.click(button);
    expect(await screen.findByText(EMPTY_FEED)).toBeInTheDocument();
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument();
  });

  it("shows the news by itself within five minutes of its return", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api = down;
    open("/");
    await screen.findByText(TITLE);
    api = up;
    await act(() => vi.advanceTimersByTimeAsync(5 * 60_000 + 1000));
    expect(await screen.findByText(EMPTY_FEED)).toBeInTheDocument();
  });

  it("keeps a page the CDN still holds, and says it is not being updated", async () => {
    api = (url) => (url.includes("/status") || url.includes("/blindspots") ? down() : up(url));
    open("/");
    expect(await screen.findByText(EMPTY_FEED)).toBeInTheDocument();
    expect(await screen.findByText("The news is not being updated right now.")).toBeInTheDocument();
    // said twice: above the page, and quietly (no red box, no button) where the blindspots are missing
    await waitFor(() => expect(screen.getAllByText("Our database is not answering.")).toHaveLength(2));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument();
  });

  it("leaves the pages that are only text readable", async () => {
    api = down;
    open("/privacy");
    expect(await screen.findByText("The news is not being updated right now.")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { level: 1 })).not.toHaveTextContent(TITLE);
  });

  it("does not call another failure an outage", async () => {
    api = (url) => (url.includes("/status") || url.includes("/taxonomy") ? up(url) : broken());
    open("/");
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Try again" }).length).toBeGreaterThan(0));
    expect(screen.queryByText(TITLE)).not.toBeInTheDocument();
    expect(screen.queryByText("The news is not being updated right now.")).not.toBeInTheDocument();
  });
});

describe("shouldRetry", () => {
  it("repeats what may pass, not what will not", () => {
    expect(shouldRetry(0, new ApiError(503, "database_unavailable", "x", 5))).toBe(true);
    expect(shouldRetry(0, new ApiError(503, "database_unavailable", "x", 1800))).toBe(false);
    expect(shouldRetry(0, new ApiError(500, "internal_error", "x"))).toBe(true);
    expect(shouldRetry(0, new ApiError(404, "not_found", "x"))).toBe(false);
    expect(shouldRetry(0, new Error("x"))).toBe(true);
    expect(shouldRetry(2, new Error("x"))).toBe(false);
  });
});

describe("when no new stories come in", () => {
  const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();

  it("says so, also from an old copy of the status that still says ok", () => {
    expect(isStale({ ...status, last_success_at: ago(170) })).toBe(false);
    expect(isStale({ ...status, last_success_at: ago(232) })).toBe(true);
    expect(isStale({ ...status, status: "stale", last_success_at: null })).toBe(true);
    expect(noticeFor(status)).toBeNull();
    expect(noticeFor({ ...status, last_success_at: ago(232) })?.label).toBe("No new stories are coming in.");
  });
});
