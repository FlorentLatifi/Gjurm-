import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { AboutPage } from "@/features/system/pages/Info";
import { setLang } from "@/shared/i18n";
import { sq } from "@/shared/i18n/sq";

// Two articles in three got their topic from keyword rules while the footer said "AI-generated".
// Topics, tone and names can come from either, so a text that credits the AI names the rules too.
const FROM_EITHER = /topic|tone|name|analys|entit/i;

const inApp = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );

afterEach(() => setLang("en"));

describe("What the site says about AI", () => {
  it("never credits an AI alone with topics, tone or names", () => {
    const heading = "AI analysis"; // on an article's page, when a model analysed it
    const claims = Object.entries(sq).filter(([en]) => /\bAI\b/.test(en) && FROM_EITHER.test(en) && en !== heading);
    expect(claims.length).toBeGreaterThan(5);
    expect(claims.filter(([en]) => !/keyword rules/.test(en)).map(([en]) => en)).toEqual([]);
    expect(claims.filter(([, translated]) => !/rregulla/.test(translated)).map(([en]) => en)).toEqual([]);
  });

  it.each([
    ["en", /^2\. Automatic analysis$/, /An article no model has read gets its topic, tone and names from keyword rules/],
    ["sq", /^2\. Analiza automatike$/, /Një artikull që nuk e ka lexuar asnjë model i merr temën, tonin dhe emrat nga rregulla fjalësh kyçe/],
  ] as const)("explains both methods on the methodology page in %s, whatever the current mode", (lang, heading, rules) => {
    setLang(lang);
    inApp(<AboutPage />);
    expect(screen.getByRole("heading", { name: heading }).nextElementSibling).toHaveTextContent(rules);
  });
});
