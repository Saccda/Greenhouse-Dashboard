// ── Sensor / Reading types ────────────────────────────────────────────────

export interface FieldReading {
  value:     number;
  timestamp: string;
}

/** Latest readings keyed by field name (temperature, humidity, relay1 …) */
export type LatestReadings = Record<string, FieldReading>;

export interface RelayStatus {
  key:          string;           // "relay1" | "relay2" | "relay3" | "CH1".."CH8" (campus)
  label:        string;           // e.g. "Cooling System"
  icon:         string;           // lucide icon name
  description:  string;           // short subtitle shown in the HMI card
  state:        "ON" | "OFF" | "UNKNOWN";
  value:        number | null;
  timestamp:    string | null;
  controllable: boolean;          // true → UI offers a direct on/off toggle (campus channels)
}

export interface Alert {
  type:    "warning" | "danger" | "info";
  field:   string;
  message: string;
}

// ── API response shapes ───────────────────────────────────────────────────

export interface LatestResponse {
  farm:             string;
  timestamp:        string;
  is_online:        boolean;
  data_age_minutes: number | null;
  last_seen:        string | null;
  readings:         LatestReadings;
  relays:           RelayStatus[];
  alerts:           Alert[];
}

export interface TimePoint {
  time:  string;
  value: number;
}

export interface HistoryResponse {
  farm:        string;
  range:       string;
  aggregation: string;
  series:      Record<string, TimePoint[]>;
}

/** Real highest/lowest readings — not window averages like HistoryResponse. */
export interface FieldExtremes {
  max: TimePoint | null;
  min: TimePoint | null;
}

export interface ExtremesResponse {
  farm:     string;
  range:    string;
  extremes: Record<string, FieldExtremes>;
}

export interface SprayEvent {
  start_time:        string;
  end_time:          string;
  duration_minutes:  number;
  ongoing:           boolean;
  incomplete?:       boolean;
}

export interface SprayStats {
  spray_events:            SprayEvent[];
  total_sprays:             number;
  total_spray_minutes:      number;
  avg_spray_minutes:        number;
  total_spray_display:      string;
  estimated_water_liters:   number | null;   // null when the farm's fogger layout isn't configured yet
  data_status:              "fresh" | "stale" | "no_data";
  last_data_time:           string | null;
}

export interface SprayStatsResponse {
  farm:  string;
  stats: SprayStats;
}

// ── Farm types ────────────────────────────────────────────────────────────

export interface Farm {
  id:           string;
  display_name: string;
  location:     string;
  measurement:  string;
  // Optional: a farm configured without coordinates gets no weather panel
  // rather than another site's forecast.
  latitude?:    number | null;
  longitude?:   number | null;
  /**
   * How this farm's water figure is obtained. Alternatives, not a hierarchy:
   * the runtime estimate exists BECAUSE there is no meter, so a farm with one
   * does not want both.
   */
  water_source?: "measured" | "estimated" | "none";
  /** Whether soil probes are fitted. False everywhere today. */
  has_soil_sensors?: boolean;
  /**
   * Which history series carries the spray pump: "relay3" on Kampot and Kep,
   * "CH2" on campus. Sent by the API rather than mapped here, so the chart
   * shades the right channel without the frontend keeping its own copy of the
   * wiring. Optional for older responses; callers fall back to "relay3".
   */
  spray_field?: string;
  /**
   * Soil probes fitted to this farm, in configured order — empty when none
   * are. Sent as data rather than assumed, so the dashboard draws whatever is
   * installed without knowing any probe name in advance: adding a second probe
   * is a backend config edit, not a frontend release.
   */
  soil_probes?: SoilProbe[];
  /**
   * The cooling-tank probe, when fitted. Same shape as a soil probe because
   * it is the same kind of thing — a named reading with a unit and a range.
   */
  water_temp?: SoilProbe | null;
  /** Electricity meter channels, when fitted. Empty for farms without one. */
  energy?: SoilProbe[];
}

export interface SoilProbe {
  /** Series name in /history and /latest, e.g. "soil_moisture". */
  field: string;
  label: string;
  unit:  string;
  /** Instrument range for chart bounds — not the range of readings so far. */
  min?:  number | null;
  max?:  number | null;
  depth_cm?: number | null;
  /**
   * Which decision this reading serves: "conditions" (irrigation) or
   * "nutrients" (feeding). They arrive on separate topics and are acted on by
   * different people, so they get separate cards.
   */
  group?: string | null;
}

export interface FarmsResponse {
  farms: Farm[];
}

// ── Dashboard aggregated state ────────────────────────────────────────────

export interface DashboardState {
  latest:     LatestResponse  | null;
  history:    HistoryResponse | null;
  sprayStats: SprayStatsResponse | null;
  farms:      Farm[];
  isLoading:  boolean;
  error:      string | null;
  connectionStatus: "connected" | "disconnected" | "reconnecting";
  lastUpdated: string | null;
}

// ── API utility responses ─────────────────────────────────────────────────

export interface HealthResponse {
  status:    string;
  influxdb:  string;
  timestamp: string;
}

// ── Time range / aggregation helpers ─────────────────────────────────────

export type TimeRange = "-1h" | "-6h" | "-12h" | "-24h" | "-3d" | "-7d" | "-30d";
export type Aggregation = "1m" | "5m" | "15m" | "1h" | "6h" | "1d";

export interface TimeRangeOption {
  label: string;
  value: TimeRange;
  defaultAgg: Aggregation;
}

export const TIME_RANGE_OPTIONS: TimeRangeOption[] = [
  { label: "1 Hour",   value: "-1h",  defaultAgg: "1m"  },
  { label: "6 Hours",  value: "-6h",  defaultAgg: "5m"  },
  { label: "12 Hours", value: "-12h", defaultAgg: "15m" },
  { label: "24 Hours", value: "-24h", defaultAgg: "15m" },
  { label: "3 Days",   value: "-3d",  defaultAgg: "1h"  },
  { label: "7 Days",   value: "-7d",  defaultAgg: "1h"  },
  { label: "30 Days",  value: "-30d", defaultAgg: "1d"  },
];

/** One day as reported by the flow meter. */
export interface WaterReading {
  timestamp:        string;
  start_totalizer:  number | null;
  last_totalizer:   number | null;
  /** null when the meter reset that day — the figure would measure the reset. */
  consumption:        number | null;
  /** The same figure in litres, for comparison with the runtime estimate. */
  consumption_liters: number | null;
  meter_reset:        boolean;
}

export interface WaterResponse {
  farm:           string;
  /** Only PP Campus has a meter; it is a development-stage installation. */
  has_meter:       boolean;
  /** The meter's own unit, e.g. "m3". null when the farm has no meter. */
  unit:            string | null;
  /** Display form of the same, e.g. "m³". */
  unit_label:      string | null;
  liters_per_unit: number | null;
  /** Whether the unit was confirmed against the hardware, or is an assumption. */
  unit_confirmed:  boolean;
  readings:       WaterReading[];
  /** Why readings is empty, when it is. */
  reason:         string | null;
}

/** GET /api/sensors/last-spray — answered from the permanent spray log. */
export interface LastSprayResponse {
  farm: string;
  /** locked: pump guard holds the pump off · alarm: hot on 2+ days since the
   *  last spray · watch: hot on 1 day · ok · unknown: not synced / not watched */
  status: "ok" | "watch" | "alarm" | "locked" | "unknown";
  last_spray: {
    start_time: string;
    end_time: string;
    duration_minutes: number;
    incomplete: boolean;
  } | null;
  spraying_now: boolean;
  ongoing_start: string | null;
  /** Oldest data the log has seen; "no spray since" can only reach back to here. */
  record_since: string | null;
  synced_until: string | null;
  checked_at: string | null;
  watch_above_c: number | null;
  watch_source: "setpoint" | "config" | null;
  hot_days_since: number | null;
  hottest_since: number | null;
  locked_since: string | null;
}
