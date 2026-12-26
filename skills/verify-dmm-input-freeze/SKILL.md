---
name: verify-dmm-input-freeze
description: Formally verify the hiro_local_core.input_safety and GakuAutoToolsDevice input-freeze, persistence, and session-ownership state machine using TLA+ / TLC. Use when modifying input freezing, write-ahead pending persistence, session identity binding, verify_frozen_outcome, or confirm_manual_recovery.
---

# Verify DMM Input Freeze & Session Ownership

Formally model-checks the Windows DMM `hiro_local_core.input_safety` & `GakuAutoToolsDevice` input-freeze, write-ahead persistence, and session-ownership protocol with TLC (`v1.7.4`).

## Coverage record

- **Covered modules & symbols**:
  - `packages/hiro_local_core/src/hiro_local_core/input_safety.py`: `InputSafetyController`
  - `packages/hiro_local_core/src/hiro_local_core/session.py`: `SessionIdentity`, `SessionBinder`
  - `src/hiro_local/store/pending_store.py`: `FilePendingRecordStore`, `InMemoryPendingRecordStore`
  - `src/hiro/devices/gaku_autotools.py`: `GakuAutoToolsDevice`, `_verify_and_bind_identity`, `_post_input`, `verify_frozen_outcome`, `confirm_manual_recovery`

- **Coverage manifest**: `formal/coverage.json` (model `dmm_input_freeze`, pins `source_commit` + watched file SHA-256 digests, model actions, positive/negative configs, and implementation tests).
- **Drift check (R4-D)**: RC1 checks all 11 invariants map to production guards in `InputSafetyController`, `SessionBinder`, `FilePendingRecordStore`, and `GakuAutoToolsDevice`. Note: model uses abstract `FrameIds` (`f1`/`f2`, `seq` 1..2) while production checks monotonic frame IDs, hashes, and `geometry_epoch`.

## Properties & harm

1. **`NoUnverifiedInputAfterUnknown`** — Once an input has an unknown outcome or write-ahead crash, no further automated input may be sent until the player confirms recovery.
2. **`VerifyRequiresFreshFrame`** — `verify_frozen_outcome` must never clear a freeze on the same game state as the send.
3. **`NoTapOnInvalidatedGeometry`** — `tap` and `swipe` must not execute when the cached frame / coordinate mapping has been invalidated.
4. **`ReconnectPreservesBoundFreeze`** — Closing and reconnecting a PID-bound frozen session must keep the freeze active.
5. **`UnknownRemainsFrozen`** — An uncertain session must retain its freeze even if the game advances or crashes. Only `confirm_manual_recovery()` clears uncertainty and invalidates coordinates.
6. **`NoSendAfterCrashWithPending`** — A process crash after persisting a write-ahead pending record must never allow subsequent sends until manual recovery.
7. **`NoAutoUnfreezeAcrossRestart`** — Restarting after a crash must not silently drop uncertainty.
8. **`RequirePostAcceptObserve`** — Every `accepted` input must consume the cached frame and require a fresh observation (`GrabFrame`) before the next automated input.
9. **`ZeroPostWhileFrozen`** — While frozen, zero POST requests are allowed (including auxiliary `/window/guard`, `/input/guard`, `/window/fit` calls).
10. **`StrictManualRecovery`** — Manual recovery must match both the active `action_id` and the current session identity; blind unfreezing is forbidden.

11. **ConnectedRequiresFullIdentity** requires the production factory to resolve PID, process start and matching directory before connection. The model abstracts directory mismatch as partial identity. Check the HTTP regression for the concrete mapping. LegacyPartial.cfg must violate this invariant.

## Run from the repository root

```powershell
$env:TLA2TOOLS = "D:\code\hiro-gakumas-hero\cache\formal\tla2tools-1.7.4.jar"
.venv\Scripts\python.exe tools\formal\run_tlc.py --check-freshness
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\GakuInputFreeze.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyProvider.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyPresent.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyMemoryOnly.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyNoPostAcceptObserve.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyFrozenPostBypass.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_input_freeze\GakuInputFreeze.tla --config formal\dmm_input_freeze\LegacyBlindUnfreeze.cfg
```
