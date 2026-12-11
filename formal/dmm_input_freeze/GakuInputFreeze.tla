---- MODULE GakuInputFreeze ----
(***************************************************************************
 * Formal model of GakuAutoToolsDevice input-freeze and session-ownership
 * protocol in src/hiro/devices/gaku_autotools.py.
 *
 * Sync commit: 37d22ec5025075975d0df6250f9b10a279820b91
 ***************************************************************************)

VARIABLES
    connected,                   \* self._connected (bool)
    boundState,                  \* self._bound_identity: "none" | "partial" | "full"
    cachedFrame,                 \* self._last_frame_meta / _screen.native: "none" | "f1" | "f2"
    gameFrame,                   \* real game render frame: "f1" | "f2"
    freezes,                     \* GakuAutoToolsDevice._SESSION_FREEZES keys
    frozenPreFrame,              \* FrozenAction.pre_unity_frame / pre_frame_hash
    sessionUncertain,            \* ghost: TRUE after OUTCOME_UNKNOWN until fresh-frame verify or manual recovery
    sentAtFrame,                 \* ghost: gameFrame when the uncertain input was sent
    unverifiedSend,              \* ghost: TRUE if an input was sent while sessionUncertain = TRUE
    staleUnfreeze,               \* ghost: TRUE if verify_frozen_outcome unfroze on the same frame as send
    tapWithoutFrame,             \* ghost: TRUE if tap/swipe sent without a valid cached frame
    reconnectDroppedBoundFreeze  \* ghost: TRUE if reconnecting a bound session lost its freeze

vars == <<
    connected, boundState, cachedFrame, gameFrame, freezes, frozenPreFrame,
    sessionUncertain, sentAtFrame, unverifiedSend, staleUnfreeze,
    tapWithoutFrame, reconnectDroppedBoundFreeze
>>

SessionKeys == {"host", "partial", "full"}
FrameIds == {"none", "f1", "f2"}

\* GakuAutoToolsDevice.session_key (lines 520-523)
SessionKey ==
    IF boundState = "full" THEN "full"
    ELSE IF boundState = "partial" THEN "partial"
    ELSE "host"

\* GakuAutoToolsDevice.frozen_action / is_input_frozen (lines 534-539)
IsFrozen == SessionKey \in freezes

TypeOK ==
    /\ connected \in BOOLEAN
    /\ boundState \in {"none", "partial", "full"}
    /\ cachedFrame \in FrameIds
    /\ gameFrame \in {"f1", "f2"}
    /\ freezes \subseteq SessionKeys
    /\ frozenPreFrame \in FrameIds
    /\ sessionUncertain \in BOOLEAN
    /\ sentAtFrame \in {"f1", "f2"}
    /\ unverifiedSend \in BOOLEAN
    /\ staleUnfreeze \in BOOLEAN
    /\ tapWithoutFrame \in BOOLEAN
    /\ reconnectDroppedBoundFreeze \in BOOLEAN

Init ==
    /\ connected = FALSE
    /\ boundState = "none"
    /\ cachedFrame = "none"
    /\ gameFrame = "f1"
    /\ freezes = {}
    /\ frozenPreFrame = "none"
    /\ sessionUncertain = FALSE
    /\ sentAtFrame = "f1"
    /\ unverifiedSend = FALSE
    /\ staleUnfreeze = FALSE
    /\ tapWithoutFrame = FALSE
    /\ reconnectDroppedBoundFreeze = FALSE

\* connect() when /status has no pid and require_identity=False (lines 602-633, 676-690)
ConnectPartial ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = TRUE
    /\ boundState' = "partial"
    /\ UNCHANGED <<cachedFrame, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* connect() when /status returns pid + startTime + installDir (lines 602-633, 676-690)
ConnectFull ==
    /\ ~connected
    /\ boundState = "none"
    /\ connected' = TRUE
    /\ boundState' = "full"
    /\ UNCHANGED <<cachedFrame, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* Reconnecting the same bound session after close() preserves _SESSION_FREEZES (lines 426, 677, 692-695)
ReconnectSame ==
    /\ ~connected
    /\ boundState \in {"partial", "full"}
    /\ connected' = TRUE
    /\ reconnectDroppedBoundFreeze' =
        (reconnectDroppedBoundFreeze \/ (boundState = "full" /\ sessionUncertain /\ ~("full" \in freezes)))
    /\ UNCHANGED <<boundState, cachedFrame, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame>>

\* After CloseConn from a partial-identity session, a new instance connects with PID
\* and _migrate_session_freeze upgrades the partial freeze to the full session key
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
               (reconnectDroppedBoundFreeze \/ (sessionUncertain /\ ~("full" \in newFreezes)))
    /\ UNCHANGED <<cachedFrame, gameFrame, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame>>

\* close(): drops connection and cached frame, keeps _SESSION_FREEZES and _bound_identity (lines 692-695)
CloseConn ==
    /\ connected
    /\ connected' = FALSE
    /\ cachedFrame' = "none"
    /\ UNCHANGED <<boundState, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* fetch_status() -> _verify_and_bind_identity upgrades partial identity to full and migrates _SESSION_FREEZES
StatusUpgradeIdentity ==
    /\ connected
    /\ boundState = "partial"
    /\ boundState' = "full"
    /\ freezes' =
        IF "partial" \in freezes
           THEN (freezes \ {"partial"}) \cup {"full"}
           ELSE freezes
    /\ UNCHANGED <<connected, cachedFrame, gameFrame, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* screenshot() -> _grab_raw_bgr(update_screen=True) (lines 789-951)
GrabFrame ==
    /\ connected
    /\ cachedFrame' = gameFrame
    /\ UNCHANGED <<connected, boundState, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* _invalidate_cached_frame() on geometry/client-size/frame-source change (lines 542-547, 877-878)
GeometryInvalidated ==
    /\ connected
    /\ cachedFrame # "none"
    /\ cachedFrame' = "none"
    /\ UNCHANGED <<connected, boundState, gameFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* Game renders a new frame after an uncertain input (bounded f1 -> f2).
\* Pre-send cached-frame staleness (advancing before TapUnknown/TypeTextUnknown) is a separate
\* HTTP protocol boundary documented in skills/verify-dmm-input-freeze/SKILL.md.
GameAdvancesFrame ==
    /\ gameFrame = "f1"
    /\ sessionUncertain
    /\ gameFrame' = "f2"
    /\ UNCHANGED <<connected, boundState, cachedFrame, freezes, frozenPreFrame, sessionUncertain,
                   sentAtFrame, unverifiedSend, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* tap() / swipe() succeeds (_ensure_not_frozen + _logical_to_verified_client + _post_input SUBMITTED, lines 995-1017, 1167-1193)
TapSubmit ==
    /\ connected
    /\ ~IsFrozen
    /\ cachedFrame # "none"
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ UNCHANGED <<connected, boundState, cachedFrame, gameFrame, freezes, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* tap() / swipe() hits OUTCOME_UNKNOWN (_post_input -> _freeze_session, lines 1030-1044, 1063-1097)
TapUnknown ==
    /\ connected
    /\ ~IsFrozen
    /\ cachedFrame # "none"
    /\ freezes' = freezes \cup {SessionKey}
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ UNCHANGED <<connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze>>

\* type_text() / backspace() succeeds (checks _ensure_not_frozen, does NOT require cachedFrame, lines 1195-1210)
TypeTextSubmit ==
    /\ connected
    /\ ~IsFrozen
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ UNCHANGED <<connected, boundState, cachedFrame, gameFrame, freezes, frozenPreFrame,
                   sessionUncertain, sentAtFrame, staleUnfreeze, tapWithoutFrame,
                   reconnectDroppedBoundFreeze>>

\* type_text() / backspace() hits OUTCOME_UNKNOWN -> _freeze_session records meta (may be None, lines 1031-1041, 1195-1210)
TypeTextUnknown ==
    /\ connected
    /\ ~IsFrozen
    /\ freezes' = freezes \cup {SessionKey}
    /\ frozenPreFrame' = cachedFrame
    /\ sessionUncertain' = TRUE
    /\ sentAtFrame' = gameFrame
    /\ unverifiedSend' = (unverifiedSend \/ sessionUncertain)
    /\ UNCHANGED <<connected, boundState, cachedFrame, gameFrame, staleUnfreeze,
                   tapWithoutFrame, reconnectDroppedBoundFreeze>>

\* verify_frozen_outcome() (fail-closed when pre_unity_frame/pre_frame_hash is missing or not newer):
IsStaleInCode ==
    \/ frozenPreFrame = "none"
    \/ gameFrame = frozenPreFrame
    \/ (frozenPreFrame = "f2" /\ gameFrame = "f1")

VerifyFrozenUnfreeze ==
    /\ connected
    /\ IsFrozen
    /\ ~IsStaleInCode
    /\ freezes' = freezes \ {SessionKey}
    /\ frozenPreFrame' = "none"
    /\ cachedFrame' = gameFrame
    /\ IF gameFrame = sentAtFrame
          THEN /\ staleUnfreeze' = TRUE
               /\ UNCHANGED sessionUncertain
          ELSE /\ sessionUncertain' = FALSE
               /\ UNCHANGED staleUnfreeze
    /\ UNCHANGED <<connected, boundState, gameFrame, sentAtFrame, unverifiedSend,
                   tapWithoutFrame, reconnectDroppedBoundFreeze>>

\* confirm_manual_recovery(): pops freeze for SessionKey and invalidates cached frame (lines 1156-1159)
ConfirmManualRecovery ==
    /\ IsFrozen
    /\ freezes' = freezes \ {SessionKey}
    /\ frozenPreFrame' = "none"
    /\ cachedFrame' = "none"
    /\ sessionUncertain' = FALSE
    /\ UNCHANGED <<connected, boundState, gameFrame, sentAtFrame, unverifiedSend,
                   staleUnfreeze, tapWithoutFrame, reconnectDroppedBoundFreeze>>

Next ==
    \/ ConnectPartial
    \/ ConnectFull
    \/ ReconnectSame
    \/ ReconnectUpgradeFull
    \/ CloseConn
    \/ StatusUpgradeIdentity
    \/ GrabFrame
    \/ GeometryInvalidated
    \/ GameAdvancesFrame
    \/ TapSubmit
    \/ TapUnknown
    \/ TypeTextSubmit
    \/ TypeTextUnknown
    \/ VerifyFrozenUnfreeze
    \/ ConfirmManualRecovery

\* Safety Invariants
NoUnverifiedInputAfterUnknown == ~unverifiedSend
VerifyRequiresFreshFrame == ~staleUnfreeze
NoTapOnInvalidatedGeometry == ~tapWithoutFrame
ReconnectPreservesBoundFreeze == ~reconnectDroppedBoundFreeze

====
