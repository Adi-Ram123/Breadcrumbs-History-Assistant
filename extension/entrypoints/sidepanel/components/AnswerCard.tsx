import { useEffect, useState } from 'react';
import { answerSegments } from '../../../lib/answerText';
import { provenanceText, reasonText, sourcesHeading, writingStatus } from '../../../lib/copy';
import { rowTitle } from '../../../lib/rows';
import type { Exchange } from '../../../lib/thread';
import { DiagnosticsLine } from './DiagnosticsLine';
import { InfoIcon, ShieldCheckIcon } from './Icons';
import { ReadAs } from './ReadAs';
import { type OpenUrl, openHandler, ResultList } from './ResultList';

/** Seconds spent so far, shown from 2 s on. Uses the performance clock, so no wall-clock read. */
function Elapsed() {
  const [start] = useState(() => performance.now());
  const [s, setS] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setS(Math.floor((performance.now() - start) / 1000)), 1000);
    return () => clearInterval(t);
  }, [start]);
  return s >= 2 ? <span className="elapsed">· {s} s</span> : null;
}

function Status({ label }: { label: string }) {
  return (
    <div className="writing" role="status">
      <span className="pulse-dot" aria-hidden="true" />
      <span>{label}</span>
      <Elapsed />
    </div>
  );
}

/** While /ask runs: the shape of the card to come (chips, three rows), so nothing jumps when it lands. */
function SearchingCard() {
  return (
    <article className="card2" aria-busy="true">
      <Status label="Searching your history…" />
      <div className="sk-chips" aria-hidden="true">
        {[64, 112, 84].map((w) => (
          <span key={w} className="sk" style={{ width: w }} />
        ))}
      </div>
      <ul className="rows" aria-hidden="true">
        {[78, 62, 70].map((w) => (
          <li key={w} className="sk-row">
            <span className="sk sk-rank" />
            <span className="sk-tx">
              <span className="sk" style={{ width: `${w}%` }} />
              <span className="sk sk-m" />
            </span>
          </li>
        ))}
      </ul>
    </article>
  );
}

export function AnswerCard(props: {
  exchange: Exchange;
  tz: string;
  nowMs: number;
  latest: boolean;
  showDiag: boolean;
  onToggleRows: () => void;
  onToggleMore: () => void;
  onToggleDiag: () => void;
  onOpen: OpenUrl;
}) {
  const { exchange, tz, nowMs, latest, showDiag, onToggleRows, onToggleMore, onToggleDiag, onOpen } = props;
  const { card } = exchange;
  if (card.phase === 'asking') return <SearchingCard />;
  if (card.phase !== 'writing' && card.phase !== 'answered') return null;

  const { ask } = card;
  const results = ask.results;
  const answered = card.phase === 'answered' ? card : null;
  const cited = answered?.answer.cited ?? [];
  const rankOf = new Map(results.map((r, i) => [r.id, i + 1]));
  const citedRanks = cited.map((id) => rankOf.get(id)).filter((n): n is number => n !== undefined);
  const fold = latest || !answered ? null : { open: exchange.rowsOpen, count: results.length, onToggle: onToggleRows };
  const rowsShown = fold ? fold.open : true;
  let word = 0; // reveal order of the answer's words and chips

  return (
    <article className="card2" aria-busy={answered ? undefined : true}>
      {!answered ? (
        <>
          <Status label={writingStatus(results.length)} />
          <div className="sk-ans" aria-hidden="true">
            <span className="sk" style={{ width: '92%' }} />
            <span className="sk" style={{ width: '58%' }} />
          </div>
        </>
      ) : (
        <>
          <p className={latest ? 'ans reveal' : 'ans clamp'}>
            {answerSegments(answered.answer, results).map((seg, i) =>
              seg.kind === 'text' ? (
                <span key={i}>
                  {seg.text.split(/(\s+)/).map((w, j) =>
                    /^\s*$/.test(w) ? (
                      w
                    ) : (
                      <span key={j} className="w" style={{ '--i': word++ } as React.CSSProperties}>
                        {w}
                      </span>
                    ),
                  )}
                </span>
              ) : (
                <a
                  key={i}
                  className="cite w"
                  style={{ '--i': word++ } as React.CSSProperties}
                  href={seg.result.url}
                  target="_blank"
                  rel="noopener"
                  aria-label={`Source ${seg.rank}: ${rowTitle(seg.result)}`}
                  title={rowTitle(seg.result)}
                  onClick={openHandler(seg.result.url, onOpen)}
                >
                  {seg.rank}
                </a>
              ),
            )}
          </p>
          {answered.mode === 'llm' && (
            <p className="why">
              <ShieldCheckIcon />
              {provenanceText(citedRanks.length)}
            </p>
          )}
          {answered.mode === 'template' && answered.reason && (
            <p className="why">
              <InfoIcon />
              {reasonText(answered.reason)}
            </p>
          )}
        </>
      )}
      <ReadAs intent={ask.intent} tz={tz} nowMs={nowMs} results={results} citedRanks={citedRanks} fold={fold} />
      {rowsShown && (
        <>
          <h3 className="srchead">{sourcesHeading(results.length, answered ? citedRanks.length : null)}</h3>
          <ResultList results={results} cited={cited} moreOpen={exchange.moreOpen} onToggleMore={onToggleMore} tz={tz} nowMs={nowMs} onOpen={onOpen} />
        </>
      )}
      {answered && showDiag && (
        <DiagnosticsLine
          mode={answered.mode}
          intent={ask.intent}
          timings={ask.timings_ms}
          writeMs={answered.writeMs}
          tz={tz}
          open={exchange.diagOpen}
          onToggle={onToggleDiag}
        />
      )}
    </article>
  );
}
