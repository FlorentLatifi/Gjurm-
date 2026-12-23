import { useTitle } from "@/shared/hooks/useTitle";
import { t } from "@/shared/i18n";
import { formatTime } from "@/shared/lib/format";

import "./system.css";

interface OutageProps {
  /** When the page last asked and got no news. */
  triedAt: number | null;
  asking: boolean;
  onRetry: () => void;
}

/**
 * In place of a page with nothing to show: a notice to readers, set as the front page's lead.
 * It says whose fault it is, what the reader has to do (nothing) and when the page last tried.
 */
export function OutagePage({ triedAt, asking, onRetry }: OutageProps) {
  useTitle(t("The news cannot be shown right now"));
  return (
    <section className="outage" aria-labelledby="outage-title">
      <p className="outage__kicker">
        {/* the ë's two marks, one of them not printed */}
        <span className="outage__marks" aria-hidden="true" />
        {t("Notice to readers")}
      </p>
      {/* the button is outside: a screen reader reads an alert again whenever its text changes */}
      <div role="alert">
        <h1 id="outage-title">{t("The news cannot be shown right now")}</h1>
        <p className="outage__text">
          {t("GJURMË cannot reach its own database, so the stories do not open. The fault is ours, not your connection’s.")}
        </p>
        <p className="outage__text">
          {t("You do not need to reload: this page asks again every 5 minutes and shows the news as soon as it is back.")}
        </p>
      </div>
      <p className="outage__foot">
        {/* not `disabled`: that would drop the keyboard focus */}
        <button type="button" className="btn" aria-disabled={asking} onClick={() => !asking && onRetry()}>
          {asking ? t("Asking…") : t("Ask now")}
        </button>
        {triedAt !== null && <span>{t("Last tried at {time}", { time: formatTime(triedAt) })}</span>}
      </p>
    </section>
  );
}

/** Above a page that still has something to show. */
export function OutageLine({ copy }: { copy: boolean }) {
  return (
    <p className="notice" role="status">
      <strong>{t("The news is not being updated right now.")}</strong>{" "}
      {/* short enough for the two lines a phone gives a notice */}
      {copy ? t("This is an earlier copy of the page.") : t("Our database is not answering.")}
    </p>
  );
}
