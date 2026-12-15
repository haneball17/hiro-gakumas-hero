export const title = "DMM Component Transaction & Rollback";

export const state = (v) => ({
  Ledger: v.ledgerStatus,
  Backup: v.backupState,
  Disk: v.diskState,
  PendingInput: v.pendingInputActive ? "Active" : "Clear",
});

export const group = (v) => {
  if (
    v.normalTaskRanWhilePending ||
    v.overwroteUnfinishedBackup ||
    v.partialRollbackCorruption ||
    v.doubleRollbackRan ||
    v.mutatedWhilePendingInput
  ) {
    return "violation";
  }
  if (v.ledgerStatus === "committed") return "committed";
  if (
    v.ledgerStatus === "staged" ||
    v.ledgerStatus === "backed_up" ||
    v.ledgerStatus === "applying" ||
    v.ledgerStatus === "pending_verify" ||
    v.ledgerStatus === "rolling_back" ||
    v.ledgerStatus === "blocked_recovery"
  ) {
    return "pending";
  }
  return "idle";
};

export const colors = {
  idle: "tan",
  pending: "orange",
  committed: "green",
  violation: "pink",
};
