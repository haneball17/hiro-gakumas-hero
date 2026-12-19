---
name: verify-dmm-lifecycle
description: Formally verify LeaseRegistry / DmmOperationLease mutual exclusion/reentrancy and DmmLifecycleManager.graceful_exit using TLA+ / TLC. Use when modifying LeaseRegistry, FileOperationLease, DmmOperationLease, acquire, release, or graceful_exit.
---

# Verify DMM Operation Lease & Lifecycle

Formally model-checks the Windows DMM `LeaseRegistry`, `FileOperationLease`, `DmmOperationLease` reentrancy/locking protocol and `DmmLifecycleManager.graceful_exit` with TLC (`v1.7.4`).

## Covered modules & symbols

- `packages/hiro_local_core/src/hiro_local_core/lease.py`: `LeaseRegistry`
- `src/hiro_local/store/file_lease.py`: `FileOperationLease`, `OsFileLock`
- `src/hiro/devices/dmm_lifecycle.py`: `DmmOperationLease`, `DmmLifecycleManager.graceful_exit`
- **Coverage manifest**: `formal/coverage.json` (model `dmm_lifecycle`, pins `source_commit` + watched file SHA-256 digests, model actions, positive/negative configs, and implementation tests).
- **Drift check (R4-D)**: Verified at `bd94080a` — all 4 invariants map directly to `LeaseRegistry`, `FileOperationLease`, `DmmOperationLease`, and `DmmLifecycleManager.graceful_exit`. Both task leases and component manager share `HIRO_HOME/locks` via `lease_lock_path`.

## Properties & harm

1. **`MutualExclusionAcrossOwners`** — At most one `owner_token` holds the operation lease for a normalized game directory at any moment.
2. **`NoFileLockLeakWhenAllReleased`** — Once every acquired handle for the active owner has released, the underlying OS `FileLock` must be released regardless of release order.
3. **`GracefulExitVerifiesIdentity`** — `graceful_exit` never sends a close signal when `verify_process` fails to confirm the bound PID/start_time/install_dir.
4. **`NoExitSuccessWhilePidAlive`** — `graceful_exit` only reports `exited=True` after `is_process_alive(bound.pid)` is `False`.

## Run the check

```powershell
$env:TLA2TOOLS = "D:\code\hiro-gakumas-hero\cache\formal\tla2tools-1.7.4.jar"
.venv\Scripts\python.exe tools\formal\run_tlc.py --check-freshness
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_lifecycle\DmmLifecycle.tla --config formal\dmm_lifecycle\DmmLifecycle.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_lifecycle\DmmLifecycle.tla --config formal\dmm_lifecycle\LegacySplitLockRoot.cfg
```
