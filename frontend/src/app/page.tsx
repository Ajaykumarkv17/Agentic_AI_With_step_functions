'use client';

import { useState, FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import { submitTrip } from '@/lib/api';
import { SOURCE_CITY_SUGGESTIONS } from '@/lib/cities';
import styles from './page.module.css';

const PREFERENCE_OPTIONS = ['food', 'culture', 'adventure', 'relaxation', 'shopping', 'sightseeing'] as const;

const HIGHLIGHTS = [
  { title: 'Real trains and flights', text: 'Train numbers, timings and class fares from live listings.' },
  { title: 'Actual weather', text: 'Day-by-day forecast, or a 3-year average for later dates.' },
  { title: 'Priced to the rupee', text: 'Stays, food, local travel and entry fees added up for your group.' },
];

export default function HomePage() {
  const router = useRouter();
  const [query, setQuery] = useState('');
  const [source, setSource] = useState('');
  const [travelers, setTravelers] = useState(1);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [budget, setBudget] = useState('');
  const [preferences, setPreferences] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  function togglePref(p: string) {
    setPreferences(prev => prev.includes(p) ? prev.filter(x => x !== p) : [...prev, p]);
  }

  function validate(): string[] {
    const errs: string[] = [];
    if (!query.trim()) errs.push('Trip description is required');
    if (query.length > 2000) errs.push('Description must be under 2000 characters');
    if (!source.trim()) errs.push('Tell us which city you are travelling from');
    if (!startDate) errs.push('Start date is required');
    if (!endDate) errs.push('End date is required');
    if (startDate && endDate && startDate > endDate) errs.push('End date must be after start date');
    if (!budget || Number(budget) <= 0) errs.push('Budget must be a positive number');
    return errs;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const errs = validate();
    if (errs.length) { setError(errs.join('. ')); return; }

    setError('');
    setSubmitting(true);
    try {
      const { itinerary_id } = await submitTrip({
        query: query.trim(),
        source: source.trim(),
        travelers,
        dates: { start: startDate, end: endDate },
        budget: Number(budget),
        preferences: preferences.length ? preferences : undefined,
      });
      router.push(`/trip?id=${itinerary_id}`);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Something went wrong');
      setSubmitting(false);
    }
  }

  const today = new Date().toISOString().split('T')[0];

  return (
    <>
      <section className={styles.heroBand}>
        <div className={styles.heroInner}>
          <span className={`${styles.eyebrow} animate-in`}>AI trip planner for India</span>
          <h1 className={`${styles.heroTitle} animate-in stagger-1`}>
            Plan the trip.<br /><span className={styles.accent}>See the real price.</span>
          </h1>
          <p className={`${styles.subtitle} animate-in stagger-2`}>
            Tell us where you start and where you want to go. Our agents search the live web for trains, flights and stays, check the actual weather, and price the whole journey.
          </p>
          <ul className={`${styles.highlights} animate-in stagger-3`}>
            {HIGHLIGHTS.map(h => (
              <li key={h.title} className={styles.highlight}>
                <span className={styles.highlightTitle}>{h.title}</span>
                <span className={styles.highlightText}>{h.text}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <div className={styles.formWrap}>
        <form onSubmit={handleSubmit} className={`${styles.form} animate-in stagger-2`} noValidate>
          <div className={styles.formHeader}>
            <h2>Tell us about your trip</h2>
            <p>It takes about a minute to generate your plan.</p>
          </div>

          <fieldset className={styles.group}>
            <legend className={styles.legend}><span className={styles.step}>1</span> Where and who</legend>
            <div className={styles.rowOrigin}>
              <div className={styles.field}>
                <label className="label" htmlFor="source">Travelling from</label>
                <input
                  id="source"
                  list="source-cities"
                  className="input"
                  placeholder="e.g. Chennai"
                  value={source}
                  onChange={e => setSource(e.target.value)}
                  maxLength={80}
                  autoComplete="off"
                />
                <datalist id="source-cities">
                  {SOURCE_CITY_SUGGESTIONS.map(city => <option key={city} value={city} />)}
                </datalist>
              </div>
              <div className={styles.field}>
                <span className="label" id="travelers-label">Travellers</span>
                <div className={styles.stepper} role="group" aria-labelledby="travelers-label">
                  <button type="button" className={styles.stepBtn} onClick={() => setTravelers(n => Math.max(1, n - 1))} aria-label="Fewer travellers" disabled={travelers <= 1}>&minus;</button>
                  <output className={styles.stepValue} aria-live="polite">{travelers}</output>
                  <button type="button" className={styles.stepBtn} onClick={() => setTravelers(n => Math.min(20, n + 1))} aria-label="More travellers" disabled={travelers >= 20}>+</button>
                </div>
              </div>
            </div>

            <div className={styles.field}>
              <label className="label" htmlFor="query">Describe your trip</label>
              <textarea
                id="query"
                className="textarea"
                placeholder="e.g. A relaxed weekend in Hampi with ruins, sunsets and local food..."
                value={query}
                onChange={e => setQuery(e.target.value)}
                maxLength={2000}
                rows={4}
              />
              <span className={styles.charCount}>{query.length}/2000</span>
            </div>
          </fieldset>

          <fieldset className={styles.group}>
            <legend className={styles.legend}><span className={styles.step}>2</span> When and how much</legend>
            <div className={styles.row}>
              <div className={styles.field}>
                <label className="label" htmlFor="start-date">Start date</label>
                <input id="start-date" type="date" className="input" value={startDate} onChange={e => setStartDate(e.target.value)} min={today} />
              </div>
              <div className={styles.field}>
                <label className="label" htmlFor="end-date">End date</label>
                <input id="end-date" type="date" className="input" value={endDate} onChange={e => setEndDate(e.target.value)} min={startDate || today} />
              </div>
            </div>
            <div className={styles.field}>
              <label className="label" htmlFor="budget">Total budget for the group</label>
              <div className={styles.budgetWrap}>
                <span className={styles.currency} aria-hidden="true">&#8377;</span>
                <input
                  id="budget"
                  type="number"
                  inputMode="numeric"
                  className="input"
                  style={{ paddingLeft: '2.4rem' }}
                  placeholder="50000"
                  value={budget}
                  onChange={e => setBudget(e.target.value)}
                  min={1}
                />
              </div>
            </div>
          </fieldset>

          <fieldset className={styles.group}>
            <legend className={styles.legend}><span className={styles.step}>3</span> What you enjoy <span className={styles.optional}>optional</span></legend>
            <div className={styles.chips}>
              {PREFERENCE_OPTIONS.map(p => (
                <button
                  key={p}
                  type="button"
                  className={`${styles.chip} ${preferences.includes(p) ? styles.chipActive : ''}`}
                  onClick={() => togglePref(p)}
                  aria-pressed={preferences.includes(p)}
                >
                  {p}
                </button>
              ))}
            </div>
          </fieldset>

          {error && <div className={styles.error} role="alert">{error}</div>}

          <button type="submit" className="btn btn-primary" disabled={submitting} style={{ width: '100%', fontSize: '1.05rem' }}>
            {submitting ? 'Creating your itinerary...' : 'Generate my itinerary'}
          </button>
        </form>
      </div>
    </>
  );
}
