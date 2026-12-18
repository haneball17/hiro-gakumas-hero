export const title = "GakuAutoTools Input Freeze & Session Ownership";

export const state = (v) => {
  const frozen =
    v.persistedPending !== "none" ||
    (v.boundState === "full" && v.freezes.includes("full")) ||
    (v.boundState === "partial" && v.freezes.includes("partial")) ||
    (v.boundState === "none" && v.freezes.includes("host"));

  return {
    Connection: v.connected ? "Connected" : "Disconnected",
    Identity:
      v.boundState === "none"
        ? "Unbound"
        : v.boundState === "partial"
          ? "Partial (No PID)"
          : "Bound (PID)",
    Persisted: v.persistedPending,
    InputGuard: frozen
      ? "Frozen"
      : v.sessionUncertain
        ? "Unfrozen While Uncertain"
        : "Ready",
  };
};

export const group = (v) => {
  if (
    v.unverifiedSend ||
    v.staleUnfreeze ||
    v.tapWithoutFrame ||
    v.reconnectDroppedBoundFreeze ||
    v.sendAfterCrashWithPending ||
    v.autoUnfrozeAcrossRestart ||
    v.reusedFrameSend ||
    v.frozenAuxPost ||
    v.blindUnfreeze
  ) {
    return "violation";
  }
  const frozen =
    v.persistedPending !== "none" ||
    (v.boundState === "full" && v.freezes.includes("full")) ||
    (v.boundState === "partial" && v.freezes.includes("partial")) ||
    (v.boundState === "none" && v.freezes.includes("host"));
  if (frozen) return "frozen";
  if (v.connected) return "active";
  return "idle";
};

export const colors = {
  idle: "tan",
  active: "blue",
  frozen: "orange",
  violation: "pink",
};
