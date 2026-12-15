export const title = "DMM Operation Lease & Graceful Exit";

export const state = (v) => ({
  Owner: v.activeOwner === "none" ? "Free" : v.activeOwner,
  Depth: String(v.activeDepth),
  FileLock: v.fileLockHeld ? "Held" : "Released",
  Exit: !v.pidAlive ? "Exited" : v.closeSent ? "Closing" : "Running",
});

export const group = (v) => {
  if (v.closeSentUnverified || v.exitReturnedWhileAlive) return "violation";
  if (v.activeOwner !== "none") return "active";
  return "idle";
};

export const colors = {
  idle: "tan",
  active: "blue",
  violation: "pink",
};
