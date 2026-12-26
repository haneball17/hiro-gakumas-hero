---- MODULE GakuInputFreeze ----
(***************************************************************************
 * Formal model of hiro_local_core.input_safety, GakuAutoToolsDevice, and
 * write-ahead pending action persistence (ADR-0003 M2).
 *
 * See skills/verify-dmm-input-freeze/SKILL.md for coverage and controls.
 ***************************************************************************)

EXTENDS Naturals

CONSTANT Policy
ASSUME Policy \in {
    "Manual", "LegacyPartial",
    "LegacyProvider",
    "LegacyPresent",
    "LegacyMemoryOnly",
    "LegacyNoPostAcceptObserve",
    "LegacyFrozenPostBypass",
    "LegacyBlindUnfreeze"
}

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
    autoUnfrozeAcrossRestart,    \* ghost: TRUE if restart cleared uncertainty without manual confirmation
    needFreshObs,                \* TRUE after accepted input until GrabFrame runs
    reusedFrameSend,             \* ghost: TRUE if input was sent while needFreshObs = TRUE
    frozenAuxPost,               \* ghost: TRUE if auxiliary POST (keepBottom/guard/fit) ran while frozen
    blindUnfreeze                \* ghost: TRUE if manual recovery cleared freeze without matching action_id/instance

vars == <<captureSeq,
    connected, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
    sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze,
    tapWithoutFrame, reconnectDroppedBoundFreeze,
    sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
    needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze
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
    /\ needFreshObs \in BOOLEAN
    /\ reusedFrameSend \in BOOLEAN
    /\ frozenAuxPost \in BOOLEAN
    /\ blindUnfreeze \in BOOLEAN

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
    /\ needFreshObs = FALSE
    /\ reusedFrameSend = FALSE
    /\ frozenAuxPost = FALSE
    /\ blindUnfreeze = FALSE

ConnectPartial ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = (Policy = "LegacyPartial")
    /\ boundState' = "partial"
    /\ UNCHANGED <<captureSeq, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

ConnectFull ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = TRUE
    /\ boundState' = "full"
    /\ UNCHANGED <<captureSeq, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

ReconnectSame ==
    /\ ~connected
    /\ boundState = "full"
    /\ connected' = TRUE
    /\ reconnectDroppedBoundFreeze' =
        (reconnectDroppedBoundFreeze \/ (boundState = "full" /\ sessionUncertain /\ ~("full" \in freezes) /\ persistedPending = "none"))
    /\ UNCHANGED <<captureSeq, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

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
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

CloseConn ==
    /\ connected
    /\ connected' = FALSE
    /\ cachedFrame' = NoFrame
    /\ UNCHANGED <<captureSeq, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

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
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

GrabFrame ==
    /\ connected
    /\ captureSeq' = NextSeq
    /\ cachedFrame' = Snapshot
    /\ needFreshObs' = FALSE
    /\ UNCHANGED <<connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   reusedFrameSend, frozenAuxPost, blindUnfreeze>>

GeometryInvalidated ==
    /\ connected
    /\ cachedFrame # NoFrame
    /\ cachedFrame' = NoFrame
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

GameAdvancesFrame ==
    /\ gameFrame = "f1"
    /\ gameFrame' = "f2"
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

TapSubmit ==
    /\ tapWithoutFrame' = (tapWithoutFrame \/ cachedFrame = NoFrame)
    /\ connected
    /\ ~IsFrozen
    /\ IF Policy = "LegacyNoPostAcceptObserve" THEN TRUE ELSE ~needFreshObs
    /\ cachedFrame # NoFrame
    /\ reusedFrameSend' = (reusedFrameSend \/ needFreshObs)
    /\ needFreshObs' = TRUE
    /\ cachedFrame' = IF Policy = "LegacyNoPostAcceptObserve" THEN cachedFrame ELSE NoFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze,
                   reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart,
                   frozenAuxPost, blindUnfreeze>>

TapUnknown ==
    /\ tapWithoutFrame' = (tapWithoutFrame \/ cachedFrame = NoFrame)
    /\ connected
    /\ ~IsFrozen
    /\ IF Policy = "LegacyNoPostAcceptObserve" THEN TRUE ELSE ~needFreshObs
    /\ cachedFrame # NoFrame
    /\ reusedFrameSend' = (reusedFrameSend \/ needFreshObs)
    /\ freezes' = freezes \cup {SessionKey}
    /\ persistedPending' = IF Policy = "LegacyMemoryOnly" THEN persistedPending ELSE "frozen"
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                    reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart,
                    needFreshObs, frozenAuxPost, blindUnfreeze>>

TypeTextSubmit ==
    /\ connected
    /\ ~IsFrozen
    /\ IF Policy = "LegacyNoPostAcceptObserve" THEN TRUE ELSE ~needFreshObs
    /\ reusedFrameSend' = (reusedFrameSend \/ needFreshObs)
    /\ needFreshObs' = TRUE
    /\ cachedFrame' = IF Policy = "LegacyNoPostAcceptObserve" THEN cachedFrame ELSE NoFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart,
                   frozenAuxPost, blindUnfreeze>>

TypeTextUnknown ==
    /\ connected
    /\ ~IsFrozen
    /\ IF Policy = "LegacyNoPostAcceptObserve" THEN TRUE ELSE ~needFreshObs
    /\ reusedFrameSend' = (reusedFrameSend \/ needFreshObs)
    /\ freezes' = freezes \cup {SessionKey}
    /\ persistedPending' = IF Policy = "LegacyMemoryOnly" THEN persistedPending ELSE "frozen"
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ sendAfterCrashWithPending' = (sendAfterCrashWithPending \/ (persistedPending # "none"))
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze, autoUnfrozeAcrossRestart,
                   needFreshObs, frozenAuxPost, blindUnfreeze>>

AuxWindowPost ==
    /\ connected
    /\ IF Policy = "LegacyFrozenPostBypass" THEN TRUE ELSE ~IsFrozen
    /\ frozenAuxPost' = (frozenAuxPost \/ IsFrozen)
    /\ UNCHANGED <<captureSeq, connected, boundState, cachedFrame, gameFrame, freezes, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, blindUnfreeze>>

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
                   tapWithoutFrame, reconnectDroppedBoundFreeze, sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

\* Process restart loads durable pending record; LegacyMemoryOnly drops in-memory freezes across crash!
RestartAfterCrash ==
    /\ ~connected
    /\ boundState = "full"
    /\ connected' = TRUE
    /\ IF Policy = "LegacyMemoryOnly"
          THEN /\ freezes' = {}
               /\ autoUnfrozeAcrossRestart' = (autoUnfrozeAcrossRestart \/ sessionUncertain)
          ELSE /\ freezes' = IF persistedPending # "none" THEN freezes \cup {SessionKey} ELSE freezes
               /\ UNCHANGED autoUnfrozeAcrossRestart
    /\ UNCHANGED <<captureSeq, boundState, cachedFrame, gameFrame, persistedPending, frozenPreFrame,
                   sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze, sendAfterCrashWithPending,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

VerifyFrozenRefused ==
    /\ IsFrozen
    /\ Policy \in {"Manual", "LegacyPartial", "LegacyMemoryOnly"}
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
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost, blindUnfreeze>>

ConfirmManualRecovery ==
    /\ IsFrozen
    /\ freezes' = freezes \ {SessionKey}
    /\ persistedPending' = "none"
    /\ frozenPreFrame' = NoFrame
    /\ cachedFrame' = NoFrame
    /\ needFreshObs' = TRUE
    /\ sessionUncertain' = FALSE
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, sentAtFrame, unverifiedSend,
                   staleUnfreeze, tapWithoutFrame, reconnectDroppedBoundFreeze,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   reusedFrameSend, frozenAuxPost, blindUnfreeze>>

BlindManualRecovery ==
    /\ IsFrozen
    /\ Policy = "LegacyBlindUnfreeze"
    /\ freezes' = freezes \ {SessionKey}
    /\ persistedPending' = "none"
    /\ frozenPreFrame' = NoFrame
    /\ cachedFrame' = NoFrame
    /\ sessionUncertain' = FALSE
    /\ blindUnfreeze' = TRUE
    /\ UNCHANGED <<captureSeq, connected, boundState, gameFrame, sentAtFrame, unverifiedSend,
                   staleUnfreeze, tapWithoutFrame, reconnectDroppedBoundFreeze,
                   sendAfterCrashWithPending, autoUnfrozeAcrossRestart,
                   needFreshObs, reusedFrameSend, frozenAuxPost>>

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
    \/ AuxWindowPost
    \/ WriteAheadCrash
    \/ RestartAfterCrash
    \/ VerifyFrozenRefused
    \/ ConfirmManualRecovery
    \/ BlindManualRecovery

\* Safety Invariants
ConnectedRequiresFullIdentity == connected => boundState = "full"
NoUnverifiedInputAfterUnknown == ~unverifiedSend
VerifyRequiresFreshFrame == ~staleUnfreeze
UnknownRemainsFrozen == sessionUncertain => IsFrozen
NoTapOnInvalidatedGeometry == ~tapWithoutFrame
ReconnectPreservesBoundFreeze == ~reconnectDroppedBoundFreeze
NoSendAfterCrashWithPending == ~sendAfterCrashWithPending
NoAutoUnfreezeAcrossRestart == ~autoUnfrozeAcrossRestart
RequirePostAcceptObserve == ~reusedFrameSend
ZeroPostWhileFrozen == ~frozenAuxPost
StrictManualRecovery == ~blindUnfreeze

====
