---
name: verify-dmm-input-freeze
description: Formally verify the GakuAutoToolsDevice input-freeze and session-ownership state machine in src/hiro/devices/gaku_autotools.py using TLA+ / TLC. Use when modifying input freezing, session identity binding, frame invalidation, verify_frozen_outcome, or confirm_manual_recovery.
---

# Verify DMM Input Freeze & Session Ownership

Formally model-checks the Windows DMM `GakuAutoToolsDevice` input-freeze and session-ownership protocol in `src/hiro/devices/gaku_autotools.py` with TLC (`v1.7.4`).

## Coverage record & sync commit

- **Sync commit**: `37d22ec5025075975d0df6250f9b10a279820b91`
- **Covered file & symbols** (`src/hiro/devices/gaku_autotools.py`):
  - `SessionIdentity`, `GakuAutoToolsDevice.session_key`, `frozen_action`, `is_input_frozen`
  - `_verify_and_bind_identity`, `connect`, `close`
  - `_invalidate_cached_frame`, `_grab_raw_bgr`, `_logical_to_verified_client`
  - `_ensure_not_frozen`, `_freeze_session`, `_post_input`
  - `verify_frozen_outcome`, `confirm_manual_recovery`
  - `tap`, `swipe`, `type_text`, `backspace`
- **Check for code drift before trusting results**:
  ```powershell
  git diff 37d22ec5025075975d0df6250f9b10a279820b91..HEAD -- src/hiro/devices/gaku_autotools.py
  ```
  If the diff touches any symbol above, inspect whether `formal/dmm_input_freeze/GakuInputFreeze.tla` still matches the code before moving the sync commit forward.

## Properties & harm

1. **`NoUnverifiedInputAfterUnknown`** — Once an input has an unknown outcome, no further automated input may be sent until fresh-frame verification or manual recovery confirms it.
   - *Harm if broken*: A double tap or duplicate text input fires on an uncertain screen (e.g. confirming a spend or wrong selection).
2. **`VerifyRequiresFreshFrame`** — `verify_frozen_outcome` must only unfreeze the session after observing a frame newer than the game state when the uncertain input was sent.
   - *Harm if broken*: Auto-input resumes while the screen is still showing the pre-action frame, causing blind repeat actions.
3. **`NoTapOnInvalidatedGeometry`** — `tap` and `swipe` must not execute when the cached frame / coordinate mapping has been invalidated.
   - *Harm if broken*: Clicks land on stale coordinates after a window resize, DPI change, or reconnect.
4. **`ReconnectPreservesBoundFreeze`** — Closing and reconnecting a PID-bound frozen session must keep the freeze active.
   - *Harm if broken*: A connection hiccup + reconnect silently wipes out an active input freeze.

## Scope & assumptions

- **Bounded model**: Single `GakuAutoToolsDevice` session lifecycle, bounded two-frame progression (`f1 -> f2`), identity states (`none`, `partial`, `full`), and cached-frame states (`none`, `f1`, `f2`).
- **Pre-send cached-frame staleness boundary (待议)**: `GameAdvancesFrame` in `GakuInputFreeze.tla` is scoped to advance after `sessionUncertain = TRUE`. Under the current HTTP protocol (`/status` does not return a frame number, and only `/frame.raw` returns `X-Unity-Frame`), if the game advances a frame *between* the last `screenshot()` and `POST /input/*` (`GrabFrame(f1) -> GameAdvancesFrame(f2) -> TapUnknown -> VerifyFrozenUnfreeze`), `FrozenAction` still records `f1` and `verify_frozen_outcome()` can observe `f2` and unfreeze on `gameFrame = sentAtFrame`. Addressing this without adding an extra `/frame.raw` fetch per input is left as a protocol-level follow-up.
- **Out of scope**: Multi-process `DmmOperationLease` file locking (`dmm_lifecycle.py`), HTTP byte/JSON framing internals, Win32 window handles, and `GuardedDevice` OCR danger-word checks (`runtime/guard.py`).

## Run the check

```powershell
.venv\Scripts\python.exe tools/formal/run_tlc.py
```

(On Linux/macOS: `.venv/bin/python tools/formal/run_tlc.py`.)

- **First run**: Downloads `tla2tools.jar` `v1.7.4` (pinned SHA256) into `cache/formal/tla2tools-1.7.4.jar` (gitignored).
- **Read every result with `/statechart`**: Invoke the pstack `/statechart` skill on `formal/dmm_input_freeze/GakuInputFreeze.tla` with `--view formal/dmm_input_freeze/GakuInputFreeze.view.mjs` to inspect shortest violation paths or the state graph in plain words.

## Remediation history (synced at `37d22ec5`)

At `6ce3d7ce74246f4ff5025620d0e606001c28a9d8`, TLC found (and real `GakuAutoToolsDevice` execution reproduced) two root-cause bugs plus one derived violation; those bugs, together with monotonic identity refinement migration and cross-instance freeze lookup, are fixed in `37d22ec5025075975d0df6250f9b10a279820b91`:

1. **`NoUnverifiedInputAfterUnknown` & `ReconnectPreservesBoundFreeze`** — Fixed via `SessionIdentity.refines`, `_matching_freeze_keys`, `_clear_matching_freezes`, `_migrate_session_freeze`, and `_parse_session_key_identity`, preserving and matching `_SESSION_FREEZES` entries across monotonic `pid`/`start_time`/`install_dir` refinement and reconnects.
2. **`VerifyRequiresFreshFrame`** — Fixed in `verify_frozen_outcome()` using fail-closed freshness (`has_baseline` check + `is_fresh = False` by default), keeping the session frozen when no pre-action baseline frame exists or when frame advancement cannot be proven.

With the `GameAdvancesFrame` scope note above and all 4 original safety invariants (`NoUnverifiedInputAfterUnknown`, `VerifyRequiresFreshFrame`, `NoTapOnInvalidatedGeometry`, `ReconnectPreservesBoundFreeze`) plus `TypeOK` intact in `GakuInputFreeze.cfg`, TLC passes with zero errors at the synced commit.

## Interpreting failures & updating the model

- **Real bug vs modeling drift**: Replay the reported step sequence directly against `GakuAutoToolsDevice` in Python. If the real code does not exhibit the violation, treat `GakuInputFreeze.tla` as out of sync and fix the model (do not assume the code is buggy without reproducing).
- **Intended code changes**: After verifying that `GakuInputFreeze.tla` and `GakuInputFreeze.view.mjs` accurately reflect the new `src/hiro/devices/gaku_autotools.py` behavior (use `/maintain-formal-verification-skill`), update the **Sync commit** above to the new verified commit hash.
