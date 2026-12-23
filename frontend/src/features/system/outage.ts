import { notifyManager, type QueryKey, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState, useSyncExternalStore } from "react";

import { isOutage } from "@/shared/api/client";

import { statusQuery } from "./api";

/**
 * What an outage of the database means for the page at hand:
 * `none`: nothing; `part`: the page has something to show (a copy loaded earlier, or a text that
 * needs no data); `page`: it has nothing, and the notice takes its place.
 */
export type Outage = "none" | "part" | "page";

const STATUS_KEY = statusQuery().queryKey;

/** `keys`: the queries the page is made of; none for a page that can be read without them. */
export function useOutage(keys: readonly QueryKey[]): Outage {
  const cache = useQueryClient().getQueryCache();
  const subscribe = useCallback(
    (changed: () => void) => cache.subscribe(notifyManager.batchCalls(changed)),
    [cache],
  );
  const now = useSyncExternalStore(subscribe, (): Outage | "asking" => {
    const page = keys.map((queryKey) => cache.find({ queryKey, exact: true })?.state);
    const all = [...page, cache.find({ queryKey: STATUS_KEY, exact: true })?.state];
    const readable = !keys.length || page.some((s) => s?.data !== undefined);
    if (all.some((s) => s?.status === "error" && isOutage(s.error))) {
      if (readable) return "part";
      // Not before every query has answered: the CDN may still hold this page's stories, and
      // putting the notice in the page's place would cancel their download on a slow phone.
      return page.some((s) => s?.fetchStatus === "fetching") ? "asking" : "page";
    }
    const nothingYet = !readable && !page.some((s) => s?.status === "error");
    return nothingYet || all.some((s) => s?.status === "pending") ? "asking" : "none";
  });
  // A failed query that is asked again counts as loading: until it answers, keep what is on the
  // screen, so the notice does not blink at every attempt.
  const [last, setLast] = useState<Outage>("none");
  if (now !== "asking" && now !== last) setLast(now);
  return now === "asking" ? last : now;
}
