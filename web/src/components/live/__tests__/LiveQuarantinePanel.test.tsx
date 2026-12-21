import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import LiveQuarantinePanel, {
  type CameraQuarantineState,
  type AttackTriggerType,
} from "../LiveQuarantinePanel";

// Minimal deterministic MockEventSource for SSE testing (CONNECTED, RECONNECTING, STALE)
class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  emitOpen() {
    if (!this.closed && this.onopen) {
      this.onopen(new Event("open"));
    }
  }

  emitMessage(data: unknown) {
    if (!this.closed && this.onmessage) {
      this.onmessage(
        new MessageEvent("message", {
          data: typeof data === "string" ? data : JSON.stringify(data),
        })
      );
    }
  }

  emitError() {
    if (!this.closed && this.onerror) {
      this.onerror(new Event("error"));
    }
  }

  close() {
    this.closed = true;
  }
}

function makeCameraState(
  overrides: Partial<CameraQuarantineState> = {}
): CameraQuarantineState {
  return {
    camera_id: "camera-001",
    soc_only: true,
    state: "NORMAL",
    is_quarantined: false,
    trigger_type: null,
    trigger_seq: null,
    triggered_at_utc: null,
    loop_buffer_size: 0,
    ring_buffer_size: 42,
    ring_buffer: {
      camera_id: "camera-001",
      capacity_n: 60,
      available: 42,
      memory_bytes: 512 * 1024,
      max_memory_bytes: 64 * 1024 * 1024,
      total_admitted: 120,
      total_rejected: 2,
      last_accepted_seq: 120,
      last_chain_hash: "a".repeat(64),
    },
    consecutive_clean_frames: 0,
    release_clean_frames: 30,
    allow_auto_release: false,
    auto_release_locked: false,
    flap_count: 0,
    suppressed_storm_frames: 0,
    vault_incident_ids: [],
    alert_ids: [],
    transitions: [],
    total_incidents: 0,
    total_alerts: 0,
    total_transitions: 0,
    ...overrides,
  };
}

describe("LiveQuarantinePanel", () => {
  const originalEventSource = globalThis.EventSource;
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    MockEventSource.instances = [];
    // @ts-expect-error test mock
    globalThis.EventSource = MockEventSource;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/frames")) {
        return new Response(
          JSON.stringify({
            camera_id: "camera-001",
            attacker_frame: {
              camera_id: "camera-001",
              display_seq: 88,
              display_timestamp_ms: 1735000001000,
              frame_data: "89504e470d0a1a0a0000000d49484452",
              width: 160,
              height: 90,
            },
            real_frame: {
              camera_id: "camera-001",
              soc_only: true,
              state: "QUARANTINED",
              is_quarantined: true,
              is_malicious: true,
              trigger_type: "PRNU_SPLICE",
              triggered_at_utc: "2026-04-20T12:00:00Z",
              vault_incident_id: "INC-VAULT-9901",
              sequence_number: 501,
              timestamp_ms: 1735000001050,
              frame_sha256: "deadbeef1234567890abcdef",
              frame_data_hex: "89504e470d0a1a0a0000000d49484452",
              width: 160,
              height: 90,
            },
            fetched_at: "2026-04-20T12:00:02Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify({ cameras: {} }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.EventSource = originalEventSource;
    globalThis.fetch = originalFetch;
  });

  it("renders per-feed states (NORMAL, QUARANTINED, RELEASED), ring-buffer fill, and alert history", async () => {
    const initial = {
      "cam-normal": makeCameraState({
        camera_id: "cam-normal",
        state: "NORMAL",
        is_quarantined: false,
      }),
      "cam-quar": makeCameraState({
        camera_id: "cam-quar",
        state: "QUARANTINED",
        is_quarantined: true,
        trigger_type: "PRNU_SPLICE",
        trigger_seq: 501,
        triggered_at_utc: "2026-04-20T12:00:00Z",
        loop_buffer_size: 12,
        ring_buffer_size: 45,
        ring_buffer: {
          capacity_n: 60,
          available: 45,
          memory_bytes: 1024 * 1024,
          max_memory_bytes: 64 * 1024 * 1024,
          total_admitted: 90,
          total_rejected: 1,
        },
        transitions: [
          {
            from_state: "NORMAL",
            to_state: "QUARANTINED",
            timestamp_utc: "2026-04-20T12:00:00Z",
            reason: "PRNU PCE dropped to 14.2 (< 50.0)",
            trigger_type: "PRNU_SPLICE",
            actor: "quarantine_trigger",
            sequence_number: 501,
            vault_incident_id: "INC-VAULT-9901",
            alert_id: "ALT-001",
          },
        ],
        total_incidents: 1,
        total_alerts: 1,
        total_transitions: 1,
      }),
      "cam-rel": makeCameraState({
        camera_id: "cam-rel",
        state: "RELEASED",
        is_quarantined: false,
        trigger_type: "REPLAY",
        triggered_at_utc: "2026-04-20T11:30:00Z",
      }),
    };

    render(<LiveQuarantinePanel initialCameras={initial} selectedCameraId="cam-quar" />);

    expect(screen.getByTestId("feed-state-cam-normal")).toHaveTextContent("NORMAL");
    expect(screen.getByTestId("feed-state-cam-quar")).toHaveTextContent("QUARANTINED");
    expect(screen.getByTestId("feed-state-cam-rel")).toHaveTextContent("RELEASED");

    // Attack type & trigger timestamp
    expect(screen.getByTestId("selected-trigger-type")).toHaveTextContent("PRNU_SPLICE");
    expect(screen.getByTestId("selected-triggered-at")).toHaveTextContent("2026-04-20 12:00:00 UTC");

    // Ring-buffer progress bar (45 / 60 = 75%)
    expect(screen.getByTestId("ring-buffer-fill-label")).toHaveTextContent("45 / 60 (75%)");
    const bar = screen.getByRole("progressbar", { name: /ring-buffer fill level/i });
    expect(bar).toHaveAttribute("aria-valuenow", "45");
    expect(bar).toHaveAttribute("aria-valuemax", "60");

    // Side-by-side dual-plane viewer (attacker loop vs sealed real feed)
    await waitFor(() => {
      expect(screen.getByTestId("attacker-facing-pane")).toHaveTextContent("display_seq: 88");
      expect(screen.getByTestId("attacker-facing-pane")).toHaveTextContent("Zero SOC Metadata Leakage");
      expect(screen.getByTestId("sealed-real-pane")).toHaveTextContent("real_seq: 501");
      expect(screen.getByTestId("sealed-real-pane")).toHaveTextContent("INC-VAULT-9901");
      expect(screen.getByTestId("sealed-real-pane")).toHaveTextContent("TAMPERED / SEALED");
    });

    // Alert & transition history
    const historyItems = screen.getAllByTestId("transition-history-item");
    expect(historyItems).toHaveLength(1);
    expect(historyItems[0]).toHaveTextContent("NORMAL → QUARANTINED");
    expect(historyItems[0]).toHaveTextContent("PRNU PCE dropped to 14.2");
  });

  it("supports injecting and displaying all four attack types", async () => {
    const vectors: Array<{ trigger: AttackTriggerType; injectKey: string }> = [
      { trigger: "PRNU_SPLICE", injectKey: "prnu_splice" },
      { trigger: "HASH_CHAIN_BREAK", injectKey: "hash_chain_break" },
      { trigger: "REPLAY", injectKey: "replay" },
      { trigger: "DEEPFAKE_BREACH", injectKey: "deepfake_breach" },
    ];

    const injectCalls: Array<{ attack_type: string; camera_id: string }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/live/inject" && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        injectCalls.push({ attack_type: body.attack_type, camera_id: body.camera_id });
        const matched = vectors.find((v) => v.injectKey === body.attack_type)!;
        const nextState = makeCameraState({
          camera_id: body.camera_id,
          state: "QUARANTINED",
          is_quarantined: true,
          trigger_type: matched.trigger,
          trigger_seq: 700 + injectCalls.length,
          triggered_at_utc: "2026-04-20T12:15:00Z",
          loop_buffer_size: 8,
        });
        return new Response(JSON.stringify({ status: "attack_dispatched", soc_state: nextState }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ cameras: {} }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    render(
      <LiveQuarantinePanel
        initialCameras={{ "camera-001": makeCameraState({ camera_id: "camera-001" }) }}
        selectedCameraId="camera-001"
      />
    );

    for (const vec of vectors) {
      fireEvent.click(screen.getByTestId(`inject-${vec.trigger}`));
      await waitFor(() => {
        expect(screen.getByTestId("selected-trigger-type")).toHaveTextContent(vec.trigger);
      });
    }

    expect(injectCalls.map((c) => c.attack_type)).toEqual([
      "prnu_splice",
      "hash_chain_break",
      "replay",
      "deepfake_breach",
    ]);
  });

  it("requires explicit confirmation before manually releasing a quarantined feed", async () => {
    const releasePosts: Array<{ url: string; body: Record<string, string> }> = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/release") && init?.method === "POST") {
        const parsed = JSON.parse(String(init.body));
        releasePosts.push({ url, body: parsed });
        const released = makeCameraState({
          camera_id: "camera-001",
          state: "RELEASED",
          is_quarantined: false,
          trigger_type: "HASH_CHAIN_BREAK",
          triggered_at_utc: "2026-04-20T12:00:00Z",
          transitions: [
            {
              from_state: "QUARANTINED",
              to_state: "RELEASED",
              timestamp_utc: "2026-04-20T12:05:00Z",
              reason: parsed.reason,
              trigger_type: "HASH_CHAIN_BREAK",
              actor: parsed.operator_id,
            },
          ],
        });
        return new Response(JSON.stringify(released), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ cameras: {} }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    render(
      <LiveQuarantinePanel
        initialCameras={{
          "camera-001": makeCameraState({
            camera_id: "camera-001",
            state: "QUARANTINED",
            is_quarantined: true,
            trigger_type: "HASH_CHAIN_BREAK",
            triggered_at_utc: "2026-04-20T12:00:00Z",
          }),
        }}
        selectedCameraId="camera-001"
      />
    );

    // Open confirmation dialog then cancel -> no POST sent
    fireEvent.click(screen.getByTestId("open-release-dialog-btn"));
    expect(screen.getByTestId("release-confirm-dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("cancel-release-btn"));
    expect(screen.queryByTestId("release-confirm-dialog")).not.toBeInTheDocument();
    expect(releasePosts).toHaveLength(0);

    // Re-open, customize operator & reason, confirm -> POST sent and state becomes RELEASED
    fireEvent.click(screen.getByTestId("open-release-dialog-btn"));
    fireEvent.change(screen.getByTestId("release-operator-input"), {
      target: { value: "analyst-ahmed" },
    });
    fireEvent.change(screen.getByTestId("release-reason-input"), {
      target: { value: "Camera cable reseated and verified" },
    });
    fireEvent.click(screen.getByTestId("confirm-release-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("selected-feed-state")).toHaveTextContent("RELEASED");
    });

    expect(releasePosts).toHaveLength(1);
    expect(releasePosts[0]!.url).toBe("/api/live/quarantine/camera-001/release");
    expect(releasePosts[0]!.body).toEqual({
      operator_id: "analyst-ahmed",
      reason: "Camera cable reseated and verified",
    });
  });

  it("displays explicit SSE reconnect state on disconnect and recovers on reconnect", async () => {
    vi.useFakeTimers();

    render(
      <LiveQuarantinePanel
        initialCameras={{ "camera-001": makeCameraState() }}
        selectedCameraId="camera-001"
      />
    );

    expect(MockEventSource.instances.length).toBe(1);
    const firstEs = MockEventSource.instances[0]!;

    act(() => {
      firstEs.emitOpen();
      firstEs.emitMessage({ event: "CONNECTED", profile: "prod" });
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("SSE LIVE");

    // Simulate network drop -> RECONNECTING banner visible
    act(() => {
      firstEs.emitError();
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("RECONNECTING (#1)");
    expect(screen.getByTestId("sse-reconnect-banner")).toBeInTheDocument();

    // Advance backoff timer -> new EventSource opened and recovers to SSE LIVE
    act(() => {
      vi.advanceTimersByTime(1600);
    });
    expect(MockEventSource.instances.length).toBe(2);
    const secondEs = MockEventSource.instances[1]!;
    act(() => {
      secondEs.emitOpen();
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("SSE LIVE");
    expect(screen.queryByTestId("sse-reconnect-banner")).not.toBeInTheDocument();
  });

  it("flags stale telemetry data when no SSE heartbeat arrives within staleThresholdMs", async () => {
    vi.useFakeTimers();

    render(
      <LiveQuarantinePanel
        initialCameras={{ "camera-001": makeCameraState() }}
        selectedCameraId="camera-001"
        staleThresholdMs={5000}
      />
    );

    const es = MockEventSource.instances[0]!;
    act(() => {
      es.emitOpen();
      es.emitMessage({ event: "CONNECTED", profile: "prod" });
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("SSE LIVE");

    // Advance past staleThresholdMs without any heartbeat
    act(() => {
      vi.advanceTimersByTime(6500);
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("STALE DATA");
    expect(screen.getByTestId("sse-stale-banner")).toBeInTheDocument();

    // New heartbeat arrives -> clears stale banner back to SSE LIVE
    act(() => {
      es.emitMessage({ event: "HEARTBEAT", timestamp: Date.now() / 1000 });
    });
    expect(screen.getByTestId("sse-connection-badge")).toHaveTextContent("SSE LIVE");
    expect(screen.queryByTestId("sse-stale-banner")).not.toBeInTheDocument();
  });
});
