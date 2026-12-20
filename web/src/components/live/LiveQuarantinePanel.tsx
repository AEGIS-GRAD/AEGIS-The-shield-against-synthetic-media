"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  Lock,
  Radio,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  Unlock,
  WifiOff,
  Zap,
} from "lucide-react";
import { Chip, Panel } from "@/components/aegis/ui";
import { cn } from "@/lib/utils";

export type QuarantineStateValue = "NORMAL" | "QUARANTINED" | "RELEASED";

export type AttackTriggerType =
  | "PRNU_SPLICE"
  | "HASH_CHAIN_BREAK"
  | "REPLAY"
  | "DEEPFAKE_BREACH";

export interface RingBufferStats {
  camera_id?: string;
  capacity_n: number;
  available?: number;
  current_frames?: number;
  empty?: boolean;
  underfilled?: boolean;
  memory_bytes: number;
  max_memory_bytes: number;
  total_admitted?: number;
  total_accepted?: number;
  total_rejected: number;
  total_evicted_capacity?: number;
  total_evicted_memory?: number;
  head_slot_hash?: string | null;
  tail_anchor_hash?: string | null;
  last_accepted_seq?: number | null;
  last_chain_hash?: string | null;
}

export interface StateTransitionRecord {
  from_state: string;
  to_state: string;
  timestamp_utc: string;
  reason: string;
  trigger_type?: string | null;
  actor: string;
  sequence_number?: number | null;
  vault_incident_id?: string | null;
  alert_id?: string | null;
}

export interface CameraQuarantineState {
  camera_id: string;
  soc_only?: boolean;
  state: QuarantineStateValue;
  is_quarantined: boolean;
  trigger_type: AttackTriggerType | string | null;
  trigger_seq: number | null;
  triggered_at_utc: string | null;
  loop_buffer_size: number;
  loop_frame_hashes?: string[];
  ring_buffer_size: number;
  ring_buffer: RingBufferStats;
  latest_real_frame_seq?: number | null;
  latest_real_frame_sha256?: string | null;
  latest_real_frame_is_malicious?: boolean;
  consecutive_clean_frames: number;
  release_clean_frames: number;
  effective_release_clean_frames?: number;
  allow_auto_release: boolean;
  auto_release_locked: boolean;
  flap_count: number;
  suppressed_storm_frames: number;
  vault_incident_ids: string[];
  alert_ids: string[];
  transitions: StateTransitionRecord[];
  total_incidents: number;
  total_alerts: number;
  total_transitions: number;
}

export interface AttackerPlaneFrame {
  camera_id: string;
  display_seq: number;
  display_timestamp_ms: number;
  frame_data?: string;
  frame_data_hex?: string;
  width?: number | null;
  height?: number | null;
}

export interface SocRealFrame {
  camera_id: string;
  soc_only: boolean;
  state: QuarantineStateValue | string;
  is_quarantined: boolean;
  is_malicious: boolean;
  trigger_type: string | null;
  triggered_at_utc: string | null;
  vault_incident_id: string | null;
  sequence_number: number;
  timestamp_ms: number;
  frame_sha256: string;
  frame_data_hex: string;
  width?: number | null;
  height?: number | null;
}

export interface AlertFeedItem {
  id: string;
  camera_id: string;
  timestamp_utc: string;
  status: string;
  trigger_type: string | null;
  detail: string;
  seq?: number | null;
}

export type SseConnectionState = "CONNECTING" | "CONNECTED" | "RECONNECTING" | "STALE";

export const ATTACK_VECTORS: ReadonlyArray<{
  trigger: AttackTriggerType;
  injectKey: string;
  label: string;
  shortDesc: string;
}> = [
  {
    trigger: "PRNU_SPLICE",
    injectKey: "prnu_splice",
    label: "PRNU Splice",
    shortDesc: "Sensor fingerprint mismatch (PCE drop)",
  },
  {
    trigger: "HASH_CHAIN_BREAK",
    injectKey: "hash_chain_break",
    label: "Hash Chain Break",
    shortDesc: "SHA-256 cryptographic chain severed",
  },
  {
    trigger: "REPLAY",
    injectKey: "replay",
    label: "Replay / Drop",
    shortDesc: "Sequence regression or timestamp replay",
  },
  {
    trigger: "DEEPFAKE_BREACH",
    injectKey: "deepfake_breach",
    label: "Deepfake Breach",
    shortDesc: "Live AI synthetic face manipulation",
  },
];

export interface LiveQuarantinePanelProps {
  selectedCameraId?: string;
  streamUrl?: string;
  quarantineApiBase?: string;
  injectApiUrl?: string;
  staleThresholdMs?: number;
  framePollIntervalMs?: number;
  initialCameras?: Record<string, CameraQuarantineState>;
}

function hexToDataUri(hex?: string | null): string | null {
  if (!hex || hex.length < 16) return null;
  const clean = hex.trim().toLowerCase();
  let mime: string | null = null;
  if (clean.startsWith("89504e470d0a1a0a")) {
    mime = "image/png";
  } else if (clean.startsWith("ffd8ff")) {
    mime = "image/jpeg";
  } else if (clean.startsWith("52494646") && clean.slice(16, 24) === "57454250") {
    mime = "image/webp";
  }
  if (!mime) return null;

  try {
    const byteLen = Math.floor(clean.length / 2);
    let binary = "";
    for (let i = 0; i < byteLen; i++) {
      binary += String.fromCharCode(parseInt(clean.slice(i * 2, i * 2 + 2), 16));
    }
    return `data:${mime};base64,${btoa(binary)}`;
  } catch {
    return null;
  }
}

function formatUtc(iso?: string | null): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toISOString().replace("T", " ").replace(/\.\d{3}Z$/, " UTC");
  } catch {
    return iso;
  }
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function stateBadgeTone(state: QuarantineStateValue | string): "good" | "bad" | "warn" | "neutral" {
  if (state === "QUARANTINED") return "bad";
  if (state === "RELEASED") return "warn";
  if (state === "NORMAL") return "good";
  return "neutral";
}

function triggerLabel(trigger?: string | null): string {
  if (!trigger) return "None";
  const match = ATTACK_VECTORS.find((v) => v.trigger === trigger);
  return match ? `${match.label} (${match.trigger})` : trigger;
}

export default function LiveQuarantinePanel({
  selectedCameraId,
  streamUrl = "/api/live/stream",
  quarantineApiBase = "/api/live/quarantine",
  injectApiUrl = "/api/live/inject",
  staleThresholdMs = 20000,
  framePollIntervalMs = 1500,
  initialCameras,
}: LiveQuarantinePanelProps) {
  const [cameras, setCameras] = useState<Record<string, CameraQuarantineState>>(
    () => initialCameras ?? {}
  );
  const [activeCameraId, setActiveCameraId] = useState<string>(() => {
    if (selectedCameraId) return selectedCameraId;
    const keys = initialCameras ? Object.keys(initialCameras) : [];
    return keys[0] ?? "camera-001";
  });
  const [connectionState, setConnectionState] = useState<SseConnectionState>("CONNECTING");
  const [reconnectAttempts, setReconnectAttempts] = useState(0);
  const [lastEventAt, setLastEventAt] = useState<number | null>(null);
  const [staleSeconds, setStaleSeconds] = useState(0);
  const [profile, setProfile] = useState<string>("live");

  const [attackerFrame, setAttackerFrame] = useState<AttackerPlaneFrame | null>(null);
  const [realFrame, setRealFrame] = useState<SocRealFrame | null>(null);
  const [frameFetchedAt, setFrameFetchedAt] = useState<string | null>(null);

  const [liveAlerts, setLiveAlerts] = useState<AlertFeedItem[]>([]);
  const [actionBanner, setActionBanner] = useState<{
    tone: "info" | "ok" | "error";
    text: string;
  } | null>(null);
  const [injectBusy, setInjectBusy] = useState<string | null>(null);

  // Manual release confirmation state
  const [releaseDialogOpen, setReleaseDialogOpen] = useState(false);
  const [operatorId, setOperatorId] = useState("soc-operator");
  const [releaseReason, setReleaseReason] = useState("Physical camera feed integrity re-verified");
  const [releaseBusy, setReleaseBusy] = useState(false);

  const esRef = useRef<EventSource | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectCountRef = useRef(0);
  const lastEventAtRef = useRef<number | null>(null);

  // Keep active camera aligned when parent selects a different camera
  useEffect(() => {
    if (selectedCameraId && cameras[selectedCameraId]) {
      setActiveCameraId(selectedCameraId);
    }
  }, [selectedCameraId, cameras]);

  // Ensure activeCameraId points to an existing camera when camera list updates
  const cameraIds = useMemo(() => Object.keys(cameras).sort(), [cameras]);
  const effectiveCameraId = useMemo(() => {
    if (cameras[activeCameraId]) return activeCameraId;
    if (selectedCameraId && cameras[selectedCameraId]) return selectedCameraId;
    return cameraIds[0] ?? activeCameraId;
  }, [activeCameraId, selectedCameraId, cameras, cameraIds]);

  const currentCamera: CameraQuarantineState | null = cameras[effectiveCameraId] ?? null;

  const markFreshEvent = useCallback(() => {
    const now = Date.now();
    lastEventAtRef.current = now;
    setLastEventAt(now);
    setStaleSeconds(0);
    setConnectionState("CONNECTED");
  }, []);

  const fetchQuarantineSnapshot = useCallback(async () => {
    try {
      const res = await fetch(quarantineApiBase, { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.cameras && typeof data.cameras === "object") {
        const ids = Object.keys(data.cameras);
        if (ids.length > 0) {
          setCameras((prev) => ({ ...prev, ...data.cameras }));
          if (!data.cameras[activeCameraId]) {
            setActiveCameraId((prevId) => (data.cameras[prevId] ? prevId : ids[0]!));
          }
        }
      }
    } catch {
      // Handled gracefully by SSE reconnect/stale indicators
    }
  }, [quarantineApiBase, activeCameraId]);

  const fetchDualPlaneFrames = useCallback(
    async (camId: string) => {
      if (!camId) return;
      try {
        const res = await fetch(
          `${quarantineApiBase}/${encodeURIComponent(camId)}/frames`,
          { cache: "no-store" }
        );
        if (!res.ok) return;
        const data = await res.json();
        setAttackerFrame(data.attacker_frame ?? null);
        setRealFrame(data.real_frame ?? null);
        setFrameFetchedAt(data.fetched_at ?? new Date().toISOString());
      } catch {
        // Keep last rendered frames while offline/reconnecting
      }
    },
    [quarantineApiBase]
  );

  // SSE subscription with exponential-backoff reconnect
  const connectSse = useCallback(() => {
    if (reconnectTimerRef.current) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (esRef.current) {
      esRef.current.close();
      esRef.current = null;
    }

    if (typeof EventSource === "undefined") {
      setConnectionState("RECONNECTING");
      return;
    }

    setConnectionState(reconnectCountRef.current > 0 ? "RECONNECTING" : "CONNECTING");
    const es = new EventSource(streamUrl);
    esRef.current = es;

    es.onopen = () => {
      reconnectCountRef.current = 0;
      setReconnectAttempts(0);
      markFreshEvent();
    };

    es.onmessage = (evt: MessageEvent) => {
      markFreshEvent();
      try {
        const payload = JSON.parse(evt.data);
        if (payload.profile) {
          setProfile(String(payload.profile));
        }

        // Full camera roster hydration (CONNECTED or HEARTBEAT)
        if (payload.quarantine_cameras && typeof payload.quarantine_cameras === "object") {
          setCameras((prev) => ({ ...prev, ...payload.quarantine_cameras }));
        }

        // Single-camera SOC state update embedded in telemetry event
        if (payload.soc_state && payload.soc_state.camera_id) {
          const st: CameraQuarantineState = payload.soc_state;
          setCameras((prev) => ({
            ...prev,
            [st.camera_id]: st,
          }));
        } else if (payload.camera_id && payload.quarantine_state) {
          // Incremental update when server broadcasts compact telemetry event
          const cid = String(payload.camera_id);
          setCameras((prev) => {
            const existing = prev[cid];
            if (!existing) return prev;
            return {
              ...prev,
              [cid]: {
                ...existing,
                state: payload.quarantine_state,
                is_quarantined: payload.quarantine_state === "QUARANTINED",
                trigger_type: payload.trigger_type ?? existing.trigger_type,
                triggered_at_utc: payload.triggered_at_utc ?? existing.triggered_at_utc,
                ring_buffer: payload.ring_buffer ?? existing.ring_buffer,
              },
            };
          });
        }

        // Record alert / state-change event in live history stream
        if (
          payload.event === "QUARANTINE_TRIGGERED" ||
          payload.event === "QUARANTINE_RELEASED" ||
          payload.status === "COMPROMISED" ||
          payload.status === "AUDIT_WARNING" ||
          payload.status === "RELEASED"
        ) {
          const item: AlertFeedItem = {
            id: `${payload.camera_id ?? "cam"}-${payload.seq ?? 0}-${payload.timestamp ?? Date.now()}`,
            camera_id: String(payload.camera_id ?? "camera-001"),
            timestamp_utc:
              payload.triggered_at_utc ||
              (payload.timestamp ? new Date(payload.timestamp * 1000).toISOString() : new Date().toISOString()),
            status: String(payload.quarantine_state || payload.status || payload.event || "EVENT"),
            trigger_type: payload.trigger_type || payload.threat_type || null,
            detail: String(payload.detail || payload.message || "Telemetry state update"),
            seq: typeof payload.seq === "number" ? payload.seq : null,
          };
          setLiveAlerts((prev) => [item, ...prev.filter((a) => a.id !== item.id)].slice(0, 30));
        }
      } catch {
        // Ignore malformed SSE frames
      }
    };

    es.onerror = () => {
      es.close();
      if (esRef.current === es) {
        esRef.current = null;
      }
      reconnectCountRef.current += 1;
      setReconnectAttempts(reconnectCountRef.current);
      setConnectionState("RECONNECTING");

      const delayMs = Math.min(10000, 1500 * Math.pow(2, Math.min(3, reconnectCountRef.current - 1)));
      reconnectTimerRef.current = setTimeout(() => {
        connectSse();
      }, delayMs);
    };
  }, [streamUrl, markFreshEvent]);

  // Initial snapshot + SSE connect
  useEffect(() => {
    fetchQuarantineSnapshot();
    connectSse();
    return () => {
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (esRef.current) esRef.current.close();
    };
  }, [connectSse, fetchQuarantineSnapshot]);

  // Stale-data detector: checks elapsed time since last SSE message/heartbeat
  useEffect(() => {
    const id = setInterval(() => {
      if (connectionState === "RECONNECTING" || connectionState === "CONNECTING") return;
      const last = lastEventAtRef.current;
      if (last === null) return;
      const ageMs = Date.now() - last;
      if (ageMs >= staleThresholdMs) {
        setStaleSeconds(Math.floor(ageMs / 1000));
        setConnectionState("STALE");
      }
    }, 1000);
    return () => clearInterval(id);
  }, [connectionState, staleThresholdMs]);

  // Poll attacker-facing loop frame & SOC sealed real frame side-by-side
  useEffect(() => {
    if (!effectiveCameraId || !cameras[effectiveCameraId]) return;
    fetchDualPlaneFrames(effectiveCameraId);
    const id = setInterval(() => {
      fetchDualPlaneFrames(effectiveCameraId);
    }, framePollIntervalMs);
    return () => clearInterval(id);
  }, [effectiveCameraId, cameras, fetchDualPlaneFrames, framePollIntervalMs]);

  const handleManualReconnect = () => {
    reconnectCountRef.current = 0;
    setReconnectAttempts(0);
    fetchQuarantineSnapshot();
    connectSse();
  };

  const handleInjectVector = async (vector: (typeof ATTACK_VECTORS)[number]) => {
    const targetCam = effectiveCameraId || selectedCameraId || "camera-001";
    setInjectBusy(vector.trigger);
    setActionBanner(null);
    try {
      const res = await fetch(injectApiUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          attack_type: vector.injectKey,
          camera_id: targetCam,
          frames: 30,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionBanner({
          tone: "error",
          text: data.detail || data.error || `Injection rejected (${res.status})`,
        });
      } else {
        if (data.soc_state && data.soc_state.camera_id) {
          setCameras((prev) => ({ ...prev, [data.soc_state.camera_id]: data.soc_state }));
          setActiveCameraId(data.soc_state.camera_id);
        } else {
          await fetchQuarantineSnapshot();
        }
        await fetchDualPlaneFrames(targetCam);
        setActionBanner({
          tone: "ok",
          text: `${vector.label} (${vector.trigger}) triggered on ${targetCam} — N-frame quarantine loop engaged.`,
        });
      }
    } catch (err) {
      setActionBanner({
        tone: "error",
        text: `Failed to reach ingestion gateway: ${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      setInjectBusy(null);
    }
  };

  const handleConfirmRelease = async () => {
    if (!currentCamera) return;
    const trimmedOp = operatorId.trim();
    const trimmedReason = releaseReason.trim();
    if (!trimmedOp || !trimmedReason) return;

    setReleaseBusy(true);
    setActionBanner(null);
    try {
      const res = await fetch(
        `${quarantineApiBase}/${encodeURIComponent(currentCamera.camera_id)}/release`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            operator_id: trimmedOp,
            reason: trimmedReason,
          }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionBanner({
          tone: "error",
          text: data.detail || data.error || `Manual release failed (${res.status})`,
        });
      } else {
        if (data.camera_id) {
          setCameras((prev) => ({ ...prev, [data.camera_id]: data }));
        }
        setReleaseDialogOpen(false);
        setActionBanner({
          tone: "ok",
          text: `Camera ${currentCamera.camera_id} manually released by ${trimmedOp}.`,
        });
        await fetchDualPlaneFrames(currentCamera.camera_id);
      }
    } catch (err) {
      setActionBanner({
        tone: "error",
        text: `Release request failed: ${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      setReleaseBusy(false);
    }
  };

  // Ring-buffer calculations (supports backend `available`/`total_admitted` keys)
  const rb = currentCamera?.ring_buffer;
  const rbCurrent = rb?.available ?? rb?.current_frames ?? currentCamera?.ring_buffer_size ?? 0;
  const rbCapacity = Math.max(1, rb?.capacity_n ?? 30);
  const rbFillPct = Math.min(100, Math.round((rbCurrent / rbCapacity) * 100));
  const rbAdmitted = rb?.total_admitted ?? rb?.total_accepted ?? 0;

  const attackerHex = attackerFrame?.frame_data ?? attackerFrame?.frame_data_hex ?? null;
  const attackerImgUri = useMemo(() => hexToDataUri(attackerHex), [attackerHex]);
  const realImgUri = useMemo(
    () => hexToDataUri(realFrame?.frame_data_hex),
    [realFrame?.frame_data_hex]
  );

  // Merge transitions from current camera + live SSE alerts for history display
  const transitionHistory = currentCamera?.transitions ?? [];

  return (
    <section
      aria-label="Live Quarantine SOC Console"
      data-testid="live-quarantine-soc-panel"
      className="mt-6 space-y-4"
    >
      <Panel
        title={
          <div className="flex flex-wrap items-center gap-2">
            <ShieldAlert className="size-4 text-synthetic" />
            <span>SOC Live Quarantine &amp; N-Frame Loop Console</span>
            <Chip
              tone={
                connectionState === "CONNECTED"
                  ? "good"
                  : connectionState === "STALE"
                  ? "warn"
                  : "bad"
              }
            >
              <span
                data-testid="sse-connection-badge"
                className="inline-flex items-center gap-1.5"
              >
                {connectionState === "CONNECTED" && <Radio className="size-3 animate-pulse" />}
                {connectionState === "RECONNECTING" && <WifiOff className="size-3" />}
                {connectionState === "STALE" && <AlertTriangle className="size-3" />}
                {connectionState === "CONNECTING" && <RefreshCw className="size-3 animate-spin" />}
                {connectionState === "CONNECTED"
                  ? "SSE LIVE"
                  : connectionState === "RECONNECTING"
                  ? `RECONNECTING (#${reconnectAttempts})`
                  : connectionState === "STALE"
                  ? `STALE DATA (${staleSeconds}s)`
                  : "CONNECTING"}
              </span>
            </Chip>
            <Chip tone="neutral">PROFILE: {profile.toUpperCase()}</Chip>
          </div>
        }
        subtitle="Dual-plane isolation: attacker sees continuous N-frame verified loop while SOC inspects sealed real feed & controls manual release"
        action={
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleManualReconnect}
              className="inline-flex items-center gap-1.5 rounded-lg border bg-card px-2.5 py-1.5 text-xs font-semibold text-foreground hover:bg-secondary transition-soft"
            >
              <RefreshCw className="size-3.5" />
              Reconnect SSE
            </button>
          </div>
        }
      >
        {/* Reconnecting banner */}
        {connectionState === "RECONNECTING" && (
          <div
            role="status"
            data-testid="sse-reconnect-banner"
            className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-synthetic/40 bg-synthetic-soft px-3.5 py-2.5 text-xs text-synthetic-ink"
          >
            <div className="flex items-center gap-2">
              <WifiOff className="size-4 shrink-0" />
              <span>
                <b>SSE telemetry disconnected.</b> Attempting automatic reconnect (attempt #{reconnectAttempts}) to ingestion gateway.
              </span>
            </div>
            <button
              type="button"
              onClick={handleManualReconnect}
              className="rounded-md border border-synthetic/40 bg-card px-2.5 py-1 text-xs font-semibold hover:bg-secondary"
            >
              Retry Now
            </button>
          </div>
        )}

        {/* Stale-data banner */}
        {connectionState === "STALE" && (
          <div
            role="alert"
            data-testid="sse-stale-banner"
            className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-inconclusive/50 bg-inconclusive-soft px-3.5 py-2.5 text-xs text-inconclusive-ink"
          >
            <div className="flex items-center gap-2">
              <AlertTriangle className="size-4 shrink-0" />
              <span>
                <b>Stale telemetry data detected.</b> No SSE heartbeat or frame event received for {staleSeconds}s. Displayed states may be outdated.
              </span>
            </div>
            <button
              type="button"
              onClick={() => {
                fetchQuarantineSnapshot();
                if (effectiveCameraId) fetchDualPlaneFrames(effectiveCameraId);
              }}
              className="rounded-md border border-inconclusive/50 bg-card px-2.5 py-1 text-xs font-semibold hover:bg-secondary"
            >
              Refresh Snapshot
            </button>
          </div>
        )}

        {/* Action feedback banner */}
        {actionBanner && (
          <div
            role="status"
            data-testid="soc-action-banner"
            className={cn(
              "mb-4 flex items-center justify-between rounded-lg border px-3.5 py-2 text-xs",
              actionBanner.tone === "error"
                ? "border-synthetic/40 bg-synthetic-soft text-synthetic-ink"
                : actionBanner.tone === "ok"
                ? "border-authentic/40 bg-authentic-soft text-authentic-ink"
                : "border-border bg-secondary text-foreground"
            )}
          >
            <span>{actionBanner.text}</span>
            <button
              type="button"
              onClick={() => setActionBanner(null)}
              className="ml-3 text-[11px] underline opacity-80 hover:opacity-100"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Per-Feed State Roster */}
        <div className="mb-5">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-xs font-bold uppercase tracking-wider text-muted-foreground">
              Monitored Feeds ({cameraIds.length})
            </h3>
            {lastEventAt && (
              <span className="font-mono text-[11px] text-muted-foreground">
                Last SSE update: {new Date(lastEventAt).toLocaleTimeString()}
              </span>
            )}
          </div>

          {cameraIds.length === 0 ? (
            <div
              data-testid="no-feeds-empty"
              className="rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground"
            >
              No active ingestion controllers registered yet. Start the live profile (
              <code className="font-mono">docker compose --profile live up</code>) or trigger an attack vector below to initialize{" "}
              <code className="font-mono">{effectiveCameraId}</code>.
            </div>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              {cameraIds.map((cid) => {
                const cam = cameras[cid]!;
                const selected = cid === effectiveCameraId;
                return (
                  <button
                    key={cid}
                    type="button"
                    data-testid={`feed-card-${cid}`}
                    onClick={() => setActiveCameraId(cid)}
                    className={cn(
                      "rounded-xl border p-3 text-left transition-soft",
                      selected
                        ? "border-primary bg-secondary/60 ring-2 ring-primary/30"
                        : "border-border bg-card hover:bg-secondary/40"
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-bold">{cid}</span>
                      <Chip tone={stateBadgeTone(cam.state)}>
                        <span data-testid={`feed-state-${cid}`}>{cam.state}</span>
                      </Chip>
                    </div>
                    <div className="mt-2 space-y-0.5 text-[11px] text-muted-foreground">
                      <div className="truncate">
                        Trigger:{" "}
                        <span className="font-mono text-foreground">
                          {cam.trigger_type ?? "NONE"}
                        </span>
                      </div>
                      <div className="truncate">
                        Triggered: {formatUtc(cam.triggered_at_utc)}
                      </div>
                      <div className="flex justify-between pt-1 font-mono text-[10px]">
                        <span>
                          Buffer: {cam.ring_buffer?.available ?? cam.ring_buffer?.current_frames ?? cam.ring_buffer_size}/
                          {cam.ring_buffer?.capacity_n ?? 30}
                        </span>
                        <span>Loop: {cam.loop_buffer_size}f</span>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* All-4 Attack Vector Trigger Bar */}
        <div className="mb-5 rounded-xl border bg-secondary/30 p-3.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-bold">
              <Zap className="size-3.5 text-amber-500" />
              <span>Live Attack Verification (All 4 Quarantine Triggers)</span>
            </div>
            <span className="font-mono text-[11px] text-muted-foreground">
              Target feed: {effectiveCameraId}
            </span>
          </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {ATTACK_VECTORS.map((vec) => (
              <button
                key={vec.trigger}
                type="button"
                data-testid={`inject-${vec.trigger}`}
                disabled={injectBusy !== null}
                onClick={() => handleInjectVector(vec)}
                className="flex flex-col items-start rounded-lg border bg-card px-3 py-2 text-left text-xs hover:border-synthetic/50 hover:bg-synthetic-soft/40 disabled:opacity-50 transition-soft"
              >
                <div className="flex w-full items-center justify-between font-semibold">
                  <span>{vec.label}</span>
                  <span className="font-mono text-[10px] text-synthetic">
                    {injectBusy === vec.trigger ? "Sending..." : vec.trigger}
                  </span>
                </div>
                <span className="mt-0.5 text-[11px] text-muted-foreground">{vec.shortDesc}</span>
              </button>
            ))}
          </div>
        </div>

        {/* Selected Camera Detailed SOC View */}
        {currentCamera && (
          <div className="space-y-5">
            {/* Status Summary + Manual Release Bar */}
            <div className="grid gap-4 lg:grid-cols-3">
              {/* Trigger & State Details */}
              <div className="rounded-xl border bg-card p-4">
                <div className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                  Feed State &amp; Trigger
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <Chip tone={stateBadgeTone(currentCamera.state)}>
                    <span data-testid="selected-feed-state" className="font-bold">
                      {currentCamera.state}
                    </span>
                  </Chip>
                  {currentCamera.auto_release_locked && (
                    <Chip tone="bad">AUTO-RELEASE LOCKED (FLAPPING)</Chip>
                  )}
                </div>
                <dl className="mt-3 space-y-1.5 text-xs">
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Attack Type</dt>
                    <dd
                      data-testid="selected-trigger-type"
                      className="font-mono font-semibold text-right"
                    >
                      {triggerLabel(currentCamera.trigger_type)}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Time of Trigger</dt>
                    <dd data-testid="selected-triggered-at" className="font-mono text-right">
                      {formatUtc(currentCamera.triggered_at_utc)}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Trigger Seq #</dt>
                    <dd className="font-mono text-right">
                      {currentCamera.trigger_seq ?? "—"}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Sealed Incidents / Alerts</dt>
                    <dd className="font-mono text-right">
                      {currentCamera.total_incidents} / {currentCamera.total_alerts}
                    </dd>
                  </div>
                </dl>
              </div>

              {/* Verified-Frame Ring-Buffer Fill Level */}
              <div className="rounded-xl border bg-card p-4" data-testid="ring-buffer-panel">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                    Verified-Frame Ring Buffer
                  </span>
                  <span
                    data-testid="ring-buffer-fill-label"
                    className="font-mono text-xs font-bold"
                  >
                    {rbCurrent} / {rbCapacity} ({rbFillPct}%)
                  </span>
                </div>
                <div
                  role="progressbar"
                  aria-label="Verified-frame ring-buffer fill level"
                  aria-valuemin={0}
                  aria-valuemax={rbCapacity}
                  aria-valuenow={rbCurrent}
                  className="mt-2.5 h-3 w-full overflow-hidden rounded-full bg-secondary"
                >
                  <div
                    className={cn(
                      "h-full rounded-full transition-all",
                      rbFillPct >= 75
                        ? "bg-authentic"
                        : rbFillPct >= 25
                        ? "bg-inconclusive"
                        : "bg-synthetic"
                    )}
                    style={{ width: `${rbFillPct}%` }}
                  />
                </div>
                <dl className="mt-3 space-y-1.5 text-xs">
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Frozen Loop Snapshot</dt>
                    <dd className="font-mono">{currentCamera.loop_buffer_size} frames</dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Memory Footprint</dt>
                    <dd className="font-mono">
                      {formatBytes(rb?.memory_bytes ?? 0)} /{" "}
                      {formatBytes(rb?.max_memory_bytes ?? 0)}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-2">
                    <dt className="text-muted-foreground">Admitted / Rejected</dt>
                    <dd className="font-mono">
                      {rbAdmitted} / {rb?.total_rejected ?? 0}
                    </dd>
                  </div>
                </dl>
              </div>

              {/* Manual Release Control */}
              <div className="rounded-xl border bg-card p-4 flex flex-col justify-between">
                <div>
                  <div className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground">
                    Manual SOC Release Control
                  </div>
                  <p className="mt-1.5 text-xs text-muted-foreground">
                    {currentCamera.state === "QUARANTINED"
                      ? "Feed is isolated on the N-frame verified loop. Confirm physical camera integrity before releasing."
                      : currentCamera.state === "RELEASED"
                      ? "Quarantine has been cleared. Monitoring incoming verified frames."
                      : "Feed is operating normally. Manual release is only active during QUARANTINED state."}
                  </p>
                </div>

                <div className="mt-4">
                  <button
                    type="button"
                    data-testid="open-release-dialog-btn"
                    disabled={currentCamera.state !== "QUARANTINED"}
                    onClick={() => setReleaseDialogOpen(true)}
                    className={cn(
                      "inline-flex w-full items-center justify-center gap-2 rounded-lg px-3.5 py-2 text-xs font-bold transition-soft",
                      currentCamera.state === "QUARANTINED"
                        ? "bg-synthetic text-primary-foreground hover:opacity-90 cursor-pointer"
                        : "bg-secondary text-muted-foreground cursor-not-allowed"
                    )}
                  >
                    <Unlock className="size-3.5" />
                    Release Quarantine
                  </button>
                </div>
              </div>
            </div>

            {/* Confirmation Modal / Panel for Manual Release */}
            {releaseDialogOpen && currentCamera.state === "QUARANTINED" && (
              <div
                role="alertdialog"
                aria-modal="true"
                aria-label="Confirm manual quarantine release"
                data-testid="release-confirm-dialog"
                className="rounded-xl border-2 border-synthetic/60 bg-card p-4 shadow-lg"
              >
                <div className="flex items-start gap-3">
                  <ShieldOff className="mt-0.5 size-5 shrink-0 text-synthetic" />
                  <div className="flex-1 space-y-3">
                    <div>
                      <h4 className="text-sm font-bold">
                        Confirm Manual Release for {currentCamera.camera_id}
                      </h4>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        This action transitions{" "}
                        <code className="font-mono">{currentCamera.camera_id}</code> from{" "}
                        <b>QUARANTINED</b> to <b>RELEASED</b> (active trigger:{" "}
                        <code className="font-mono">{currentCamera.trigger_type ?? "UNKNOWN"}</code>
                        ), stops the attacker-facing N-frame loop, and writes an immutable SOC audit entry.
                      </p>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <label className="block text-xs">
                        <span className="font-semibold">SOC Operator ID</span>
                        <input
                          type="text"
                          data-testid="release-operator-input"
                          value={operatorId}
                          onChange={(e) => setOperatorId(e.target.value)}
                          className="mt-1 w-full rounded-md border bg-background px-2.5 py-1.5 font-mono text-xs"
                          placeholder="soc-operator"
                        />
                      </label>
                      <label className="block text-xs">
                        <span className="font-semibold">Clearance Reason</span>
                        <input
                          type="text"
                          data-testid="release-reason-input"
                          value={releaseReason}
                          onChange={(e) => setReleaseReason(e.target.value)}
                          className="mt-1 w-full rounded-md border bg-background px-2.5 py-1.5 text-xs"
                          placeholder="Physical camera feed re-verified"
                        />
                      </label>
                    </div>
                    <div className="flex items-center justify-end gap-2 pt-1">
                      <button
                        type="button"
                        data-testid="cancel-release-btn"
                        disabled={releaseBusy}
                        onClick={() => setReleaseDialogOpen(false)}
                        className="rounded-lg border bg-card px-3 py-1.5 text-xs font-semibold hover:bg-secondary"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        data-testid="confirm-release-btn"
                        disabled={releaseBusy || !operatorId.trim() || !releaseReason.trim()}
                        onClick={handleConfirmRelease}
                        className="rounded-lg bg-synthetic px-3.5 py-1.5 text-xs font-bold text-primary-foreground hover:opacity-90 disabled:opacity-50"
                      >
                        {releaseBusy ? "Releasing..." : "Confirm Manual Release"}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}

            {/* Side-by-Side Dual-Plane Viewer */}
            <div className="grid gap-4 md:grid-cols-2" data-testid="side-by-side-viewer">
              {/* Left: Attacker-Facing Viewer (N-Frame Verified Loop) */}
              <div
                data-testid="attacker-facing-pane"
                className="rounded-xl border border-authentic/40 bg-card overflow-hidden"
              >
                <div className="flex items-center justify-between border-b bg-authentic-soft/40 px-3.5 py-2.5">
                  <div className="flex items-center gap-2 text-xs font-bold">
                    <Eye className="size-3.5 text-authentic" />
                    <span>Attacker-Facing Viewer (N-Frame Verified Loop)</span>
                  </div>
                  <Chip tone="good">
                    {currentCamera.is_quarantined
                      ? `LOOPING ${currentCamera.loop_buffer_size} VERIFIED FRAMES`
                      : "LIVE PASS-THROUGH"}
                  </Chip>
                </div>
                <div className="p-3.5 space-y-2.5">
                  <div className="relative aspect-video w-full overflow-hidden rounded-lg border bg-black flex items-center justify-center">
                    {attackerImgUri ? (
                      <img
                        src={attackerImgUri}
                        alt={`Attacker-facing loop frame for ${currentCamera.camera_id}`}
                        className="h-full w-full object-contain"
                      />
                    ) : (
                      <div className="p-4 text-center text-xs text-muted-foreground">
                        {attackerFrame && attackerHex ? (
                          <>
                            <ShieldCheck className="mx-auto mb-1.5 size-6 text-authentic" />
                            <div className="font-mono text-primary-foreground">
                              Verified Binary Frame · {Math.floor(attackerHex.length / 2)} B
                            </div>
                            <div className="mt-1 font-mono text-[10px] opacity-75">
                              hex: {attackerHex.slice(0, 28)}…
                            </div>
                          </>
                        ) : (
                          <span>Awaiting public /live/frame/{currentCamera.camera_id} frame…</span>
                        )}
                      </div>
                    )}
                    <div className="absolute left-2 top-2 rounded bg-black/75 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                      PUBLIC PLANE · NO QUARANTINE HEADERS
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground font-mono">
                    <span>display_seq: {attackerFrame?.display_seq ?? "—"}</span>
                    <span>
                      ts_ms: {attackerFrame?.display_timestamp_ms ?? "—"}
                    </span>
                    <span className="text-authentic font-semibold">
                      Zero SOC Metadata Leakage
                    </span>
                  </div>
                </div>
              </div>

              {/* Right: SOC Sealed Real Feed */}
              <div
                data-testid="sealed-real-pane"
                className={cn(
                  "rounded-xl border bg-card overflow-hidden",
                  realFrame?.is_malicious || currentCamera.is_quarantined
                    ? "border-synthetic/50"
                    : "border-border"
                )}
              >
                <div
                  className={cn(
                    "flex items-center justify-between border-b px-3.5 py-2.5",
                    realFrame?.is_malicious || currentCamera.is_quarantined
                      ? "bg-synthetic-soft/50"
                      : "bg-secondary/40"
                  )}
                >
                  <div className="flex items-center gap-2 text-xs font-bold">
                    <Lock className="size-3.5 text-synthetic" />
                    <span>SOC Sealed Real Feed (Evidence Plane)</span>
                  </div>
                  <Chip tone={realFrame?.is_malicious ? "bad" : "good"}>
                    {realFrame?.is_malicious ? "TAMPERED / SEALED" : "AUTHENTIC REAL"}
                  </Chip>
                </div>
                <div className="p-3.5 space-y-2.5">
                  <div className="relative aspect-video w-full overflow-hidden rounded-lg border bg-black flex items-center justify-center">
                    {realImgUri ? (
                      <img
                        src={realImgUri}
                        alt={`Sealed real camera frame for ${currentCamera.camera_id}`}
                        className="h-full w-full object-contain"
                      />
                    ) : (
                      <div className="p-4 text-center text-xs text-muted-foreground">
                        {realFrame ? (
                          <>
                            <Lock className="mx-auto mb-1.5 size-6 text-synthetic" />
                            <div className="font-mono text-primary-foreground">
                              Sealed Real Frame · seq #{realFrame.sequence_number}
                            </div>
                            <div className="mt-1 font-mono text-[10px] opacity-75">
                              sha256: {realFrame.frame_sha256.slice(0, 24)}…
                            </div>
                          </>
                        ) : (
                          <span>Awaiting SOC sealed frame snapshot…</span>
                        )}
                      </div>
                    )}
                    <div className="absolute left-2 top-2 rounded bg-black/75 px-2 py-0.5 font-mono text-[10px] text-rose-300">
                      SOC-ONLY · VAULT SEALED
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground font-mono">
                    <span>real_seq: {realFrame?.sequence_number ?? "—"}</span>
                    <span>
                      sha256: {realFrame?.frame_sha256 ? `${realFrame.frame_sha256.slice(0, 12)}…` : "—"}
                    </span>
                    <span>
                      vault: {realFrame?.vault_incident_id ?? "—"}
                    </span>
                  </div>
                  {frameFetchedAt && (
                    <div className="text-[10px] font-mono text-muted-foreground text-right">
                      Dual-plane synced: {formatUtc(frameFetchedAt)}
                    </div>
                  )}
                </div>
              </div>
            </div>

            {/* Alert & Transition History */}
            <div className="rounded-xl border bg-card p-4" data-testid="alert-history-panel">
              <div className="mb-3 flex items-center justify-between">
                <h3 className="text-xs font-bold uppercase tracking-wider text-muted-foreground">
                  Alert &amp; State Transition History ({transitionHistory.length} transitions ·{" "}
                  {liveAlerts.length} live events)
                </h3>
                <span className="font-mono text-[11px] text-muted-foreground">
                  Camera: {currentCamera.camera_id}
                </span>
              </div>

              {transitionHistory.length === 0 && liveAlerts.length === 0 ? (
                <div className="flex items-center gap-2 rounded-lg bg-secondary/40 p-3 text-xs text-muted-foreground">
                  <CheckCircle2 className="size-4 text-authentic" />
                  <span>No quarantine transitions or tampering alerts recorded for this feed.</span>
                </div>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                  {transitionHistory
                    .slice()
                    .reverse()
                    .map((tr, i) => (
                      <div
                        key={`tr-${tr.timestamp_utc}-${i}`}
                        data-testid="transition-history-item"
                        className="flex flex-wrap items-start justify-between gap-2 rounded-lg border bg-secondary/20 px-3 py-2 text-xs"
                      >
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                            <Chip tone={stateBadgeTone(tr.to_state)}>
                              {tr.from_state} → {tr.to_state}
                            </Chip>
                            {tr.trigger_type && (
                              <span className="font-mono text-[11px] text-synthetic">
                                {tr.trigger_type}
                              </span>
                            )}
                            <span className="font-mono text-[11px] text-muted-foreground">
                              by {tr.actor}
                            </span>
                          </div>
                          <p className="text-muted-foreground">{tr.reason}</p>
                        </div>
                        <div className="text-right font-mono text-[10px] text-muted-foreground space-y-0.5">
                          <div>{formatUtc(tr.timestamp_utc)}</div>
                          {tr.sequence_number != null && <div>seq #{tr.sequence_number}</div>}
                          {tr.vault_incident_id && <div>vault: {tr.vault_incident_id}</div>}
                          {tr.alert_id && <div>alert: {tr.alert_id}</div>}
                        </div>
                      </div>
                    ))}

                  {liveAlerts.map((al) => (
                    <div
                      key={al.id}
                      data-testid="live-alert-item"
                      className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-dashed px-3 py-2 text-xs"
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-1.5">
                          <Chip tone={al.status === "RELEASED" ? "warn" : "bad"}>
                            {al.status}
                          </Chip>
                          <span className="font-mono text-[11px] font-semibold">
                            {al.camera_id}
                          </span>
                          {al.trigger_type && (
                            <span className="font-mono text-[11px] text-synthetic">
                              {al.trigger_type}
                            </span>
                          )}
                        </div>
                        <p className="text-muted-foreground">{al.detail}</p>
                      </div>
                      <span className="font-mono text-[10px] text-muted-foreground">
                        {formatUtc(al.timestamp_utc)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </Panel>
    </section>
  );
}
