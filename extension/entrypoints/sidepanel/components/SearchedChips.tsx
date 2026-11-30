import type { Intent } from '../../../lib/api/client';
import { type ChipKind, searchChips } from '../../../lib/searchChips';
import { CalendarIcon, GlobeIcon, HashIcon, LayersIcon, OrderIcon, QuoteIcon, SearchIcon } from './Icons';

function ChipIcon({ kind, intent }: { kind: ChipKind; intent: Intent }) {
  switch (kind) {
    case 'kind':
      return intent.kind === 'search' ? <SearchIcon size={12} /> : intent.kind === 'visit' ? <GlobeIcon /> : <LayersIcon />;
    case 'time':
      return <CalendarIcon />;
    case 'site':
      return <GlobeIcon />;
    case 'topic':
      return <QuoteIcon />;
    case 'limit':
      return <HashIcon />;
    case 'order':
      return <OrderIcon />;
  }
}

/** "Searched [Searches] [Sun, Nov 29 · all day] [“ramen”] [Newest first]": how the question was read. */
export function SearchedChips({ intent, tz }: { intent: Intent; tz: string }) {
  return (
    <div className="chips">
      <span className="chips-k">Searched</span>
      <ul aria-label="How your question was read">
        {searchChips(intent, tz).map((c) => (
          <li key={c.kind} className={`chip chip-${c.kind}`}>
            <ChipIcon kind={c.kind} intent={intent} />
            {c.label}
          </li>
        ))}
      </ul>
    </div>
  );
}
