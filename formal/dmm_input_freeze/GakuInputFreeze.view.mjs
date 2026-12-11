export const title = "GakuAutoTools Input Freeze & Session Ownership";

export const state = (v) => {
  const frozen =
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
    InputGuard: frozen
      ? "Frozen"
      : v.sessionUncertain
        ? "Unfrozen While Uncertain"
        : "Ready",
  };
};

export const group = (v) => {
  if (v.unverifiedSend || v.staleUnfreeze || v.tapWithoutFrame || v.reconnectDroppedBoundFreeze) {
    return "violation";
  }
  const frozen =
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

export const step = (action, from, to) => {
  switch (action) {
    case "ConnectPartial":
      return "connect without PID";
    case "ConnectFull":
      return "connect with PID";
    case "ReconnectSame":
      return "reconnect bound session";
    case "ReconnectUpgradeFull":
      return "reconnect with PID (migrates freeze)";
    case "CloseConn":
      return "close connection";
    case "StatusUpgradeIdentity":
      return "status returns PID (upgrades identity)";
    case "GrabFrame":
      return to.cachedFrame === "f1" ? "grab frame f1" : "grab frame f2";
    case "GeometryInvalidated":
      return "geometry changes (invalidate frame)";
    case "GameAdvancesFrame":
      return "game advances to frame f2";
    case "TapSubmit":
      return "tap succeeds";
    case "TapUnknown":
      return "tap outcome unknown (freeze)";
    case "TypeTextSubmit":
      return "type_text succeeds";
    case "TypeTextUnknown":
      return "type_text outcome unknown (freeze)";
    case "VerifyFrozenUnfreeze":
      return "verify_frozen_outcome unfreezes";
    case "ConfirmManualRecovery":
      return "manual recovery clears freeze";
    default:
      return action;
  }
};
