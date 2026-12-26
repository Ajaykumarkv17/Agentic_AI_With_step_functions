'use client';

import { useEffect, useState, useCallback, Suspense } from 'react';
import { useSearchParams } from 'next/navigation';
import { getItinerary } from '@/lib/api';
import {
  Itinerary, DayPlan, ActivitySlot, Notice, TransportLeg, TransportOption, StayOption,
  ItinerarySummary, WeatherBasis, Source,
} from '@/types';
import WorkflowStatusView from '@/components/WorkflowStatus';
import styles from './page.module.css';

const SLOT_LABELS = { morning: 'Morning', afternoon: 'Afternoon', evening: 'Evening' } as const;

const MODE_LABEL: Record<string, string> = { train: 'Train', flight: 'Flight', bus: 'Bus', car: 'Taxi' };
const TYPE_LABEL: Record<string, string> = {
  food: 'Food', culture: 'Culture', adventure: 'Adventure', relaxation: 'Relaxation',
  shopping: 'Shopping', transit: 'Travel', sightseeing: 'Sightseeing',
};
const BASIS_LABEL: Record<WeatherBasis, string> = {
  forecast: 'Forecast',
  historical_average: '3-year average',
  typical_month: 'Typical for the month',
};
const COST_LABEL: Record<string, string> = {
  transport: 'Transport', accommodation: 'Stay', food: 'Food', local_transport: 'Local transport',
  activities: 'Activities', contingency: 'Buffer (5%)',
};

export default function TripPage() {
  return (
    <Suspense fallback={null}>
      <TripContent />
    </Suspense>
  );
}

function TripContent() {
  const id = useSearchParams().get('id') ?? '';
  const [itinerary, setItinerary] = useState<Itinerary | null>(null);
  const [phase, setPhase] = useState<'workflow' | 'itinerary'>('workflow');
  const [error, setError] = useState('');

  const loadItinerary = useCallback(async () => {
    try {
      const data = await getItinerary(id);
      setItinerary(data);
      setPhase('itinerary');
    } catch {
      setError('Unable to load the itinerary. Please refresh in a few seconds.');
    }
  }, [id]);

  useEffect(() => {
    getItinerary(id).then(data => {
      if (data?.days?.length) { setItinerary(data); setPhase('itinerary'); }
    }).catch(() => { /* still generating */ });
  }, [id]);

  const handleWorkflowComplete = useCallback((finalStatus: 'completed' | 'failed') => {
    if (finalStatus === 'completed') loadItinerary();
  }, [loadItinerary]);

  if (phase === 'workflow') {
    return (
      <div className="page-container">
        <WorkflowStatusView itineraryId={id} onComplete={handleWorkflowComplete} />
        {error && <div className="notice" style={{ marginTop: 'var(--space-md)' }}>{error}</div>}
      </div>
    );
  }

  if (!itinerary?.days?.length) {
    return (
      <div className="page-container" style={{ textAlign: 'center', paddingTop: '4rem' }}>
        <p style={{ color: 'var(--color-text-muted)' }}>Loading your itinerary...</p>
      </div>
    );
  }

  if (!itinerary.trip || !itinerary.summary?.budget_status) {
    return (
      <div className="page-container" style={{ textAlign: 'center', paddingTop: '4rem' }}>
        <p style={{ color: 'var(--color-text-muted)' }}>
          This itinerary was created by an older version of the planner. Please plan a new trip to see live prices.
        </p>
      </div>
    );
  }

  return <ItineraryView itinerary={itinerary} />;
}

function ItineraryView({ itinerary }: { itinerary: Itinerary }) {
  const { trip, summary, transport_plan: plan } = itinerary;
  const outbound = plan?.outbound ?? null;
  const people = trip?.travelers ?? 1;
  const groupLabel = people === 1 ? '1 traveller' : `${people} travellers`;
  const status = summary.budget_status;
  const budgetPct = status?.budget_inr > 0 ? Math.min((status.estimated_total_inr / status.budget_inr) * 100, 100) : 0;

  const overBudget = !status?.within_budget;

  return (
    <>
      <section className={styles.hero}>
        <div className={styles.heroInner}>
          <span className={`${styles.eyebrow} animate-in`}>
            {itinerary.days.length} days &middot; {groupLabel} &middot; {summary.budget_tier_selected} plan
          </span>
          <h1 className={`${styles.heroTitle} animate-in stagger-1`}>
            {trip.source} <span className={styles.heroArrow} aria-hidden="true">&rarr;</span> {trip.destination}
          </h1>
          {trip.scope_note && <p className={`${styles.scopeNote} animate-in stagger-2`}>{trip.scope_note}</p>}

          <div className={`${styles.routeBanner} animate-in stagger-2`}>
            <div className={styles.routeEndpoint}>
              <span className={styles.routeLabel}>From</span>
              <span className={styles.routeCity}>{trip.source}</span>
              <span className={styles.routeSub}>{trip.source_state}</span>
            </div>
            <div className={styles.routeLine}>
              <div className={styles.routeDots}>
                <span className={styles.routeIcon}>{outbound ? MODE_LABEL[outbound.mode] : 'Trip'}</span>
              </div>
            </div>
            <div className={`${styles.routeEndpoint} ${styles.routeEnd}`}>
              <span className={styles.routeLabel}>To</span>
              <span className={styles.routeCity}>{trip.destination}</span>
              <span className={styles.routeSub}>{trip.destination_state}</span>
            </div>
          </div>

          {outbound ? (
            <ul className={`${styles.routeMeta} animate-in stagger-3`}>
              <li><span>Service</span>{[outbound.name, outbound.number].filter(Boolean).join(' ')}</li>
              {outbound.departure && outbound.arrival && <li><span>Timing</span>{outbound.departure} to {outbound.arrival}</li>}
              {outbound.duration_hours ? <li><span>Duration</span>{formatDuration(outbound.duration_hours)}</li> : null}
              <li><span>Fare{people > 1 ? ` (${people})` : ''}</span>{formatINR(outbound.cost_inr)}</li>
            </ul>
          ) : (
            <p className={styles.scopeNote}>Transport prices were unavailable for this route.</p>
          )}
        </div>
      </section>

      <div className="page-container" style={{ paddingTop: 0 }}>
        <div className={`${styles.tripInfoBar} animate-in stagger-3`}>
          <InfoItem value={formatINR(summary.total_cost_inr)} label="Total estimate" />
          <InfoItem value={formatINR(summary.per_person_inr)} label={people > 1 ? 'Per person' : 'Per traveller'} />
          <InfoItem value={formatINR(status?.budget_inr ?? 0)} label="Your budget" />
          <InfoItem
            value={overBudget ? formatINR(-status.remaining_inr) : formatINR(status.remaining_inr)}
            label={overBudget ? 'Over budget' : 'Left in budget'}
            tone={overBudget ? 'warn' : 'good'}
          />
        </div>
      {itinerary.notices?.length > 0 && (
        <div className={`${styles.notices} animate-in stagger-3`}>
          {itinerary.notices.map((n, i) => <NoticeCard key={i} notice={n} />)}
        </div>
      )}

      {itinerary.transport_options?.length > 0 && (
        <TransportSection
          options={itinerary.transport_options}
          selected={outbound}
          travelers={people}
          hint={outbound?.booking_hint}
          distanceKm={itinerary.route?.distance_km ?? null}
        />
      )}

      {itinerary.stay_options?.length > 0 && (
        <StaySection stays={itinerary.stay_options} chosen={itinerary.days.find(d => d.accommodation)?.accommodation?.name ?? null} />
      )}

      <h2 className={styles.sectionHeading}>Day by day</h2>
      <div className={styles.days}>
        {itinerary.days.map((day, i) => <DayCard key={day.date} day={day} index={i} travelers={people} />)}
      </div>

      <SummarySection summary={summary} budgetPct={budgetPct} travelers={people} />
      <SourcesSection sources={itinerary.sources ?? []} fetchedAt={itinerary.data_fetched_at ?? null} />
      </div>
    </>
  );
}

/* ── Header pieces ── */

function InfoItem({ value, label, tone }: { value: string; label: string; tone?: 'good' | 'warn' }) {
  const color = tone === 'good' ? 'var(--color-success)' : tone === 'warn' ? 'var(--color-error)' : undefined;
  return (
    <div className={styles.tripInfoItem}>
      <span className={styles.tripInfoValue} style={color ? { color } : undefined}>{value}</span>
      <span className={styles.tripInfoLabel}>{label}</span>
    </div>
  );
}

function NoticeCard({ notice }: { notice: Notice }) {
  return <div className="notice"><strong>{prettySection(notice.section)}:</strong> {notice.message}</div>;
}

/* ── Getting there ── */

function TransportSection({ options, selected, travelers, hint, distanceKm }: {
  options: TransportOption[];
  selected: TransportLeg | null;
  travelers: number;
  hint?: string;
  distanceKm: number | null;
}) {
  const sorted = [...options].sort((a, b) => (a.fare_inr ?? Infinity) - (b.fare_inr ?? Infinity));
  return (
    <section className={`${styles.section} animate-in`}>
      <h2 className={styles.sectionHeading}>Getting there</h2>
      <p className={styles.sectionNote}>
        Real services found on the web{distanceKm ? ` for the ${Math.round(distanceKm)} km route` : ''}. Fares are per person unless marked per cab.
        {hint ? ` ${hint}` : ''}
      </p>
      <ul className={styles.optionList}>
        {sorted.map(option => {
          const isPlanned = !!selected && option.mode === selected.mode &&
            (option.number ? option.number === selected.number : option.name === selected.name);
          return (
            <li key={option.id} className={`${styles.optionCard} ${isPlanned ? styles.optionSelected : ''}`}>
              <span className={styles.modeTag}>{MODE_LABEL[option.mode] ?? option.mode}</span>
              <div className={styles.optionMain}>
                <span className={styles.optionName}>
                  {[option.name, option.number].filter(Boolean).join(' ')}
                  {isPlanned && <span className={styles.plannedTag}>In your plan</span>}
                </span>
                <span className={styles.optionMeta}>
                  {option.departure && option.arrival ? `${option.departure} to ${option.arrival}` : 'Departs on demand'}
                  {option.arrival_day_offset ? ` (+${option.arrival_day_offset} day)` : ''}
                  {option.duration_hours ? ` · ${formatDuration(option.duration_hours)}` : ''}
                  {option.frequency ? ` · ${option.frequency}` : ''}
                </span>
                {option.transfer?.cost_inr ? (
                  <span className={styles.optionMeta}>
                    Then {option.transfer.description ?? `${option.transfer.mode ?? 'transfer'} to the destination`}
                    {` (about ${formatINR(option.transfer.cost_inr)})`}
                  </span>
                ) : null}
              </div>
              <div className={styles.optionFare}>
                {option.fare_inr ? (
                  <>
                    <span className={styles.fareValue}>{formatINR(option.fare_inr)}</span>
                    <span className={styles.fareUnit}>
                      {option.fare_unit === 'per_vehicle' ? 'per cab' : travelers > 1 ? 'per person' : 'fare'}
                    </span>
                  </>
                ) : (
                  <span className={styles.fareUnit}>Fare not found</span>
                )}
                {Object.keys(option.fares_by_class ?? {}).length > 1 && (
                  <span className={styles.fareClasses}>
                    {Object.entries(option.fares_by_class).map(([cls, fare]) => `${cls} ${formatINR(fare)}`).join(' · ')}
                  </span>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function StaySection({ stays, chosen }: { stays: StayOption[]; chosen: string | null }) {
  return (
    <section className={`${styles.section} animate-in`}>
      <h2 className={styles.sectionHeading}>Where to stay</h2>
      <p className={styles.sectionNote}>Current nightly rates for a double room.</p>
      <ul className={styles.stayGrid}>
        {stays.map(stay => (
          <li key={stay.name} className={`${styles.stayCard} ${stay.name === chosen ? styles.optionSelected : ''}`}>
            <span className={styles.stayType}>{stay.type}{stay.price_band ? ` · ${stay.price_band}` : ''}</span>
            <span className={styles.stayName}>{stay.name}</span>
            <span className={styles.optionMeta}>
              {[stay.area, stay.rating ? `${stay.rating.toFixed(1)} / 5` : null].filter(Boolean).join(' · ')}
            </span>
            <span className={styles.stayPrice}>
              {stay.cost_per_night_inr ? `${formatINR(stay.cost_per_night_inr)} / night` : 'Rate not found'}
              {stay.name === chosen && <span className={styles.plannedTag}>In your plan</span>}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/* ── Day card ── */

function DayCard({ day, index, travelers }: { day: DayPlan; index: number; travelers: number }) {
  const [expanded, setExpanded] = useState(index === 0);
  const w = day.weather;
  const legs = [day.transport, day.return_transport].filter((l): l is TransportLeg => !!l);

  return (
    <article className={`${styles.dayCard} animate-in`} style={{ animationDelay: `${index * 0.08}s` }}>
      <span className={styles.dayMarker}>{index + 1}</span>
      <button className={styles.dayHeader} onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>
        <div className={styles.dayHeaderLeft}>
          <h3 className={styles.dayTitle}>Day {index + 1}{day.theme ? `: ${day.theme}` : ` in ${day.destination}`}</h3>
          <span className={styles.dayDate}>{formatDate(day.date)}</span>
        </div>
        <div className={styles.dayMeta}>
          {w?.temp_max != null && (
            <span className={styles.weatherPill} title={w.basis ? BASIS_LABEL[w.basis] : undefined}>
              {w.conditions ? `${w.conditions}, ` : ''}{Math.round(w.temp_min ?? w.temp_max)}&ndash;{Math.round(w.temp_max)}&deg;C
              {w.precipitation_pct != null && w.precipitation_pct >= 40 ? ` · ${Math.round(w.precipitation_pct)}% rain` : ''}
            </span>
          )}
          <span className={styles.dayCost}>{formatINR(day.day_cost_inr)}</span>
          <span className={`${styles.chevron} ${expanded ? styles.chevronOpen : ''}`} aria-hidden="true">&#9656;</span>
        </div>
      </button>

      {expanded && (
        <div className={styles.dayBody}>
          {w?.basis && w.basis !== 'forecast' && (
            <p className={styles.basisNote}>Weather: {BASIS_LABEL[w.basis].toLowerCase()} for these dates, not a live forecast.</p>
          )}
          {w?.advisory && <div className={styles.weatherAdvisory}>{w.advisory}</div>}

          <div className={styles.slots}>
            {(Object.keys(SLOT_LABELS) as Array<keyof typeof SLOT_LABELS>).map(slot => (
              <SlotCard key={slot} label={SLOT_LABELS[slot]} activity={day.slots[slot]} />
            ))}
          </div>
          {travelers > 1 && <p className={styles.perPersonNote}>Activity prices are per person.</p>}

          <div className={styles.logisticsRow}>
            {legs.map(leg => <LegCard key={leg.direction} leg={leg} travelers={travelers} full={legs.length === 1 && !day.accommodation} />)}
            {day.accommodation && (
              <div className={`${styles.logisticsCard} ${legs.length === 0 ? styles.logisticsCardFull : ''}`}>
                <span className={styles.modeTag}>Stay</span>
                <div className={styles.logisticsContent}>
                  <span className={styles.logisticsTitle}>{day.accommodation.name ?? 'Accommodation'}</span>
                  <span className={styles.logisticsDetail}>
                    {[day.accommodation.type, day.accommodation.area, day.accommodation.rooms > 1 ? `${day.accommodation.rooms} rooms` : null].filter(Boolean).join(' · ')}
                  </span>
                  <span className={styles.logisticsCost}>
                    {formatINR(day.accommodation.cost_per_night_inr)}/night{day.accommodation.estimated ? ' (estimate)' : ''}
                  </span>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </article>
  );
}

function LegCard({ leg, travelers, full }: { leg: TransportLeg; travelers: number; full: boolean }) {
  const title = leg.direction === 'outbound' ? `${leg.from} to ${leg.to}` : `${leg.from} to ${leg.to} (return)`;
  const times = leg.direction === 'outbound' && leg.departure && leg.arrival
    ? `Departs ${formatDate(leg.departure_date)} ${leg.departure}, arrives ${formatDate(leg.arrival_date)} ${leg.arrival}`
    : leg.direction === 'return' ? `Leave ${formatDate(leg.departure_date)}` : null;
  return (
    <div className={`${styles.logisticsCard} ${full ? styles.logisticsCardFull : ''}`}>
      <span className={styles.modeTag}>{MODE_LABEL[leg.mode] ?? leg.mode}</span>
      <div className={styles.logisticsContent}>
        <span className={styles.logisticsTitle}>{title}</span>
        <span className={styles.logisticsDetail}>
          {[[leg.name, leg.number].filter(Boolean).join(' '), leg.fare_class ? `class ${leg.fare_class}` : null,
            leg.duration_hours ? formatDuration(leg.duration_hours) : null].filter(Boolean).join(' · ')}
        </span>
        {times && <span className={styles.logisticsDetail}>{times}</span>}
        {leg.transfer?.description && <span className={styles.logisticsDetail}>Then: {leg.transfer.description}</span>}
        {leg.note && <span className={styles.logisticsDetail}>{leg.note}</span>}
        <span className={styles.logisticsCost}>
          {formatINR(leg.cost_inr)}{travelers > 1 ? ` for ${travelers}` : ''}{leg.estimated ? ' (estimate)' : ''}
        </span>
      </div>
    </div>
  );
}

function SlotCard({ label, activity }: { label: string; activity: ActivitySlot }) {
  return (
    <div className={`${styles.slot} ${activity.is_festival_event ? styles.slotFestival : ''}`}>
      <div className={styles.slotHeader}>
        <span className={styles.slotTime}>{label}</span>
        <span className={styles.slotType}>{TYPE_LABEL[activity.type] ?? activity.type}</span>
      </div>
      <h4 className={styles.slotTitle}>{activity.activity}</h4>
      <p className={styles.slotDesc}>{activity.description}</p>
      <span className={styles.slotCost}>
        {activity.type === 'transit' ? 'Fare counted above' : activity.estimated_cost_inr > 0 ? formatINR(activity.estimated_cost_inr) : 'Free'}
        {activity.verified && activity.type !== 'transit' && <span className={styles.verified} title="Price matches a researched listing"> · researched</span>}
      </span>
      {activity.is_festival_event && <span className="badge badge-running" style={{ marginTop: 8, alignSelf: 'flex-start' }}>Festival Event</span>}
    </div>
  );
}

/* ── Summary ── */

function SummarySection({ summary, budgetPct, travelers }: { summary: ItinerarySummary; budgetPct: number; travelers: number }) {
  const status = summary.budget_status;
  const breakdown = Object.entries(summary.cost_breakdown ?? {}).filter(([, v]) => v > 0);
  const maxPart = Math.max(...breakdown.map(([, v]) => v), 1);
  return (
    <section className={`${styles.summary} animate-in`}>
      <h2>Trip Summary</h2>
      <div className={styles.summaryGrid}>
        <div className={styles.summaryCard}>
          <span className={styles.summaryLabel}>Total estimate</span>
          <span className={styles.summaryValue}>{formatINR(summary.total_cost_inr)}</span>
        </div>
        <div className={styles.summaryCard}>
          <span className={styles.summaryLabel}>{travelers > 1 ? 'Per person' : 'Plan tier'}</span>
          <span className={styles.summaryValue} style={{ textTransform: travelers > 1 ? undefined : 'capitalize' }}>
            {travelers > 1 ? formatINR(summary.per_person_inr) : summary.budget_tier_selected}
          </span>
        </div>
        <div className={styles.summaryCard}>
          <span className={styles.summaryLabel}>{status.within_budget ? 'Under budget by' : 'Over budget by'}</span>
          <span className={styles.summaryValue} style={{ color: status.within_budget ? 'var(--color-success)' : 'var(--color-error)' }}>
            {formatINR(Math.abs(status.remaining_inr))}
          </span>
        </div>
      </div>

      {status.budget_inr > 0 && (
        <div className={styles.budgetBar}>
          <div className={styles.budgetBarHeader}>
            <span className={styles.budgetBarLabel}>Budget used ({summary.budget_tier_selected} plan)</span>
            <span className={styles.budgetBarAmount}>{Math.round((status.estimated_total_inr / status.budget_inr) * 100)}%</span>
          </div>
          <div className={styles.budgetTrack}><div className={`${styles.budgetFill} ${status.within_budget ? '' : styles.budgetFillOver}`} style={{ width: `${budgetPct}%` }} /></div>
          <div className={styles.budgetLabels}>
            <span>Estimated: {formatINR(status.estimated_total_inr)}</span>
            <span>Budget: {formatINR(status.budget_inr)}</span>
          </div>
        </div>
      )}

      {breakdown.length > 0 && (
        <ul className={styles.breakdownList} aria-label="Cost breakdown">
          {breakdown.map(([key, value]) => (
            <li key={key} className={styles.breakdownRow}>
              <span className={styles.breakdownLabel}>{COST_LABEL[key] ?? key}</span>
              <span className={styles.breakdownTrack}><span className={styles.breakdownFill} style={{ width: `${(value / maxPart) * 100}%` }} /></span>
              <span className={styles.breakdownValue}>{formatINR(value)}</span>
            </li>
          ))}
        </ul>
      )}

      <div className={styles.summaryColumns} style={{ marginTop: 'var(--space-xl)' }}>
        {summary.savings_tips?.length > 0 && (
          <div className={styles.summarySection}>
            <h3>Ways to save</h3>
            <ul className={styles.list}>{summary.savings_tips.map((tip, i) => <li key={i}>{tip}</li>)}</ul>
          </div>
        )}
        {summary.packing_advisory?.length > 0 && (
          <div className={styles.summarySection}>
            <h3>Packing advisory</h3>
            <ul className={styles.list}>{summary.packing_advisory.map((item, i) => <li key={i}>{item}</li>)}</ul>
          </div>
        )}
        {summary.local_tips?.length > 0 && (
          <div className={styles.summarySection}>
            <h3>Local tips</h3>
            <ul className={styles.list}>{summary.local_tips.map((tip, i) => <li key={i}>{tip}</li>)}</ul>
          </div>
        )}
        {summary.highlighted_experiences?.length > 0 && (
          <div className={styles.summarySection}>
            <h3>Top experiences</h3>
            <ul className={styles.experienceList}>
              {summary.highlighted_experiences.map((item, i) => (
                <li key={i} className={styles.experienceItem}>
                  <span className={styles.experienceNumber}>{i + 1}</span>
                  {item}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}

function SourcesSection({ sources, fetchedAt }: { sources: Source[]; fetchedAt: string | null }) {
  if (!sources.length) return null;
  const domains = new Map<string, Source>();
  sources.forEach(s => { if (!domains.has(s.domain)) domains.set(s.domain, s); });
  return (
    <section className={styles.sources} aria-label="Data sources">
      <h3>Where this data came from</h3>
      <p className={styles.sectionNote}>
        Live web research{fetchedAt ? ` on ${formatDateTime(fetchedAt)}` : ''} plus the Open-Meteo weather service. Always confirm fares before booking.
      </p>
      <ul className={styles.sourceList}>
        {[...domains.values()].slice(0, 14).map(s => (
          <li key={s.domain}>
            <a className={styles.sourceLink} href={s.url} target="_blank" rel="noopener noreferrer">{s.domain}</a>
          </li>
        ))}
      </ul>
    </section>
  );
}

/* ── Helpers ── */

function formatINR(n: number | string): string {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(Number(n));
}

function formatDate(iso: string): string {
  return new Date(`${iso.slice(0, 10)}T00:00:00`).toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short' });
}

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function formatDuration(hours: number): string {
  const h = Math.floor(hours);
  const m = Math.round((hours - h) * 60);
  return m ? `${h}h ${m}m` : `${h}h`;
}

function prettySection(section: string): string {
  return section.replace(/_/g, ' ').replace(/^\w/, c => c.toUpperCase());
}
