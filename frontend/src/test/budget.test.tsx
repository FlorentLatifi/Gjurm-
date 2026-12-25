import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";

import { shouldRetry } from "@/app/queryClient";
import { statusQuery } from "@/features/system";
import { feedQueries } from "@/features/stories/queries";
import { ApiError, buildQuery, type Params } from "@/shared/api/client";
import { setLang } from "@/shared/i18n";
import { ErrorState } from "@/ui/States";

import reserved from "./frontPageRequests.json";

describe("the readers' budget (ADR-043)", () => {
  afterEach(() => setLang("en"));

  it("reserves exactly what the front page asks for", () => {
    const asked = [...Object.values(feedQueries(new URLSearchParams())), statusQuery()].map(({ queryKey }) => {
      const [path, params] = queryKey as readonly [string, Params | null];
      return path + (buildQuery(params ?? {}) || "?");
    });
    expect(asked.sort()).toEqual(reserved); // the API's list: backend/tests/unit/test_free_hosting.py
  });

  it.each([
    [503, 1500, /bazë të dhënash falas.*Provoni përsëri pas 25 minutash/],
    [429, 3600, /bazë të dhënash falas.*Provoni përsëri më vonë/],
  ])("says when a refused page opens again (%i), and does not ask before", (status, wait, text) => {
    const refused = new ApiError(status, "over_budget", "", wait);
    expect(shouldRetry(0, refused)).toBe(false);
    setLang("sq");
    render(<ErrorState error={refused} />, { wrapper: MemoryRouter });
    expect(screen.getByRole("status")).toHaveTextContent(text);
    expect(screen.getByRole("link")).toHaveAttribute("href", "/");
  });
});
