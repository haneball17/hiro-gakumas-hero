---- MODULE DmmComponents ----
(***************************************************************************
 * Formal model of hiro_local_core.components & DmmComponentManager
 * transaction lifecycle, M2 pending-input exclusion, backup verification,
 * and rollback idempotency (ADR-0003 M3).
 *
 * See skills/verify-dmm-components/SKILL.md for coverage and controls.
 ***************************************************************************)

CONSTANT Policy
ASSUME Policy \in {"Safe", "LegacyAllowTaskWhilePending", "LegacyOverwriteUserMod", "LegacyUnverifiedRollback"}

VARIABLES
    ledgerStatus,               \* "unmanaged" | "staged" | "backed_up" | "applying" | "pending_verify" | "committed" | "rolling_back" | "rolled_back" | "blocked_recovery"
    backupState,                \* "none" | "ok" | "corrupt"
    diskState,                  \* "orig" | "partial_apply" | "installed" | "partial_rollback" | "user_modified"
    pendingInputActive,         \* M2 pending/frozen input record active on disk
    normalTaskRanWhilePending,  \* ghost: normal task allowed while unfinished or blocked
    overwroteUnfinishedBackup,  \* ghost: stage_and_install overwrote unfinished backup
    partialRollbackCorruption,  \* ghost: rollback mutated disk with missing/corrupt backup or user modification
    doubleRollbackRan,          \* ghost: second rollback mutated disk instead of idempotent noop
    mutatedWhilePendingInput    \* ghost: component install/rollback ran while M2 pendingInputActive = TRUE

vars == <<
    ledgerStatus, backupState, diskState, pendingInputActive,
    normalTaskRanWhilePending, overwroteUnfinishedBackup,
    partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput
>>

UnfinishedPhases == {"staged", "backed_up", "applying", "pending_verify", "rolling_back", "blocked_recovery"}

TypeOK ==
    /\ ledgerStatus \in {"unmanaged", "staged", "backed_up", "applying", "pending_verify", "committed", "rolling_back", "rolled_back", "blocked_recovery"}
    /\ backupState \in {"none", "ok", "corrupt"}
    /\ diskState \in {"orig", "partial_apply", "installed", "partial_rollback", "user_modified"}
    /\ pendingInputActive \in BOOLEAN
    /\ normalTaskRanWhilePending \in BOOLEAN
    /\ overwroteUnfinishedBackup \in BOOLEAN
    /\ partialRollbackCorruption \in BOOLEAN
    /\ doubleRollbackRan \in BOOLEAN
    /\ mutatedWhilePendingInput \in BOOLEAN

Init ==
    /\ ledgerStatus = "unmanaged"
    /\ backupState = "none"
    /\ diskState = "orig"
    /\ pendingInputActive = FALSE
    /\ normalTaskRanWhilePending = FALSE
    /\ overwroteUnfinishedBackup = FALSE
    /\ partialRollbackCorruption = FALSE
    /\ doubleRollbackRan = FALSE
    /\ mutatedWhilePendingInput = FALSE

TogglePendingInput ==
    /\ pendingInputActive' = ~pendingInputActive
    /\ UNCHANGED <<ledgerStatus, backupState, diskState,
                   normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

StageInstallSuccess ==
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ ledgerStatus' = "pending_verify"
    /\ backupState' = "ok"
    /\ diskState' = "installed"
    /\ overwroteUnfinishedBackup' = (overwroteUnfinishedBackup \/ (ledgerStatus \in UnfinishedPhases))
    /\ mutatedWhilePendingInput' = (mutatedWhilePendingInput \/ pendingInputActive)
    /\ UNCHANGED <<pendingInputActive, normalTaskRanWhilePending, partialRollbackCorruption, doubleRollbackRan>>

StageInstallCrashAtStaged ==
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ ledgerStatus' = "staged"
    /\ backupState' = "none"
    /\ diskState' = "orig"
    /\ UNCHANGED <<pendingInputActive, normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

StageInstallCrashAtApplying ==
    /\ ~pendingInputActive
    /\ ~(ledgerStatus \in UnfinishedPhases)
    /\ ledgerStatus' = "applying"
    /\ backupState' = "ok"
    /\ diskState' = "partial_apply"
    /\ UNCHANGED <<pendingInputActive, normalTaskRanWhilePending, overwroteUnfinishedBackup,
                   partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

VerifyCommitSuccess ==
    /\ ~pendingInputActive
    /\ ledgerStatus = "pending_verify"
    /\ diskState = "installed"
    /\ ledgerStatus' = "committed"
    /\ UNCHANGED <<backupState, diskState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

RecoverStaged ==
    /\ ~pendingInputActive
    /\ ledgerStatus = "staged"
    /\ ledgerStatus' = "rolled_back"
    /\ diskState' = "orig"
    /\ UNCHANGED <<backupState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

UserModifiesDisk ==
    /\ ledgerStatus \in {"pending_verify", "committed"}
    /\ diskState = "installed"
    /\ diskState' = "user_modified"
    /\ UNCHANGED <<ledgerStatus, backupState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

BackupCorrupts ==
    /\ backupState = "ok"
    /\ backupState' = "corrupt"
    /\ UNCHANGED <<ledgerStatus, diskState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

RollbackSuccess ==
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
    /\ partialRollbackCorruption' = (partialRollbackCorruption \/ diskState = "user_modified" \/ backupState # "ok")
    /\ UNCHANGED <<backupState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, doubleRollbackRan, mutatedWhilePendingInput>>

RollbackBlockedOnUnverifiable ==
    /\ ~pendingInputActive
    /\ ledgerStatus \in {"backed_up", "applying", "pending_verify", "committed"}
    /\ backupState # "ok"
    /\ ledgerStatus' = "blocked_recovery"
    /\ UNCHANGED <<backupState, diskState, pendingInputActive, normalTaskRanWhilePending,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

RollbackIdempotentNoop ==
    /\ ~pendingInputActive
    /\ ledgerStatus = "rolled_back"
    /\ diskState = "orig"
    /\ UNCHANGED vars

RunNormalTask ==
    /\ ~pendingInputActive
    /\ IF Policy = "LegacyAllowTaskWhilePending"
          THEN TRUE
          ELSE ~(ledgerStatus \in UnfinishedPhases)
    /\ normalTaskRanWhilePending' = (normalTaskRanWhilePending \/ (ledgerStatus \in UnfinishedPhases))
    /\ UNCHANGED <<ledgerStatus, backupState, diskState, pendingInputActive,
                   overwroteUnfinishedBackup, partialRollbackCorruption, doubleRollbackRan, mutatedWhilePendingInput>>

Next ==
    \/ TogglePendingInput
    \/ StageInstallSuccess
    \/ StageInstallCrashAtStaged
    \/ StageInstallCrashAtApplying
    \/ VerifyCommitSuccess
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

====
