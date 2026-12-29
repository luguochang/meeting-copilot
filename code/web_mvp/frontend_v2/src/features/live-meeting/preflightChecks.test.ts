import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readPreflight } from "./preflightChecks";

vi.mock("../../api/client", () => ({
  fetchAsrRuntimeStatus: async () => ({ state: "idle_unloaded" }),
  fetchProviderStatus: async () => null,
}));

describe("browser preflight device discovery", () => {
  const enumerateDevices = vi.fn();
  const getUserMedia = vi.fn();
  beforeEach(() => {
    vi.stubGlobal("navigator", { mediaDevices: { enumerateDevices, getUserMedia } });
    vi.stubGlobal("fetch", async (url: string) => Response.json(
      url === "/v2/storage/preflight" ? { allowed: true } : { asr: { realtime_asr_available: true } },
    ));
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  const withoutDevices = {
    deviceResult: { microphones: [], systemAudio: [] },
    storageResult: { allowed: true },
    asrResult: { state: "idle_unloaded" },
    providerResult: { asr: { realtime_asr_available: true } },
  };

  it("keeps storage and ASR results if microphone enumeration is denied", async () => {
    enumerateDevices.mockRejectedValueOnce(new DOMException("Denied", "NotAllowedError"));
    await expect(readPreflight()).resolves.toMatchObject(withoutDevices);
    expect(getUserMedia).not.toHaveBeenCalled();
  });

  it("bounds a stalled browser device list independently of slow service checks", async () => {
    vi.useFakeTimers();
    enumerateDevices.mockReturnValueOnce(new Promise(() => {}));
    const pending = readPreflight();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(vi.getTimerCount()).toBe(0);
    await expect(pending).resolves.toMatchObject(withoutDevices);
    expect(getUserMedia).not.toHaveBeenCalled();
  });

  it("keeps selectable microphone names and filters non-input devices", async () => {
    enumerateDevices.mockResolvedValueOnce([
      { kind: "audioinput", deviceId: "default", label: "USB Mic" },
      { kind: "audiooutput", deviceId: "speaker", label: "Speaker" },
    ]);
    expect((await readPreflight()).deviceResult.microphones).toEqual([
      { deviceId: "default", label: "USB Mic", isDefault: true },
    ]);
  });

  it("still blocks unavailable storage when there is no microphone", async () => {
    enumerateDevices.mockResolvedValueOnce([]);
    vi.stubGlobal("fetch", async () => Response.json({}, { status: 503 }));
    await expect(readPreflight()).rejects.toThrow("会议服务暂时不可用（503）");
  });
});
