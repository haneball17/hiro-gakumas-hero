---- MODULE GakuInputFreeze ----
(***************************************************************************
 * Formal model of hiro_local_core.input_safety, GakuAutoToolsDevice, and
 * write-ahead pending action persistence (ADR-0003 M2).
 *
 * See skills/verify-dmm-input-freeze/SKILL.md for coverage and controls.
 ***************************************************************************)

EXTENDS Naturals

CONSTANT Policy
ASSUME Policy \in {"Manual", "LegacyProvider", "LegacyPresent", "LegacyMemoryOnly"}

VARIABLES
    captureSeq,                  \* bounded Present capture counter, independent of gameFrame
    connected,                   \* self._connected (bool)
    boundState,                  \* self._bound_identity: "none" | "partial" | "full"
    cachedFrame,                 \* cached observation used for coordinates
    gameFrame,                   \* real game render frame: "f1" | "f2"
    freezes,                     \* in-memory session freezes
    persistedPending,            \* durable pending/frozen record: "none" | "pending" | "frozen"
    frozenPreFrame,              \* cached observation at freeze
    sessionUncertain,            \* ghost: TRUE after OUTCOME_UNKNOWN or write-ahead crash until manual recovery
    sentAtFrame,                 \* ghost: gameFrame when the uncertain input was sent
    unverifiedSend,              \* ghost: TRUE if an input was sent while sessionUncertain = TRUE
    staleUnfreeze,               \* ghost: TRUE if verify_frozen_outcome unfroze on the same frame as send
    tapWithoutFrame,             \* ghost: TRUE if tap/swipe sent without a valid cached frame
    reconnectDroppedBoundFreeze, \* ghost: TRUE if reconnecting a bound session lost its freeze
    sendAfterCrashWithPending,   \* ghost: TRUE if send occurred while persistedPending # "none"
    autoUnfrozeAcrossRestart     \* ghost: TRUE if restart cleared uncertainty without manual confirmation

vars == <<captureSeq,
    connected, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
    sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze,
    tapWithoutFrame, reconnectDroppedBoundFreeze,
    sendAfterCrashWithPending, autoUnfrozeAcrossRestart
>>

SessionKeys == {"host", "partial", "full"}
NoFrame == [scene |-> "none", seq |-> 0]
FrameIds == {NoFrame} \cup [scene : {"f1", "f2"}, seq : 1..2]
NextSeq == IF captureSeq = 0 THEN 1 ELSE 2
Snapshot == [scene |-> gameFrame, seq |-> NextSeq]

SessionKey ==
    IF boundState = "full" THEN "full"
    ELSE IF boundState = "partial" THEN "partial"
    ELSE "host"

IsFrozen == (SessionKey \in freezes) \/ (persistedPending # "none")

TypeOK ==
    /\ captureSeq \in 0..2
    /\ connected \in BOOLEAN
    /\ boundState \in {"none", "partial", "full"}
    /\ cachedFrame \in FrameIds
    /\ gameFrame \in {"f1", "f2"}
    /\ freezes \subseteq SessionKeys
    /\ persistedPending \in {"none", "pending", "frozen"}
    /\ frozenPreFrame \in FrameIds
    /\ sessionUncertain \in BOOLEAN
    /\ sentAtFrame \in {"f1", "f2"}
    /\ unverifiedSend \in BOOLEAN
    /\ staleUnfreeze \in BOOLEAN
    /\ tapWithoutFrame \in BOOLEAN
    /\ reconnectDroppedBoundFreeze \in BOOLEAN
    /\ sendAfterCrashWithPending \in BOOLEAN
    /\ autoUnfrozeAcrossRestart \in BOOLEAN

Init ==
    /\ captureSeq = 0
    /\ connected = FALSE
    /\ boundState = "none"
    /\ cachedFrame = NoFrame
    /\ gameFrame = "f1"
    /\ freezes = {}
    /\ persistedPending = "none"
    /\ frozenPreFrame = NoFrame
    /\ sessionUncertain = FALSE
    /\ sentAtFrame = "f1"
    /\ unverifiedSend = FALSE
    /\ staleUnfreeze = FALSE
    /\ tapWithoutFrame = FALSE
    /\ reconnectDroppedBoundFreeze = FALSE
    /\ sendAfterCrashWithPending = FALSE
    /\ autoUnfrozeAcrossRestart = FALSE

ConnectPartial ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = TRUE
    /\ boundState' = "partial"
    /\ UNCHANGED <<captureSeq, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

ConnectFull ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = TRUE
    /\ boundState' = "full"
    /\ UNCHANGED <<captureSeq, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

ReconnectSame ==
    /\ ~connected
    /\ boundState \in {"partial", "full"}
    /\ connected' = TRUE
    /\ reconnectDroppedBoundFreeze' =
        (reconnectDroppedBoundFreeze \/ (boundState = "full" /\ sessionUncertain /\ ~("full" \in freezes) /\ persistedPending = "none"))
    /\ UNCHANGED <<captureSeq, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

ReconnectUpgradeFull ==
    /\ ~connected
    /\ boundState = "partial"
    /\ LET newFreezes ==
           IF "partial" \in freezes
              THEN (freezes \ {"partial"}) \cup {"full"}
              ELSE freezes
       IN
           /\ connected' = TRUE
           /\ boundState' = "full"
           /\ freezes' = newFreezes
           /\ reconnectDroppedBoundFreeze' =
               (reconnectDroppedBoundFreeze \/ (sessionUncertain /\ ~("full" \in newFreezes) /\ persistedPending = "none"))
    /\ UNCHANGED <<captureSeq, cachedFrame, gameFrame, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

CloseConn ==
    /\ connected
    /\ connected' = FALSE
    /\ cachedFrame' = NoFrame
    /\ UNCHANGED <<captureSeq, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

StatusUpgradeIdentity ==
    /\ connected
    /\ boundState = "partial"
    /\ boundState' = "full"
    /\ freezes' =
        IF "partial" \in freezes
           THEN (freezes \ {"partial"}) \cup {"full"}
           ELSE freezes
    /\ UNCHANGED <<captureSeq, connected, cachedFrame, gameFrame, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

GrabFrame ==
    /\ connected
    /\ captureSeq' = NextSeq
    /\ cachedFrame' = Snapshot
    /\ UNCHANGED <<connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

GeometryInvalidated ==
    /\ connected
    /\ cachedFrame # NoFrame
    /\ cachedFrame' = NoFrame
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

GameAdvancesFrame ==
    /\ gameFrame = "f1"
    /\ gameFrame' = "f2"
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

TapSubmit ==
    /\ tapWithoutFrame' = (tapWithoutFrame \/ cachedFrame = NoFrame)
    /\ connected
    /\ ~IsFrozen
    /\ cachedFrame # NoFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze,
                   reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart>>

TapUnknown ==
    /\ tapWithoutFrame' = (tapWithoutFrame \/ cachedFrame = NoFrame)
    /\ connected
    /\ ~IsFrozen
    /\ cachedFrame # NoFrame
    /\ freezes' = freezes \cup {SessionKey}
    /\ persistedPending' = IF Policy = "LegacyMemoryOnly" THEN persistedPending ELSE "frozen"
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                    reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart>>

TypeTextSubmit ==
    /\ connected
    /\ ~IsFrozen
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart>>

TypeTextUnknown ==
    /\ connected
    /\ ~IsFrozen
    /\ freezes' = freezes \cup {SessionKey}
    /\ persistedPending' = IF Policy = "LegacyMemoryOnly" THEN persistedPending ELSE "frozen"
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart>>

\* Write-ahead pending record persisted before socket send, followed by process crash before response.
WriteAheadCrash ==
    /\ connected
    /\ ~IsFrozen
    /\ connected' = FALSE
    /\ cachedFrame' = NoFrame
    /\ freezes' = IF Policy = "LegacyMemoryOnly" THEN {} ELSE freezes \cup {SessionKey}
    /\ persistedPending' = IF Policy = "LegacyMemoryOnly" THEN "none" ELSE "pending"
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ UNCHANGED <<captureSeq, boundState, gameFrame, unverifiedSend, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

\* Process restart loads durable pending record; LegacyMemoryOnly drops in-memory freezes across crash!
RestartAfterCrash ==
    /\ ~connected
    /\ boundState \in {"partial", "full"}
    /\ connected' = TRUE
    /\ IF Policy = "LegacyMemoryOnly"
          THEN /\ freezes' = {}
               /\ autoUnfrozeAcrossRestart' = (autoUnfrozeAcrossRestart \/ sessionUncertain)
          ELSE /\ freezes' = IF persistedPending # "none" THEN freezes \cup {SessionKey} ELSE freezes
               /\ UNCHANGED autoUnfrozeAcrossRestart
    /\ UNCHANGED <<captureSeq, boundState, cachedFrame, gameFrame, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze, sendAfterCrashWithPending>>

VerifyFrozenRefused ==
    /\ IsFrozen
    /\ Policy \in {"Manual", "LegacyMemoryOnly"}
    /\ UNCHANGED vars

VerifyFrozenUnfreeze ==
    /\ connected
    /\ IsFrozen
    /\ frozenPreFrame # NoFrame
    /\ CASE Policy = "LegacyProvider" -> frozenPreFrame.scene = "f1" /\ gameFrame = "f2"
         [] Policy = "LegacyPresent" -> NextSeq > frozenPreFrame.seq
         [] OTHER -> FALSE
    /\ freezes' = freezes \ {SessionKey}
    /\ persistedPending' = "none"
    /\ frozenPreFrame' = NoFrame
    /\ captureSeq' = NextSeq
    /\ cachedFrame' = Snapshot
    /\ staleUnfreeze' = (staleUnfreeze \/ gameFrame = sentAtFrame)
    /\ UNCHANGED <<connected, boundState, gameFrame, sessionUncertain, sentAtFrame,
                   unverifiedSend, tapWithoutFrame, reconnectDroppedBoundFreeze,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

ConfirmManualRecovery ==
    /\ IsFrozen
    /\ freezes' = freezes \ {SessionKey}
    /\ persistedPending' = "none"
    /\ frozenPreFrame' = NoFrame
    /\ cachedFrame' = NoFrame
    /\ sessionUncertain' = FALSE
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, sentAtFrame, unverifiedSend,
                   staleUnfreeze, tapWithoutFrame, reconnectDroppedBoundFreeze,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart>>

Next ==
    \/ GrabFrame
    \/ VerifyFrozenUnfreeze
    \/ ConnectPartial
    \/ ConnectFull
    \/ ReconnectSame
    \/ ReconnectUpgradeFull
    \/ CloseConn
    \/ StatusUpgradeIdentity
    \/ GeometryInvalidated
    \/ GameAdvancesFrame
    \/ TapSubmit
    \/ TapUnknown
    \/ TypeTextSubmit
    \/ TypeTextUnknown
    \/ WriteAheadCrash
    \/ RestartAfterCrash
    \/ VerifyFrozenRefused
    \/ ConfirmManualRecovery

\* Safety Invariants
NoUnverifiedInputAfterUnknown == ~unverifiedSend
VerifyRequiresFreshFrame == ~staleUnfreeze
UnknownRemainsFrozen == sessionUncertain => IsFrozen
NoTapOnInvalidatedGeometry == ~tapWithoutFrame
ReconnectPreservesBoundFreeze == ~reconnectDroppedBoundFreeze
NoSendAfterCrashWithPending == ~sendAfterCrashWithPending
NoAutoUnfreezeAcrossRestart == ~autoUnfrozeAcrossRestart

====
