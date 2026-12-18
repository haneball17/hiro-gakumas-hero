---- MODULE DmmLifecycle ----
(***************************************************************************
 * Formal model of DmmOperationLease and DmmLifecycleManager.graceful_exit
 * in src/hiro_local/store/file_lease.py & src/hiro/devices/dmm_lifecycle.py,
 * and shared lock_root mutual exclusion with DmmComponentManager (ADR-0003 R3).
 *
 * See skills/verify-dmm-lifecycle/SKILL.md for coverage and controls.
 ***************************************************************************)

EXTENDS Integers

CONSTANT Policy
ASSUME Policy \in {"Safe", "LegacySplitLockRoot"}

VARIABLES
    activeOwner,            \* _REGISTRY._slots[key].owner_token: "none" | "o1" | "o2"
    activeDepth,            \* _REGISTRY._slots[key].depth: 0..2
    fileLockHeld,           \* underlying OS FileLock acquired by task/shared lock_root
    compFileLockHeld,       \* legacy bug: separate OS FileLock in state_dir/locks
    h1aHeld,                \* owner o1 handle A _acquired
    h1bHeld,                \* owner o1 handle B _acquired
    h2Held,                 \* owner o2 (component manager) handle _acquired
    pidAlive,               \* bound game PID still alive
    identityMatch,          \* verify_process(bound) result
    closeSent,              \* graceful close was sent
    closeSentUnverified,    \* ghost: close sent without identityMatch
    exitReturnedWhileAlive  \* ghost: graceful_exit returned exited=True while pidAlive

vars == <<
    activeOwner, activeDepth, fileLockHeld, compFileLockHeld,
    h1aHeld, h1bHeld, h2Held,
    pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive
>>

TypeOK ==
    /\ activeOwner \in {"none", "o1", "o2"}
    /\ activeDepth \in 0..2
    /\ fileLockHeld \in BOOLEAN
    /\ compFileLockHeld \in BOOLEAN
    /\ h1aHeld \in BOOLEAN
    /\ h1bHeld \in BOOLEAN
    /\ h2Held \in BOOLEAN
    /\ pidAlive \in BOOLEAN
    /\ identityMatch \in BOOLEAN
    /\ closeSent \in BOOLEAN
    /\ closeSentUnverified \in BOOLEAN
    /\ exitReturnedWhileAlive \in BOOLEAN

Init ==
    /\ activeOwner = "none"
    /\ activeDepth = 0
    /\ fileLockHeld = FALSE
    /\ compFileLockHeld = FALSE
    /\ h1aHeld = FALSE
    /\ h1bHeld = FALSE
    /\ h2Held = FALSE
    /\ pidAlive = TRUE
    /\ identityMatch = TRUE
    /\ closeSent = FALSE
    /\ closeSentUnverified = FALSE
    /\ exitReturnedWhileAlive = FALSE

\* acquire() protected by _LOCK; reentrant handles share holder_file_lock
AcquireH1a ==
    /\ ~h1aHeld
    /\ IF activeOwner = "o1" /\ activeDepth < 2
          THEN /\ activeDepth' = activeDepth + 1
               /\ h1aHeld' = TRUE
               /\ UNCHANGED <<activeOwner, fileLockHeld>>
       ELSE IF activeOwner = "none" /\ ~fileLockHeld
          THEN /\ activeOwner' = "o1"
               /\ activeDepth' = 1
               /\ fileLockHeld' = TRUE
               /\ h1aHeld' = TRUE
       ELSE FALSE
    /\ UNCHANGED <<compFileLockHeld, h1bHeld, h2Held, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

AcquireH1b ==
    /\ ~h1bHeld
    /\ IF activeOwner = "o1" /\ activeDepth < 2
          THEN /\ activeDepth' = activeDepth + 1
               /\ h1bHeld' = TRUE
               /\ UNCHANGED <<activeOwner, fileLockHeld>>
       ELSE IF activeOwner = "none" /\ ~fileLockHeld
          THEN /\ activeOwner' = "o1"
               /\ activeDepth' = 1
               /\ fileLockHeld' = TRUE
               /\ h1bHeld' = TRUE
       ELSE FALSE
    /\ UNCHANGED <<compFileLockHeld, h1aHeld, h2Held, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

\* Component manager (o2): Safe shares fileLockHeld; LegacySplitLockRoot locks separate compFileLockHeld
AcquireH2 ==
    /\ ~h2Held
    /\ IF Policy = "LegacySplitLockRoot"
          THEN /\ ~compFileLockHeld
               /\ compFileLockHeld' = TRUE
               /\ h2Held' = TRUE
               /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld>>
          ELSE /\ activeOwner = "none"
               /\ ~fileLockHeld
               /\ activeOwner' = "o2"
               /\ activeDepth' = 1
               /\ fileLockHeld' = TRUE
               /\ h2Held' = TRUE
               /\ UNCHANGED <<compFileLockHeld>>
    /\ UNCHANGED <<h1aHeld, h1bHeld, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

\* release() releases holder_file_lock when depth drops to 0 regardless of handle order
ReleaseH1a ==
    /\ h1aHeld
    /\ h1aHeld' = FALSE
    /\ IF activeDepth > 1
          THEN /\ activeDepth' = activeDepth - 1
               /\ UNCHANGED <<activeOwner, fileLockHeld>>
          ELSE /\ activeOwner' = "none"
               /\ activeDepth' = 0
               /\ fileLockHeld' = FALSE
    /\ UNCHANGED <<compFileLockHeld, h1bHeld, h2Held, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

ReleaseH1b ==
    /\ h1bHeld
    /\ h1bHeld' = FALSE
    /\ IF activeDepth > 1
          THEN /\ activeDepth' = activeDepth - 1
               /\ UNCHANGED <<activeOwner, fileLockHeld>>
          ELSE /\ activeOwner' = "none"
               /\ activeDepth' = 0
               /\ fileLockHeld' = FALSE
    /\ UNCHANGED <<compFileLockHeld, h1aHeld, h2Held, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

ReleaseH2 ==
    /\ h2Held
    /\ h2Held' = FALSE
    /\ IF Policy = "LegacySplitLockRoot"
          THEN /\ compFileLockHeld' = FALSE
               /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld>>
          ELSE /\ activeOwner' = "none"
               /\ activeDepth' = 0
               /\ fileLockHeld' = FALSE
               /\ UNCHANGED <<compFileLockHeld>>
    /\ UNCHANGED <<h1aHeld, h1bHeld, pidAlive, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

IdentityDrifts ==
    /\ identityMatch
    /\ ~closeSent
    /\ identityMatch' = FALSE
    /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld, compFileLockHeld,
                   h1aHeld, h1bHeld, h2Held, pidAlive, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

SendGracefulClose ==
    /\ activeOwner = "o1"
    /\ pidAlive
    /\ identityMatch
    /\ ~closeSent
    /\ closeSent' = TRUE
    /\ closeSentUnverified' = (closeSentUnverified \/ ~identityMatch)
    /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld, compFileLockHeld,
                   h1aHeld, h1bHeld, h2Held, pidAlive, identityMatch, exitReturnedWhileAlive>>

PidExits ==
    /\ pidAlive
    /\ closeSent
    /\ pidAlive' = FALSE
    /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld, compFileLockHeld,
                   h1aHeld, h1bHeld, h2Held, identityMatch, closeSent, closeSentUnverified, exitReturnedWhileAlive>>

ReturnExitSuccess ==
    /\ activeOwner = "o1"
    /\ ~pidAlive
    /\ exitReturnedWhileAlive' = (exitReturnedWhileAlive \/ pidAlive)
    /\ UNCHANGED <<activeOwner, activeDepth, fileLockHeld, compFileLockHeld,
                   h1aHeld, h1bHeld, h2Held, pidAlive, identityMatch, closeSent, closeSentUnverified>>

Next ==
    \/ AcquireH1a
    \/ AcquireH1b
    \/ AcquireH2
    \/ ReleaseH1a
    \/ ReleaseH1b
    \/ ReleaseH2
    \/ IdentityDrifts
    \/ SendGracefulClose
    \/ PidExits
    \/ ReturnExitSuccess

MutualExclusionAcrossOwners == ~((h1aHeld \/ h1bHeld) /\ h2Held)
NoFileLockLeakWhenAllReleased == (~h1aHeld /\ ~h1bHeld /\ ~h2Held) => (~fileLockHeld /\ ~compFileLockHeld)
GracefulExitVerifiesIdentity == ~closeSentUnverified
NoExitSuccessWhilePidAlive == ~exitReturnedWhileAlive

====
