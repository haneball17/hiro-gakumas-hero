---
name: verify-dmm-components
description: Formally verify hiro_local_core.components and DmmComponentManager transaction states, M2 pending-input exclusion, backup pre-checks, and idempotent rollback using TLA+ / TLC.
---

# Verify DMM Component Transaction & Rollback

Formally model-checks the Windows DMM `hiro_local_core.components` & `DmmComponentManager` transaction ledger and rollback protocol with TLC (`v1.7.4`).

## Properties & harm

1. **`NormalTasksBlockedWhilePending`** — Normal game tasks are blocked while the ledger is in any unfinished or `blocked_recovery` phase.
2. **`NoOverwriteUnfinishedBackup`** — `stage_and_install` refuses to start while an unfinished transaction exists.
3. **`NoPartialRollbackCorruption`** — Rollback verifies all backup files exist and match `before_sha256` (and no user modifications conflict) before mutating disk.
4. **`NoDoubleRollbackCorruption`** — Rollback on an already `rolled_back` ledger is an idempotent noop.
5. **`NoMutationWhilePendingInput`** — Active M2 pending/frozen input blocks component install/upgrade/verify/recover/rollback.
6. **`RollbackPreservesCommittedComb`** — Rollback and staged crash recovery restore the previous committed combination instead of clearing `active_combination_id`.

## Run from the repository root

```powershell
$env:TLA2TOOLS = "D:\code\hiro-gakumas-hero\cache\formal\tla2tools-1.7.4.jar"
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\DmmComponents.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\LegacyAllowTaskWhilePending.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\LegacyOverwriteUserMod.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\LegacyUnverifiedRollback.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\LegacyVerifyBypassPending.cfg
.venv\Scripts\python.exe tools\formal\run_tlc.py --spec formal\dmm_components\DmmComponents.tla --config formal\dmm_components\LegacyDropActiveComb.cfg
```
