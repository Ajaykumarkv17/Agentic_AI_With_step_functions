// ── Trip Request ──

export interface TripRequest {
  query: string;
  /** City the traveller starts from. */
  source: string;
  dates: {
    start: string;
    end: string;
  };
  budget: number;
  travelers?: number;
  preferences?: string[];
}

// ── Itinerary ──

export interface Itinerary {
  itinerary_id: string;
  trip_request: TripRequest;
  trip: TripInfo;
  transport_plan: {
    outbound: TransportLeg | null;
    return: TransportLeg | null;
  };
  /** Every real option found for getting there (trains, flights, buses, taxi). */
  transport_options: TransportOption[];
  /** Real places to stay with current nightly rates. */
  stay_options: StayOption[];
  route?: { distance_km?: number | null; drive_hours?: number | null; notes?: string | null } | null;
  days: DayPlan[];
  summary: ItinerarySummary;
  notices: Notice[];
  sources: Source[];
  data_fetched_at?: string | null;
  created_at: string;
}

export interface TripInfo {
  source: string;
  source_state?: string;
  destination: string;
  destination_state?: string;
  travelers: number;
  num_days: number;
  nights: number;
  rooms: number;
  scope_note?: string | null;
}

export interface Source {
  url: string;
  domain: string;
}

export interface CostBreakdown {
  transport: number;
  accommodation: number;
  food: number;
  local_transport: number;
  activities: number;
  contingency?: number;
}

export interface ItinerarySummary {
  total_cost_inr: number;
  per_person_inr: number;
  cost_breakdown: CostBreakdown;
  packing_advisory: string[];
  highlighted_experiences: string[];
  local_tips: string[];
  savings_tips: string[];
  budget_tier_selected: 'economy' | 'comfort';
  budget_status: {
    budget_inr: number;
    estimated_total_inr: number;
    remaining_inr: number;
    within_budget: boolean;
  };
  weather_basis?: WeatherBasis | 'mixed' | null;
  planner?: 'llm' | 'deterministic';
}

export type WeatherBasis = 'forecast' | 'historical_average' | 'typical_month';

export interface DayPlan {
  date: string;
  destination: string;
  theme?: string;
  weather: DayWeather;
  slots: {
    morning: ActivitySlot;
    afternoon: ActivitySlot;
    evening: ActivitySlot;
  };
  /** First leg of the day (outbound on day 1, return on the last day). */
  transport?: TransportLeg | null;
  /** Second leg when the whole trip is a single day. */
  return_transport?: TransportLeg | null;
  accommodation?: AccommodationDetail | null;
  cost_breakdown?: Partial<CostBreakdown>;
  day_cost_inr: number;
}

export interface DayWeather {
  temp_min: number | null;
  temp_max: number | null;
  precipitation_pct: number | null;
  conditions: string | null;
  advisory?: string | null;
  basis?: WeatherBasis | null;
}

export type ActivityType = 'food' | 'culture' | 'adventure' | 'relaxation' | 'shopping' | 'transit' | 'sightseeing';

export interface ActivitySlot {
  activity: string;
  type: ActivityType;
  description: string;
  /** Cost per person. */
  estimated_cost_inr: number;
  is_festival_event?: boolean;
  /** True when the price matches a researched listing. */
  verified?: boolean;
}

export type TransportMode = 'train' | 'flight' | 'bus' | 'car';

export interface TransferInfo {
  mode?: string | null;
  distance_km?: number | null;
  cost_inr?: number | null;
  duration_hours?: number | null;
  description?: string | null;
}

export interface TransportLeg {
  direction: 'outbound' | 'return';
  mode: TransportMode;
  name?: string | null;
  number?: string | null;
  from: string;
  to: string;
  from_station?: string | null;
  to_station?: string | null;
  departure?: string | null;
  arrival?: string | null;
  departure_date: string;
  arrival_date: string;
  reaches_destination_at?: string | null;
  duration_hours?: number | null;
  fare_class?: string | null;
  cost_per_person_inr?: number | null;
  /** Total for the whole group, including transfers. */
  cost_inr: number;
  transfer?: TransferInfo | null;
  frequency?: string | null;
  booking_hint?: string;
  estimated?: boolean;
  note?: string | null;
}

export interface TransportOption {
  id: string;
  mode: TransportMode;
  name?: string | null;
  number?: string | null;
  from?: string | null;
  to?: string | null;
  departure?: string | null;
  arrival?: string | null;
  duration_hours?: number | null;
  arrival_day_offset?: number;
  fares_by_class: Record<string, number>;
  fare_inr?: number | null;
  fare_unit: 'per_person' | 'per_vehicle';
  frequency?: string | null;
  transfer?: TransferInfo | null;
}

export interface StayOption {
  name: string;
  type: 'hotel' | 'hostel' | 'homestay' | 'resort' | 'guesthouse';
  area?: string | null;
  price_band?: 'budget' | 'mid' | 'premium' | null;
  cost_per_night_inr?: number | null;
  rating?: number | null;
  highlights?: string[];
}

export interface AccommodationDetail {
  name?: string | null;
  type?: StayOption['type'] | null;
  area?: string | null;
  cost_per_night_inr: number;
  rooms: number;
  rating?: number | null;
  estimated?: boolean;
}

export interface Notice {
  section: string;
  message: string;
  type: 'fallback_data' | 'stale_data' | 'best_effort' | 'data_gap' | 'info';
}

// ── Workflow Status ──

export interface WorkflowStatus {
  itinerary_id: string;
  status: 'started' | 'agents_running' | 'merging' | 'completed' | 'failed';
  agents: {
    destination_researcher: AgentStatus;
    budget_optimizer: AgentStatus;
    weather_analyzer: AgentStatus;
    experience_curator: AgentStatus;
  };
  updated_at: string;
}

export type AgentStatus = 'pending' | 'running' | 'completed' | 'failed' | 'fallback';
