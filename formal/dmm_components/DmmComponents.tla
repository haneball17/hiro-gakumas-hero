---- MODULE DmmComponents ----
(***************************************************************************
 * Formal model of hiro_local_core.components & DmmComponentManager
 * transaction lifecycle, M2 pending-input exclusion, backup verification,
 * committed combination preservation, corrupt-ledger fail-closed, and
 * rollback idempotency (ADR-0003 M3 + R3).
 *
 * See skills/verify-dmm-components/SKILL.md for coverage and controls.
 ***************************************************************************)

CONSTANT Policy
ASSUME Policy \in {
    "Safe",
    "LegacyAllowTaskWhilePending",
    "LegacyOverwriteUserMod",
    "LegacyUnverifiedRollback",
    "LegacyVerifyBypassPending",
    "LegacyDropActiveComb"
}

VARIABLES
    ledgerStatus,               \* "unmanaged" | "staged" | "backed_up" | "applying" | "pending_verify" | "committed" | "rolling_back" | "rolled_back" | "blocked_recovery"
    backupState,                \* "none" | "ok" | "corrupt"
    diskState,                  \* "orig" | "partial_apply" | "installed" | "partial_rollback" | "user_modified"
    pendingInputActive,         \* M2 pending/frozen input record active on disk
    activeComb,                 \* "none" | "v1" | "v2"
    prevCommittedComb,          \* "none" | "v1"
    ledgerCorrupt,              \* TRUE when ledger JSON/schema is corrupt -> fail-closed blocked_recovery
    normalTaskRanWhilePending,  \* ghost: normal task allowed while unfinished or blocked
    overwroteUnfinishedBackup,  \* ghost: stage_and_install overwrote unfinished backup
    partialRollbackCorruption,  \* ghost: rollback mutated disk with missing/corrupt backup or user modification
    doubleRollbackRan,          \* ghost: second rollback mutated disk instead of idempotent noop
    mutatedWhilePendingInput,   \* ghost: component install/verify/recover/rollback ran while M2 pendingInputActive = TRUE
    droppedCommittedComb        \* ghost: rollback/recover cleared previous committed combination

vars == <<
    ledgerStatus, backupState, diskState, pendingInputActive,
    activeComb, prevCommittedComb, ledgerCorrupt,
    normalTaskRanWhilePending, overwroteUnfinishedBackup,
    partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
    droppedCommittedComb
>>

UnfinishedPhases == {"staged", "backed_up", "applying", "pending_verify", "rolling_back", "blocked_recovery"}

NextCommitted == IF prevCommittedComb = "none" THEN "v1" ELSE "v2"
SavedPrevCommitted == IF activeComb = "v1" THEN "v1" ELSE prevCommittedComb

TypeOK ==
    /\ ledgerStatus \in {"unmanaged", "staged", "backed_up", "applying", "pending_verify", "committed", "rolling_back", "rolled_back", "blocked_recovery"}
    /\ backupState \in {"none", "ok", "corrupt"}
    /\ diskState \in {"orig", "partial_apply", "installed", "partial_rollback", "user_modified"}
    /\ pendingInputActive \in BOOLEAN
    /\ activeComb \in {"none", "v1", "v2"}
    /\ prevCommittedComb \in {"none", "v1"}
    /\ ledgerCorrupt \in BOOLEAN
    /\ normalTaskRanWhilePending \in BOOLEAN
    /\ overwroteUnfinishedBackup \in BOOLEAN
    /\ partialRollbackCorruption \in BOOLEAN
    /\ doubleRollbackRan \in BOOLEAN
    /\ mutatedWhilePendingInput \in BOOLEAN
    /\ droppedCommittedComb \in BOOLEAN

Init ==
    /\ ledgerStatus = "unmanaged"
    /\ backupState = "none"
    /\ diskState = "orig"
    /\ pendingInputActive = FALSE
    /\ activeComb = "none"
    /\ prevCommittedComb = "none"
    /\ ledgerCorrupt = FALSE
    /\ normalTaskRanWhilePending = FALSE
    /\ overwroteUnfinishedBackup = FALSE
    /\ partialRollbackCorruption = FALSE
    /\ doubleRollbackRan = FALSE
    /\ mutatedWhilePendingInput = FALSE
    /\ droppedCommittedComb = FALSE

TogglePendingInput ==
    /\ pendingInputActive' = ~pendingInputActive
    /\ UNCHANGED <<ledgerStatus, backupState, diskState,
                   activeComb, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
                   droppedCommittedComb>>

CorruptLedger ==
    /\ ~ledgerCorrupt
    /\ ledgerStatus # "unmanaged"
    /\ ledgerCorrupt' = TRUE
    /\ ledgerStatus' = "blocked_recovery"
    /\ UNCHANGED <<backupState, diskState, pendingInputActive,
                   activeComb, prevCommittedComb,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
                   droppedCommittedComb>>

StageInstallSuccess ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ prevCommittedComb' = SavedPrevCommitted
    /\ ledgerStatus' = "pending_verify"
    /\ backupState' = "ok"
    /\ diskState' = "installed"
    /\ overwroteUnfinishedBackup' = (overwroteUnfinishedBackup \/ (ledgerStatus \in UnfinishedPhases))
    /\ mutatedWhilePendingInput' = (mutatedWhilePendingInput \/ pendingInputActive)
    /\ UNCHANGED <<pendingInputActive, activeComb, ledgerCorrupt,
                   normalTaskRanWhilePending, partialRollbackCorruption, doubleRollbackRan,
                   droppedCommittedComb>>

StageInstallCrashAtStaged ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ prevCommittedComb' = SavedPrevCommitted
    /\ ledgerStatus' = "staged"
    /\ backupState' = "none"
    /\ diskState' = "orig"
    /\ UNCHANGED <<pendingInputActive, activeComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
                   droppedCommittedComb>>

StageInstallCrashAtApplying ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ prevCommittedComb' = SavedPrevCommitted
    /\ ledgerStatus' = "applying"
    /\ backupState' = "ok"
    /\ diskState' = "partial_apply"
    /\ UNCHANGED <<pendingInputActive, activeComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
                   droppedCommittedComb>>

VerifyCommitSuccess ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ledgerStatus = "pending_verify"
    /\ diskState = "installed"
    /\ ledgerStatus' = "committed"
    /\ activeComb' = NextCommitted
    /\ UNCHANGED <<backupState, diskState, pendingInputActive, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput,
                   droppedCommittedComb>>

VerifyFailRollback ==
    /\ ~ledgerCorrupt
    /\ IF Policy = "LegacyVerifyBypassPending" THEN TRUE ELSE ~pendingInputActive
    /\ ledgerStatus = "pending_verify"
    /\ IF Policy = "LegacyOverwriteUserMod" THEN TRUE ELSE diskState # "user_modified"
    /\ IF Policy = "LegacyUnverifiedRollback" THEN TRUE ELSE backupState = "ok"
    /\ ledgerStatus' = "rolled_back"
    /\ diskState' = "orig"
    /\ activeComb' = IF Policy = "LegacyDropActiveComb" THEN "none" ELSE prevCommittedComb
    /\ partialRollbackCorruption' = (partialRollbackCorruption \/ diskState = "user_modified" \/ backupState # "ok")
    /\ mutatedWhilePendingInput' = (mutatedWhilePendingInput \/ pendingInputActive)
    /\ droppedCommittedComb' = (droppedCommittedComb \/ (Policy = "LegacyDropActiveComb" /\ prevCommittedComb # "none"))
    /\ UNCHANGED <<backupState, pendingInputActive, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup, doubleRollbackRan>>

RecoverStaged ==
    /\ ~ledgerCorrupt
    /\ IF Policy = "LegacyVerifyBypassPending" THEN TRUE ELSE ~pendingInputActive
    /\ ledgerStatus = "staged"
    /\ ledgerStatus' = "rolled_back"
    /\ diskState' = "orig"
    /\ activeComb' = IF Policy = "LegacyDropActiveComb" THEN "none" ELSE prevCommittedComb
    /\ mutatedWhilePendingInput' = (mutatedWhilePendingInput \/ pendingInputActive)
    /\ droppedCommittedComb' = (droppedCommittedComb \/ (Policy = "LegacyDropActiveComb" /\ prevCommittedComb # "none"))
    /\ UNCHANGED <<backupState, pendingInputActive, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan>>

UserModifiesDisk ==
    /\ ~ledgerCorrupt
    /\ ledgerStatus \in {"pending_verify", "committed"}
    /\ diskState = "installed"
    /\ diskState' = "user_modified"
    /\ UNCHANGED <<ledgerStatus, backupState, pendingInputActive, activeComb, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput, droppedCommittedComb>>

BackupCorrupts ==
    /\ ~ledgerCorrupt
    /\ backupState = "ok"
    /\ backupState' = "corrupt"
    /\ UNCHANGED <<ledgerStatus, diskState, pendingInputActive, activeComb, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput, droppedCommittedComb>>

RollbackSuccess ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ledgerStatus \in {"backed_up", "applying", "pending_verify", "committed", "rolling_back"}
    /\ IF Policy = "LegacyOverwriteUserMod"
          THEN TRUE
          ELSE diskState # "user_modified"
    /\ IF Policy = "LegacyUnverifiedRollback"
          THEN TRUE
          ELSE backupState = "ok"
    /\ ledgerStatus' = "rolled_back"
    /\ diskState' = "orig"
    /\ activeComb' = IF Policy = "LegacyDropActiveComb" THEN "none" ELSE prevCommittedComb
    /\ partialRollbackCorruption' = (partialRollbackCorruption \/ diskState = "user_modified" \/ backupState # "ok")
    /\ droppedCommittedComb' = (droppedCommittedComb \/ (Policy = "LegacyDropActiveComb" /\ prevCommittedComb # "none"))
    /\ UNCHANGED <<backupState, pendingInputActive, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup, doubleRollbackRan, mutatedWhilePendingInput>>

RollbackBlockedOnUnverifiable ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ledgerStatus \in {"backed_up", "applying", "pending_verify", "committed"}
    /\ backupState # "ok"
    /\ ledgerStatus' = "blocked_recovery"
    /\ UNCHANGED <<backupState, diskState, pendingInputActive, activeComb, prevCommittedComb, ledgerCorrupt,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput, droppedCommittedComb>>

RollbackIdempotentNoop ==
    /\ ~ledgerCorrupt
    /\ ~pendingInputActive
    /\ ledgerStatus = "rolled_back"
    /\ diskState = "orig"
    /\ UNCHANGED vars

RunNormalTask ==
    /\ ~pendingInputActive
    /\ IF Policy = "LegacyAllowTaskWhilePending"
          THEN TRUE
          ELSE (~ledgerCorrupt /\ ~(ledgerStatus \in UnfinishedPhases))
    /\ normalTaskRanWhilePending' = (normalTaskRanWhilePending \/ ledgerCorrupt \/ (ledgerStatus \in UnfinishedPhases))
    /\ UNCHANGED <<ledgerStatus, backupState, diskState, pendingInputActive,
                   activeComb, prevCommittedComb, ledgerCorrupt,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan,
                   mutatedWhilePendingInput, droppedCommittedComb>>

Next ==
    \/ TogglePendingInput
    \/ CorruptLedger
    \/ StageInstallSuccess
    \/ StageInstallCrashAtStaged
    \/ StageInstallCrashAtApplying
    \/ VerifyCommitSuccess
    \/ VerifyFailRollback
    \/ RecoverStaged
    \/ UserModifiesDisk
    \/ BackupCorrupts
    \/ RollbackSuccess
    \/ RollbackBlockedOnUnverifiable
    \/ RollbackIdempotentNoop
    \/ RunNormalTask

NormalTasksBlockedWhilePending == ~normalTaskRanWhilePending
NoOverwriteUnfinishedBackup == ~overwroteUnfinishedBackup
NoPartialRollbackCorruption == ~partialRollbackCorruption
NoDoubleRollbackCorruption == ~doubleRollbackRan
NoMutationWhilePendingInput == ~mutatedWhilePendingInput
RollbackPreservesCommittedComb == ~droppedCommittedComb

====
