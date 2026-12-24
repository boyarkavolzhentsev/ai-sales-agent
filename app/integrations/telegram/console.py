"""The Telegram operator console: turns verified updates into existing Stage 7 commands,
and Stage 14 operator-queue items into review cards. No business rule lives here.

Two modes, never both:
- private mode (no group configured): each operator works in their own private chat and
  receives every card there; a group or channel is never answered with business data;
- group mode (``TELEGRAM_OPERATOR_GROUP_ID``): one shared review group is the only review
  surface. Each card is sent once, to the group. Only actions taken in that group count
  (any other group, and every private chat, is refused); an action needs a configured
  operator's Telegram user id. Nothing but cards is written into the group: a decision
  edits its card ("APPROVED — by <operator id>", no buttons left), pickers and
  confirmations replace the card in place, and every other answer (a refusal, "Already
  approved by ...", an unauthorized press) is a callback popup seen only by the presser.
  Ordinary group messages get no response. The one exception (Stage 22c): a "full text"
  button sends that card's complete original or verified translation as messages, on request.

Stage 22c, the operator language (``texts``): English by default, unchanged. In Ukrainian every
operator-facing text is Ukrainian (technical codes in brackets), and a customer message or draft
is shown as its verified machine translation first, then the authoritative original, which is
what is approved and sent. Translations are only read and requested here (database only); the
separate ``operator-translate-tick`` makes them, and ``refresh`` edits open cards afterwards
without ever reopening a decided one.

Every update:
1. only the review chat(s) of the mode;
2. the Telegram identity (a configured user id, in a chat the mode allows) becomes a Stage
   7 credential and Stage 7 ``authorize`` must accept it; anyone else is refused ("Not
   authorized."; in group mode as a popup only);
3. a button press (callback data is attacker-controlled) is parsed strictly, the target is
   re-read from authoritative state, and the version on the button must still be current
   (else "changed"): an old card never executes against new state;
4. the Stage 7 command is built with a deterministic ``command_id`` (from the update id,
   the action and the target), so a replayed update can never execute twice: Stage 7
   returns the recorded outcome, or refuses the reused id for a different payload, which
   here means "already handled";
5. only after the command committed is Telegram answered (best effort). A failed
   acknowledgement never retries or undoes the business command.
WON, LOST and DNC are never one click: they create a durable confirmation bound to the
operator, the chat, the target and the version seen, valid for a few minutes; only the
same operator confirming it in the same chat executes the command.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.commercial.terms import term_row_id
from app.core.enums import (
    Channel,
    OutboundStatus,
    RefKind,
    ConversationStatus,
    EscalationResolution,
    LeadStatus,
    LostReason,
    ObjectionStatus,
    OutboundKind,
)
from app.core.models import EntityRef
from app.inbound.models import stable_id
from app.integrations.telegram.auth import TelegramOperatorAuthenticator, credential_for
from app.integrations.telegram.callbacks import Action, Callback, decode, encode
from app.integrations.telegram.client import TelegramApi, Update
from app.integrations.telegram.errors import TelegramCode, TelegramError
from app.integrations.telegram.i18n import EN, EN_ACTIONS, Texts
from app.integrations.telegram.rendering import clean, excerpt, fit, short
from app.translation import EMAIL_MESSAGE, OUTBOUND_MESSAGE, TranslationState, TranslationStore, TranslationView
from app.operator import (
    ApproveDraft,
    ApproveProposal,
    ApproveQualification,
    ApproveTermRequest,
    CommandCollisionError,
    CommandRejectedError,
    CreateOpportunity,
    DismissCommercialSignal,
    MarkDoNotContact,
    MarkLeadLost,
    MarkLeadWon,
    MarkProposalAccepted,
    MarkProposalDeclined,
    MarkProposalPresented,
    OperatorNotFoundError,
    OperatorService,
    OperatorUnauthorizedError,
    RejectDraft,
    RejectReason,
    RejectTermRequest,
    ResolveEscalation,
    StaleCommandError,
    SuppressCampaignMember,
    TakeOwnership,
    UpdateObjection,
)
from app.operator.models import DraftDetail, EmailText, OperatorCredential
from app.orchestration import (
    ExecutionAction,
    ExecutionOwner,
    ExecutionQueue,
    OrchestrationNotFoundError,
    SalesExecutionPlan,
    SalesOrchestrator,
)
from app.persistence import (
    Clock,
    ConcurrencyError,
    ConfirmationStatus,
    Database,
    NotificationStatus,
    OperatorConfirmation,
    OperatorNotification,
)

PROVIDER = "telegram"
VIEW_ONLY = EN["view_only"]
CONFIRMATION_TTL = timedelta(minutes=5)
NOTIFICATION_LEASE = timedelta(minutes=2)  # covers rendering a card; a submitted card is never re-leased
REJECT_REASONS = tuple(RejectReason)
LOST_REASONS = tuple(LostReason)
Buttons = tuple[tuple[tuple[str, str], ...], ...]
HELP = EN["help"]
A = ExecutionAction
# Stage 22c: how much of each text a translated card shows (Telegram's limit is 4096 characters);
# the rest is one button away. A full text is sent in parts of at most FULL_PART characters.
CUSTOMER_TRANSLATION_BUDGET, CUSTOMER_ORIGINAL_BUDGET = 600, 450
DRAFT_TRANSLATION_BUDGET, DRAFT_ORIGINAL_BUDGET = 900, 950
FULL_PART = 3800
# SHOW_FULL callbacks: which text (the callback's version field) and which form (its argument).
PART_CUSTOMER_OF_DRAFT, PART_DRAFT, PART_CUSTOMER_OF_ESCALATION = 0, 1, 2
FORM_ORIGINAL, FORM_TRANSLATION = 0, 1


class TranslationNotVerifiedError(Exception):
    """Ukrainian mode: an approval while a translation on the card is pending, failed or unverified."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Reply:
    text: str
    ack: str
    buttons: Buttons = ()
    close_card: bool = False  # the card's buttons no longer apply
    status: str | None = None  # group mode: the decision shown on the card ("APPROVED — by ...")
    back_to: str | None = None  # group mode: the lead whose card a picker can be backed out to
    restore: str | None = None  # group mode: re-show this lead's current card instead of closing it


class TelegramConsole:
    def __init__(self, *, db: Database, clock: Clock, api: TelegramApi, operators: TelegramOperatorAuthenticator,
                 authorize: Callable[[OperatorCredential], str], operator_service: OperatorService,
                 orchestrator: SalesOrchestrator, status: Callable[[], str], page_size: int = 10,
                 worker_id: str = "local-worker", lease: timedelta = NOTIFICATION_LEASE,
                 authorize_decision: Callable[[OperatorCredential], str] | None = None, bot_id: str,
                 texts: Texts | None = None, translations: TranslationStore | None = None) -> None:
        """``authorize``: Stage 7 read authorization (who may use the console at all,
        view-only operators included). ``authorize_decision``: Stage 7 decision
        authorization, required before any button acts (default: ``authorize``).
        ``bot_id``: the numeric id of the bot this console speaks as (from getMe); cards are
        tracked per bot, because a card's buttons reach only the bot that sent it.
        ``texts``: the operator language (default English). ``translations``: where machine
        translations are requested and read (database only: the console never calls a model);
        None: none are shown."""
        if not bot_id:
            raise ValueError("bot_id is required")
        self._bot_id = bot_id
        self._t = texts or Texts("en")
        self._translations = translations if self._t.translating else None
        self._db = db
        self._clock = clock
        self._api = api
        self._operators = operators
        self._authorize = authorize
        self._authorize_decision = authorize_decision or authorize
        self._ops = _Once(operator_service)
        self._orchestrator = orchestrator
        self._status = status
        self._page = page_size
        self._worker_id = worker_id
        self._lease = lease

    # ---- Updates --------------------------------------------------------------------------

    @property
    def _group(self) -> int | None:
        return self._operators.group_id

    def handle(self, update: Update) -> str:
        """The outcome code (for reporting); never raises for a domain or Telegram outcome."""
        if update.kind == "other":
            return "IGNORED_UNSUPPORTED"
        if self._group is not None:
            return self._handle_in_group_mode(update)
        if update.chat_type != "private":
            if update.kind == "callback_query" and update.callback_id:
                self._ack(update.callback_id, self._t("not_permitted_here"))
            return "IGNORED_NOT_PRIVATE"  # nothing is ever written into a group
        operator = self._operator(update)
        if operator is None:
            if update.kind == "callback_query" and update.callback_id:
                self._ack(update.callback_id, self._t("not_authorized"))
            elif update.chat_id is not None:
                self._send(update.chat_id, self._t("not_authorized"))
            return "UNAUTHORIZED"
        assert update.chat_id is not None and update.user_id is not None
        credential = credential_for(update.user_id, update.chat_id)
        if update.kind == "message":
            return self._command(update, credential)
        return self._callback(update, credential, operator)

    def _handle_in_group_mode(self, update: Update) -> str:
        """Only the configured group counts; nothing but a popup ever answers a refusal."""
        if not self._operators.is_review_chat(update.chat_id, update.chat_type):
            # A private chat, another group, or this group under a new (migrated) id: fail closed.
            if update.kind == "callback_query" and update.callback_id:
                self._ack(update.callback_id, self._t("not_permitted_here"))
            return "IGNORED_NOT_REVIEW_GROUP"
        operator = self._operator(update)
        if update.kind == "message":
            if not _command_word(update.text).startswith("/"):
                return "IGNORED_GROUP_MESSAGE"  # ordinary conversation between people: never answered
            if operator is None:
                return "UNAUTHORIZED"  # silently: no group noise
        elif operator is None:
            if update.callback_id:
                self._ack(update.callback_id, self._t("not_authorized"))
            return "UNAUTHORIZED"
        assert update.chat_id is not None and update.user_id is not None
        credential = credential_for(update.user_id, update.chat_id)
        if update.kind == "message":
            return self._command(update, credential)
        return self._callback(update, credential, operator)  # type: ignore[arg-type]

    def failed(self, update: Update) -> None:
        """Best effort, after an update could not be handled: tell an authorized operator
        (private chat only; in group mode a popup on a button press) without any detail.
        Never raises."""
        try:
            if self._group is not None:
                if (update.kind == "callback_query" and update.callback_id
                        and self._operators.is_review_chat(update.chat_id, update.chat_type) and self._operator(update)):
                    self._ack(update.callback_id, self._t("could_not_complete_popup"))
                return
            if update.chat_type != "private" or self._operator(update) is None:
                return
            assert update.chat_id is not None
            if update.kind == "callback_query" and update.callback_id:
                self._ack(update.callback_id, self._t("could_not_complete_ack"))
            self._send(update.chat_id, self._t("could_not_complete"))
        except Exception:  # noqa: BLE001 - UI only; the failure itself is already recorded
            pass

    def _operator(self, update: Update) -> str | None:
        operator = self._operators.operator_for(update.user_id, update.chat_id, update.chat_type)
        if operator is None or update.user_id is None or update.chat_id is None:
            return None
        try:
            return self._authorize(credential_for(update.user_id, update.chat_id))  # Stage 7 remains the authority
        except OperatorUnauthorizedError:
            return None

    def _may_decide(self, credential: OperatorCredential) -> bool:
        try:
            self._authorize_decision(credential)
        except OperatorUnauthorizedError:  # OperatorViewOnlyError included
            return False
        return True

    def _command(self, update: Update, credential: OperatorCredential) -> str:
        """Text commands are read-only (/start, /help, /status, /queue): any operator who may
        read, view-only operators included."""
        assert update.chat_id is not None
        word = _command_word(update.text)
        if word in ("/start", "/help"):
            role = self._t("role_operator") if self._may_decide(credential) else self._t("role_view_only")
            text = self._t("authorized_as", role=role) + self._t("help") if word == "/start" else self._t("help")
            self._send(update.chat_id, text)
        elif word == "/status":
            self._send(update.chat_id, fit(self._status()))
        elif word == "/queue":
            self._send(update.chat_id, self._queue_text())
        else:
            self._send(update.chat_id, self._t("unknown_command") + self._t("help"))
        return "COMMAND"

    def _callback(self, update: Update, credential: OperatorCredential, operator: str) -> str:
        assert update.chat_id is not None and update.callback_id is not None
        callback = decode(update.callback_data)
        if callback is None:
            self._ack(update.callback_id, self._t("unknown_action"))
            return "INVALID_CALLBACK"
        if callback.action is Action.SHOW_FULL:
            return self._show_full(update, callback, credential)  # read-only: view-only operators too
        if not self._may_decide(credential):
            # Every button starts or completes a decision (pickers and confirmations included).
            # A view-only operator sees the shared card, but nothing runs, nothing is written
            # and the card stays as it is: a popup only they see. The Stage 7 command would
            # refuse them too (OperatorViewOnlyError), so this is not the only guard.
            self._ack(update.callback_id, self._t("view_only"))
            return "VIEW_ONLY"
        try:
            reply = self._act(update, callback, credential, operator)
            outcome = "ACTION"
        except StaleCommandError:
            reply, outcome = Reply(self._t("changed"), self._t("changed_ack"), close_card=True), "STALE"
            if self._group is not None and (decided := self._decided(callback)) is not None:
                # A late click on a card another operator (or this one) already decided: say
                # who decided, change nothing, leave the already-edited card alone.
                reply, outcome = Reply(decided, decided), "ALREADY_DECIDED"
        except CommandCollisionError:
            reply, outcome = Reply(self._t("already_handled"), self._t("already_handled_ack"), close_card=True), "ALREADY_HANDLED"
            if self._group is not None and (decided := self._decided(callback)) is not None:
                reply, outcome = Reply(decided, decided), "ALREADY_DECIDED"
        except CommandRejectedError as exc:
            codes = self._t.codes(code.value for code in exc.codes)
            reply, outcome = Reply(self._t("not_allowed", codes=codes), self._t("not_allowed_ack")), "REJECTED"
        except OperatorNotFoundError:
            reply, outcome = Reply(self._t("not_found"), self._t("not_found_ack"), close_card=True), "NOT_FOUND"
        except OperatorUnauthorizedError:
            reply, outcome = Reply(self._t("not_authorized"), self._t("not_authorized_ack")), "UNAUTHORIZED"
        except TranslationNotVerifiedError as exc:
            reason = self._t.code(exc.code)
            reply, outcome = Reply(self._t("approval_needs_translation", reason=reason),
                                   self._t("translation_unverified_ack")), "TRANSLATION_UNVERIFIED"
        # Business work (if any) is committed: only now is Telegram told. Failures here are UI only.
        if self._group is not None:
            self._present_in_group(update, reply, outcome, operator, credential)
            return outcome
        self._ack(update.callback_id, reply.ack)
        if reply.close_card and update.message_id is not None:
            self._close(update.chat_id, update.message_id, reply.ack)
        self._send(update.chat_id, reply.text, reply.buttons)
        return outcome

    def _present_in_group(self, update: Update, reply: Reply, outcome: str, operator: str,
                          credential: OperatorCredential) -> None:
        """The shared card is the only thing written: edited to the decision, to a picker or
        confirmation, or back to the current card. Everything else is a popup."""
        assert update.chat_id is not None and update.callback_id is not None
        card = update.message_id
        if outcome != "ACTION" or card is None:
            self._ack(update.callback_id,
                      reply.text if outcome in ("ALREADY_DECIDED", "REJECTED", "TRANSLATION_UNVERIFIED") else reply.ack)
            # A stale or already-handled press never rewrites the shared card: it may already
            # show who decided, and a changed item gets a fresh card of its own.
            if outcome == "NOT_FOUND" and card is not None:
                self._close(update.chat_id, card, reply.ack)  # the item is gone: the card no longer applies
            return
        self._ack(update.callback_id, reply.ack)
        if reply.restore is not None:
            self._restore(update.chat_id, card, reply.restore, credential, note=reply.text)
        elif reply.buttons:
            rows = reply.buttons
            if reply.back_to is not None:
                rows = (*rows, ((self._t("btn_back"), encode(Action.BACK, reply.back_to, 0)),))
            self._mark_card(update.chat_id, card, picker=True)  # a refresh never replaces a picker
            self._edit(update.chat_id, card, reply.text, rows)
        elif reply.close_card:
            decided = self._t("decided_by", status=reply.status or reply.ack.upper(), operator=operator, text=reply.text)
            self._mark_closed(update.chat_id, card, decided)  # durable first: a later refresh never reopens it
            self._edit(update.chat_id, card, decided)
        # else: nothing on the card changes (a refusal was already shown as the popup)

    def _restore(self, chat_id: int, message_id: int, lead_id: str, credential: OperatorCredential, *, note: str) -> None:
        """Group mode: put the lead's current card (fresh state, fresh buttons) back in place."""
        try:
            text, buttons = self.card(self._orchestrator.plan(lead_id), credential)
        except (OperatorNotFoundError, OperatorUnauthorizedError, OrchestrationNotFoundError):
            self._close(chat_id, message_id, note)
            return
        self._edit(chat_id, message_id, text, buttons)
        self._mark_card(chat_id, message_id, picker=False, rendered=_rendered_hash(text, buttons))

    def _decided(self, cb: Callback | None) -> str | None:
        """For a draft that an operator already approved or rejected: who did (from the audit
        trail of the operator command that decided it), else None. Read-only."""
        if cb is None or cb.action not in (Action.APPROVE_DRAFT, Action.REJECT_DRAFT, Action.REJECT_DRAFT_REASON):
            return None
        with self._db.transaction() as uow:
            outbound = uow.outbound.get(cb.target)
            if outbound is None or outbound.status in (OutboundStatus.DRAFTED, OutboundStatus.PENDING_REVIEW, OutboundStatus.HELD):
                return None  # still undecided (or not a draft): not a late click
            events = uow.audit.list_for_subject(EntityRef(kind=RefKind.OUTBOUND_MESSAGE, id=cb.target))
        decisions = [e for e in events if e.event_type in _DECISIONS]
        if not decisions:
            return None
        last = max(decisions, key=lambda e: (e.occurred_at, e.event_id))
        return self._t("already_decided", decision=self._t(_DECISIONS[last.event_type]), actor=last.actor.id)

    # ---- Actions ------------------------------------------------------------------------------------

    def _act(self, update: Update, cb: Callback, credential: OperatorCredential, operator: str) -> Reply:
        command_id = stable_id("tg", str(update.update_id), cb.action.value, cb.target)
        correlation = f"telegram-{update.update_id}"
        ids = {"command_id": command_id, "correlation_id": correlation}
        ops, act = self._ops, cb.action
        if act not in (Action.CONFIRM, Action.CANCEL) and self._recorded(command_id):
            raise CommandCollisionError(command_id)  # this very update already ran (a replay after a crash)
        if act in (Action.APPROVE_DRAFT, Action.REJECT_DRAFT, Action.REJECT_DRAFT_REASON):
            draft = ops.get_draft(credential, cb.target)
            self._same(draft.version, cb.version)
            if act is Action.REJECT_DRAFT:
                rows = tuple((((self._t.choice(reason.value), encode(Action.REJECT_DRAFT_REASON, cb.target, cb.version, i)),)
                              for i, reason in enumerate(REJECT_REASONS)))
                return Reply(self._t("why_reject"), self._t("choose_reason"), rows,
                             back_to=draft.lead.lead_id if draft.lead is not None else None)
            if act is Action.APPROVE_DRAFT:
                if draft.lead is None:
                    raise OperatorNotFoundError("lead")
                # Ukrainian mode: never approve what the operator could not read in a verified translation,
                # whichever button or callback asked (an old card, a forged press). Rejecting stays possible.
                unverified = self._unverified(draft)
                if unverified is not None:
                    raise TranslationNotVerifiedError(unverified)
                ops.approve_draft(credential, ApproveDraft(**ids, outbound_id=cb.target, draft_id=draft.draft_id,
                                                           content_hash=draft.content_hash, expected_outbound_version=draft.version,
                                                           expected_lead_version=draft.lead.version))
                return Reply(self._t("draft_approved"), self._t("approved_ack"), close_card=True,
                             status=self._t("status_approved"))
            reason = _pick(REJECT_REASONS, cb.argument)
            ops.reject_draft(credential, RejectDraft(**ids, outbound_id=cb.target, draft_id=draft.draft_id,
                                                     expected_outbound_version=draft.version, reason=reason))
            return Reply(self._t("draft_rejected", reason=self._t.code(reason.value)), self._t("rejected_ack"), close_card=True,
                         status=self._t("status_rejected"))
        if act in (Action.RESOLVE_NO_ACTION, Action.RESOLVE_REPLIED):
            escalation = ops.get_escalation(credential, cb.target)
            self._same(escalation.version, cb.version)
            disposition = EscalationResolution.NO_ACTION if act is Action.RESOLVE_NO_ACTION else EscalationResolution.OPERATOR_REPLIED
            ops.resolve_escalation(credential, ResolveEscalation(**ids, escalation_id=cb.target, expected_escalation_version=escalation.version,
                                                                 disposition=disposition, note="Resolved by the operator in Telegram."))
            return Reply(self._t("escalation_resolved", disposition=self._t.code(disposition.value)), self._t("resolved_ack"),
                         close_card=True)
        if act is Action.TAKE_OWNERSHIP:
            lead = ops.get_lead(credential, cb.target)
            self._same(lead.version, cb.version)
            ops.take_ownership(credential, TakeOwnership(**ids, lead_id=cb.target, expected_lead_version=lead.version))
            return Reply(self._t("owned"), self._t("owned_ack"), close_card=True)
        if act in (Action.APPROVE_QUALIFICATION, Action.CREATE_OPPORTUNITY):
            view = ops.get_lead_pipeline(credential, cb.target)
            if act is Action.APPROVE_QUALIFICATION:
                if view.qualification_version is None:
                    raise OperatorNotFoundError("qualification")
                self._same(view.qualification_version, cb.version)
                ops.approve_qualification(credential, ApproveQualification(
                    **ids, lead_id=cb.target, expected_lead_version=view.lead_version,
                    expected_qualification_version=view.qualification_version))
                return Reply(self._t("qualification_approved"), self._t("approved_ack"), close_card=True)
            self._same(view.lead_version, cb.version)
            ops.create_opportunity(credential, CreateOpportunity(**ids, lead_id=cb.target, expected_lead_version=view.lead_version))
            return Reply(self._t("opportunity_created"), self._t("created_ack"), close_card=True)
        if act in (Action.APPROVE_PROPOSAL, Action.MARK_PRESENTED, Action.CONFIRM_ACCEPTANCE, Action.MARK_DECLINED):
            version = self._version("proposal_revisions", cb.target)
            self._same(version, cb.version)
            common = {**ids, "revision_id": cb.target, "expected_revision_version": version}
            if act is Action.APPROVE_PROPOSAL:
                ops.approve_proposal(credential, ApproveProposal(**common))
                return Reply(self._t("proposal_approved"), self._t("approved_ack"), close_card=True)
            if act is Action.MARK_PRESENTED:
                ops.mark_proposal_presented(credential, MarkProposalPresented(**common))
                return Reply(self._t("proposal_presented"), self._t("presented_ack"), close_card=True)
            if act is Action.CONFIRM_ACCEPTANCE:
                ops.mark_proposal_accepted(credential, MarkProposalAccepted(**common))
                return Reply(self._t("acceptance_confirmed"), self._t("confirmed_ack"), close_card=True)
            ops.mark_proposal_declined(credential, MarkProposalDeclined(**common))
            return Reply(self._t("proposal_declined"), self._t("declined_ack"), close_card=True)
        if act in (Action.APPROVE_TERM, Action.REJECT_TERM):
            with self._db.transaction() as uow:
                request = uow.term_requests.get(cb.target)
                term = (uow.commercial_terms.get(term_row_id(request.opportunity_id, request.term_type, request.term_key))
                        if request is not None else None)
            if request is None:
                raise OperatorNotFoundError("term request")
            self._same(request.version, cb.version)
            if act is Action.APPROVE_TERM:
                ops.approve_term_request(credential, ApproveTermRequest(**ids, request_id=cb.target, expected_request_version=request.version,
                                                                        expected_term_version=term.version if term else None))
                return Reply(self._t("term_approved"), self._t("approved_ack"), close_card=True)
            ops.reject_term_request(credential, RejectTermRequest(**ids, request_id=cb.target, expected_request_version=request.version,
                                                                  reason="Rejected by the operator in Telegram."))
            return Reply(self._t("term_rejected"), self._t("rejected_ack"), close_card=True)
        if act is Action.ACKNOWLEDGE_OBJECTION:
            version = self._version("objections", cb.target)
            self._same(version, cb.version)
            ops.update_objection(credential, UpdateObjection(**ids, objection_id=cb.target, expected_objection_version=version,
                                                             status=ObjectionStatus.ACKNOWLEDGED))
            return Reply(self._t("objection_acknowledged"), self._t("acknowledged_ack"), close_card=True)
        if act is Action.DISMISS_SIGNAL:
            version = self._version("commercial_signals", cb.target)
            self._same(version, cb.version)
            ops.dismiss_commercial_signal(credential, DismissCommercialSignal(**ids, signal_id=cb.target,
                                                                              expected_signal_version=version))
            return Reply(self._t("signal_dismissed"), self._t("dismissed_ack"), close_card=True)
        if act in (Action.WON, Action.LOST, Action.LOST_REASON, Action.DNC):
            lead = ops.get_lead(credential, cb.target)
            self._same(lead.version, cb.version)
            if act is Action.LOST:
                rows = tuple((((self._t.choice(reason.value), encode(Action.LOST_REASON, cb.target, cb.version, i)),)
                              for i, reason in enumerate(LOST_REASONS)))
                return Reply(self._t("why_lost"), self._t("choose_reason"), rows, back_to=cb.target)
            argument = _pick(LOST_REASONS, cb.argument).value if act is Action.LOST_REASON else None
            terminal = {Action.WON: "WON", Action.LOST_REASON: "LOST", Action.DNC: "DNC"}[act]
            token = self._confirmation(update, operator, terminal, cb.target, lead.version, argument)
            what = {"WON": self._t("confirm_won"), "LOST": self._t("confirm_lost", reason=self._t.code(argument or "")),
                    "DNC": self._t("confirm_dnc")}[terminal]
            return Reply(self._t("please_confirm", what=what), self._t("confirm_ack"),
                         (((self._t("btn_confirm"), encode(Action.CONFIRM, token)),
                           (self._t("btn_cancel"), encode(Action.CANCEL, token))),))
        if act in (Action.CONFIRM, Action.CANCEL):
            return self._confirm(update, cb, credential, operator)
        if act is Action.BACK and self._group is not None:
            self._ops.get_lead(credential, cb.target)  # authorizes, and the lead must exist
            return Reply(self._t("card_closed_back"), self._t("back_ack"), restore=cb.target)
        raise OperatorNotFoundError("action")

    def _recorded(self, command_id: str) -> bool:
        """Stage 7 recorded this deterministic command id: its outcome is committed."""
        with self._db.transaction() as uow:
            return uow.idempotency.exists(f"operator:command:{command_id}")

    @staticmethod
    def _same(current: int, seen: int | None) -> None:
        if seen is None or current != seen:
            raise StaleCommandError(())

    def _version(self, table: str, entity_id: str) -> int:
        with self._db.transaction() as uow:
            found = getattr(uow, table).get(entity_id)
        if found is None:
            raise OperatorNotFoundError(table)
        return int(found.version)

    # ---- Confirmations ------------------------------------------------------------------------------------

    def _confirmation(self, update: Update, operator: str, action: str, target: str, version: int, argument: str | None) -> str:
        token = hashlib.sha256(f"{update.update_id}|{action}|{target}|{argument}".encode()).hexdigest()[:16]
        now = self._clock.now()
        assert update.chat_id is not None
        with self._db.transaction() as uow:
            if uow.operator_channel.get_confirmation(token) is None:  # a replayed update reuses its token
                uow.operator_channel.add_confirmation(OperatorConfirmation(
                    confirmation_id=token, provider=PROVIDER, operator_id=operator, chat_id=update.chat_id, action=action,
                    target_id=target, target_version=version, argument=argument, created_at=now,
                    expires_at=now + CONFIRMATION_TTL))
        return token

    def _confirm(self, update: Update, cb: Callback, credential: OperatorCredential, operator: str) -> Reply:
        now = self._clock.now()
        with self._db.transaction() as uow:
            pending = uow.operator_channel.get_confirmation(cb.target)
        if pending is None or pending.operator_id != operator or pending.chat_id != update.chat_id:
            return Reply(self._t("confirmation_not_yours"), self._t("not_permitted_ack"))
        command_id = stable_id("tgc", pending.confirmation_id)
        if pending.status is not ConfirmationStatus.PENDING or self._recorded(command_id):
            self._finish(pending, ConfirmationStatus.USED, now)  # no-op unless the crash fell between the two
            if self._group is not None:
                raise CommandCollisionError(command_id)  # a popup: the shared card already shows the outcome
            return Reply(self._t("already_handled"), self._t("already_handled_ack"), close_card=True)
        if cb.action is Action.CANCEL:
            self._finish(pending, ConfirmationStatus.CANCELLED, now)
            return Reply(self._t("cancelled"), self._t("cancelled_ack"), close_card=True, restore=pending.target_id)
        if pending.expires_at <= now:
            self._finish(pending, ConfirmationStatus.CANCELLED, now)
            return Reply(self._t("expired"), self._t("expired_ack"), close_card=True, restore=pending.target_id)
        lead = self._ops.get_lead(credential, pending.target_id)
        if lead.version != pending.target_version:  # the lead changed after the operator decided
            self._finish(pending, ConfirmationStatus.CANCELLED, now)
            raise StaleCommandError(())
        ids = {"command_id": command_id, "correlation_id": f"telegram-{update.update_id}"}
        try:
            self._terminal(pending, ids, credential)
        except (CommandRejectedError, StaleCommandError):
            self._finish(pending, ConfirmationStatus.CANCELLED, now)  # refused: never reusable later
            raise
        self._finish(pending, ConfirmationStatus.USED, now)
        done = {"WON": self._t("done_won"), "LOST": self._t("done_lost", reason=self._t.code(pending.argument or "")),
                "DNC": self._t("done_dnc")}[pending.action]
        status = {"WON": "status_won", "LOST": "status_lost", "DNC": "status_dnc"}[pending.action]
        return Reply(done, self._t("done_ack"), close_card=True, status=self._t(status))

    def _terminal(self, pending: OperatorConfirmation, ids: dict[str, str], credential: OperatorCredential) -> None:
        lead_id, version = pending.target_id, pending.target_version
        with self._db.transaction() as uow:
            opportunity = uow.opportunities.get_active_for_lead(lead_id)
            conversations = [c for c in uow.conversations.list_by_lead(lead_id) if c.status is not ConversationStatus.DO_NOT_CONTACT]
            member = uow.campaign_members.get_by_lead(lead_id)
        if pending.action == "WON":
            if opportunity is None:
                raise CommandRejectedError(())
            self._ops.mark_lead_won(credential, MarkLeadWon(**ids, lead_id=lead_id, expected_lead_version=version,
                                                            opportunity_id=opportunity.opportunity_id,
                                                            expected_opportunity_version=opportunity.version))
        elif pending.action == "LOST":
            self._ops.mark_lead_lost(credential, MarkLeadLost(**ids, lead_id=lead_id, expected_lead_version=version,
                                                              expected_opportunity_version=opportunity.version if opportunity else None,
                                                              reason=LostReason(pending.argument)))
        else:  # DNC: through the conversation (Stage 9) or, before any reply, the campaign membership
            live = max(conversations, key=lambda c: (c.last_activity_at, c.conversation_id), default=None)
            if live is not None:
                self._ops.mark_do_not_contact(credential, MarkDoNotContact(
                    **ids, conversation_id=live.conversation_id, expected_conversation_version=live.version,
                    note="Do not contact (operator, Telegram)."))
            elif member is not None:
                self._ops.suppress_campaign_member(credential, SuppressCampaignMember(
                    **ids, member_id=member.member_id, expected_member_version=member.version,
                    note="Do not contact (operator, Telegram)."))
            else:
                raise CommandRejectedError(())

    def _finish(self, pending: OperatorConfirmation, status: ConfirmationStatus, now: datetime) -> None:
        with self._db.transaction() as uow:
            current = uow.operator_channel.get_confirmation(pending.confirmation_id)
            if current is None or current.status is not ConfirmationStatus.PENDING:
                return
            uow.operator_channel.update_confirmation(OperatorConfirmation.model_validate(current.model_dump() | {
                "status": status, "used_at": now if status is ConfirmationStatus.USED else None,
                "version": current.version + 1}), current.version)

    # ---- Notifications -------------------------------------------------------------------------------------

    def operator_plans(self, limit: int) -> list[SalesExecutionPlan]:
        """Stage 14's operator queue (its own order), plus recovery that cannot run by itself."""
        plans = list(self._orchestrator.queue(ExecutionQueue.OPERATOR, limit=limit))
        stuck = [p for p in self._orchestrator.queue(ExecutionQueue.RECOVERY, limit=limit) if not p.executable]
        return (plans + stuck)[:limit]

    def notify(self, limit: int) -> tuple[int, int, str | None]:
        """Send at most ``limit`` new cards (each card once per bot, operator chat and plan
        version; see ``_delivery_key``). Returns (sent, not sent, stop reason).

        Delivery is claimed durably, so concurrent passes never both send one card:
        1. claim (CAS, IMMEDIATE transaction): create the row as CLAIMED, or re-claim a
           FAILED one or a CLAIMED one whose lease expired; anything else is skipped;
        2. CLAIMED -> SUBMITTING with the claim token, committed before ``sendMessage``
           (a lost race or a re-claimed lease ends here, nothing sent);
        3. SUBMITTING -> SENT / FAILED (Telegram refused, or never reached) / UNKNOWN (the
           request may have been delivered). UNKNOWN and an abandoned SUBMITTING are never
           resent automatically: no duplicate card; the operator still has /queue."""
        sent = failed = 0
        plans = self.operator_plans(limit)
        for chat_id in self._operators.destinations():  # group mode: the group alone, so one card per plan
            credential = self._card_reader(chat_id)
            for plan in plans:
                if sent + failed >= limit:
                    return sent, failed, None
                key = self._delivery_key((str(chat_id), plan.lead_id, plan.action.value, plan.fingerprint))
                if key is None:
                    continue  # recorded before delivery was bot-specific, owner unknown: never sent again by guess
                claim = self._claim(key, chat_id, plan)
                if claim is None:
                    continue  # sent, in flight elsewhere, or uncertain
                try:
                    text, buttons = self.card(plan, credential)
                except (OperatorNotFoundError, OperatorUnauthorizedError):
                    self._settle(key, claim, NotificationStatus.FAILED, error="ITEM_CHANGED", phase=NotificationStatus.CLAIMED)
                    continue  # changed meanwhile; the next plan will say so
                if not self._settle(key, claim, NotificationStatus.SUBMITTING, phase=NotificationStatus.CLAIMED):
                    continue  # the lease was lost to another worker: it owns delivery now
                try:
                    message = self._api.send_message(chat_id, text, buttons=buttons)
                except TelegramError as exc:
                    failed += 1
                    outcome = NotificationStatus.UNKNOWN if exc.uncertain else NotificationStatus.FAILED
                    self._settle(key, claim, outcome, error=exc.code.value)
                    if exc.code is TelegramCode.RATE_LIMITED:
                        return sent, failed, "RATE_LIMITED"  # no busy loop: the next pass continues
                    continue
                sent += 1
                self._settle(key, claim, NotificationStatus.SENT, message_id=message.message_id,
                             rendered=_rendered_hash(text, buttons))
        return sent, failed, None

    def _card_reader(self, chat_id: int) -> OperatorCredential:
        """Whose read access renders a card for this destination: the chat's own operator
        (private mode) or, for the shared group, a configured operator acting in it. Cards
        are read-only; every button press is authorized again as whoever pressed it."""
        if self._group is None:
            return credential_for(chat_id, chat_id)
        return credential_for(min(self._operators.configured()), chat_id)

    def _delivery_key(self, card: tuple[str, str, str, str]) -> str | None:
        """The record that tracks this bot's delivery of one card (chat, lead, action, plan
        version), or None when the card must not be sent.

        Each bot has its own record (a card's buttons reach only the bot that sent it), so
        every bot sends a card at most once and switching back to a bot never repeats one.
        A record from before delivery was bot-specific (no ``bot_id``) decides by its
        explicit attribution only, never by guessing:
        - unattributed: the owner is unknown, so no bot sends the card (no duplicate, and an
          UNKNOWN delivery is never retried on a guess);
        - attributed to this bot: it is this bot's record (sent stays sent, UNKNOWN is never
          retried, FAILED is retried as before);
        - attributed to another bot: this bot delivers its own card under its own record.
        The legacy record is never changed here. Attribution never changes once made, and
        no new legacy record is ever written, so this read needs no lock."""
        key = stable_id("tn", PROVIDER, "bot", self._bot_id, *card)
        legacy = stable_id("tn", PROVIDER, *card)
        with self._db.transaction() as uow:
            if uow.operator_channel.get_notification(key) is not None:
                return key
            old = uow.operator_channel.get_notification(legacy)
        if old is None:
            return key
        if old.bot_id is None:
            return None
        return legacy if old.bot_id == self._bot_id else key

    def _claim(self, key: str, chat_id: int, plan: SalesExecutionPlan) -> str | None:
        """The claim token if this worker now owns delivery of the card, else None."""
        now = self._clock.now()
        lease = now + self._lease
        with self._db.transaction() as uow:
            current = uow.operator_channel.get_notification(key)
            if current is None:
                token = stable_id("nc", key, "1")
                uow.operator_channel.add_notification(OperatorNotification(
                    notification_id=key, provider=PROVIDER, bot_id=self._bot_id, chat_id=chat_id, subject_id=plan.lead_id,
                    action=plan.action.value, plan_fingerprint=plan.fingerprint, status=NotificationStatus.CLAIMED,
                    claim_token=token, claimed_by=self._worker_id, lease_expires_at=lease, created_at=now, updated_at=now))
                return token
            expired = current.status is NotificationStatus.CLAIMED and current.lease_expires_at is not None                 and current.lease_expires_at <= now
            if current.status is not NotificationStatus.FAILED and not expired:
                return None
            token = stable_id("nc", key, str(current.claim_count + 1))
            uow.operator_channel.update_notification(OperatorNotification.model_validate(current.model_dump() | {
                "status": NotificationStatus.CLAIMED, "claim_token": token, "claimed_by": self._worker_id,
                "claim_count": current.claim_count + 1, "lease_expires_at": lease,
                "updated_at": max(now, current.updated_at), "version": current.version + 1}), current.version)
            return token

    def _settle(self, key: str, token: str, status: NotificationStatus, *, phase: NotificationStatus = NotificationStatus.SUBMITTING,
                error: str | None = None, message_id: int | None = None, rendered: str | None = None) -> bool:
        """Move the card from ``phase`` to ``status`` only for the current claim holder."""
        now = self._clock.now()
        with self._db.transaction() as uow:
            current = uow.operator_channel.get_notification(key)
            if current is None or current.claim_token != token or current.status is not phase:
                return False  # a stale claim never moves the card
            uow.operator_channel.update_notification(OperatorNotification.model_validate(current.model_dump() | {
                "status": status, "lease_expires_at": None, "provider_message_id": message_id,
                "last_error_code": error, "rendered_hash": rendered if status is NotificationStatus.SENT else None,
                "updated_at": max(now, current.updated_at), "version": current.version + 1}),
                current.version)
        return True

    def card(self, plan: SalesExecutionPlan, credential: OperatorCredential) -> tuple[str, Buttons]:
        """A plain-text card and only the buttons the current plan allows."""
        t = self._t
        lead = self._ops.get_lead(credential, plan.lead_id)
        lines = [t.action(plan.action.value),
                 t("lead_line", lead=short(plan.lead_id), stage=t.code(lead.stage.value), status=t.code(lead.status.value))]
        if lead.contact_email:
            lines.append(t("contact", email=lead.contact_email))
        elif lead.contact_email is None and plan.action in (A.REVIEW_REPLY_DRAFT, A.ESCALATION_REVIEW):
            lines.append(t("contact_visitor"))
        if plan.reasons:
            lines.append(t("why") + t.codes(plan.reasons))
        if plan.blockers:
            lines.append(t("blocking") + t.codes(b.value for b in plan.blockers))
        rows: list[tuple[tuple[str, str], ...]] = []
        action, refs = plan.action, plan.refs
        if action in (A.REVIEW_REPLY_DRAFT, A.REVIEW_CAMPAIGN_DRAFT) and refs.outbound_ids:
            draft = self._ops.get_draft(credential, refs.outbound_ids[0])
            website = draft.customer is not None and draft.customer.channel is Channel.WEBSITE
            verified = True
            full: list[tuple[str, str]] = []
            if draft.customer is not None:
                lines.append(t("channel", channel=t.code(draft.customer.channel.value)))
                lines += _visitor_lines(draft.customer, t)
                if self._translations is None:
                    lines += ["", t("customer_wrote"), excerpt(draft.customer.body_text, 800)]
                else:
                    language = draft.generated_classification.language if draft.generated_classification else None
                    shown, ok, more = self._customer_section(draft.customer.message_id, language)
                    lines += shown
                    verified = verified and ok
                    full += self._full_buttons(more, draft.outbound_id, PART_CUSTOMER_OF_DRAFT,
                                               "btn_full_customer_original", "btn_full_customer_translation")
            kind = t.kind(draft.kind.value)
            heading = (t("draft_heading_website", kind=kind) if website
                       else t("draft_heading", kind=kind, subject=excerpt(draft.generated_draft.subject, 150)))
            if self._translations is None:
                lines += ["", heading, excerpt(draft.generated_draft.body, 1500)]
            else:
                language = draft.generated_classification.language if draft.generated_classification else None
                shown, ok, more = self._draft_section(draft.outbound_id, draft.generated_draft.body, language)
                lines += ["", heading, *shown]
                verified = verified and ok
                full += self._full_buttons(more, draft.outbound_id, PART_DRAFT, "btn_full_draft_original",
                                           "btn_full_draft_translation")
            if action is A.REVIEW_REPLY_DRAFT and not draft.evidence:
                # Generated text that cites no approved knowledge: only the reviewer can catch an
                # unsupported capability claim the deterministic checks cannot recognize.
                lines.append(t("no_evidence_note"))
            if draft.blockers:
                lines.append(t("approval_blocked") + t.codes(b.value for b in draft.blockers))
            # The approval is always of the original, and in Ukrainian mode only once every translation on the
            # card is verified (the action handler enforces it too); rejecting is always possible.
            unverified = self._unverified(draft) if self._translations is not None else None
            reject = (t("btn_reject"), encode(Action.REJECT_DRAFT, draft.outbound_id, draft.version))
            if unverified is None and verified:
                rows.append(((t("btn_approve"), encode(Action.APPROVE_DRAFT, draft.outbound_id, draft.version)), reject))
            else:
                lines.append(t("approval_blocked_translation", reason=t.code(unverified or "TRANSLATION_PENDING")))
                rows.append((reject,))
            rows += [tuple(full[i:i + 2]) for i in range(0, len(full), 2)]
        elif action is A.ESCALATION_REVIEW and refs.escalation_ids:
            escalation = self._ops.get_escalation(credential, refs.escalation_ids[0])
            lines.append(t("reasons") + t.codes(r.value for r in escalation.reasons))
            if escalation.detail and self._t.translating:
                lines.append(t("detail", detail=excerpt(t.detail(escalation.detail), 300)))
            full = []
            if escalation.customer is not None:
                lines.append(t("channel", channel=t.code(escalation.customer.channel.value)))
                lines += _visitor_lines(escalation.customer, t)
                if self._translations is None:
                    lines += ["", t("customer_wrote"), excerpt(escalation.customer.body_text, 800)]
                else:
                    language = escalation.generated_classification.language if escalation.generated_classification else None
                    shown, _, more = self._customer_section(escalation.customer.message_id, language)
                    lines += shown
                    full = self._full_buttons(more, escalation.escalation_id, PART_CUSTOMER_OF_ESCALATION,
                                              "btn_full_customer_original", "btn_full_customer_translation")
            row = [(t("btn_resolve_no_action"), encode(Action.RESOLVE_NO_ACTION, escalation.escalation_id, escalation.version)),
                   (t("btn_resolve_replied"), encode(Action.RESOLVE_REPLIED, escalation.escalation_id, escalation.version))]
            rows.append(tuple(row))
            if lead.status is not LeadStatus.OPERATOR_OWNED:
                rows.append(((t("btn_take_ownership"), encode(Action.TAKE_OWNERSHIP, lead.lead_id, lead.version)),))
            if full:
                rows.append(tuple(full))
        elif action is A.ESCALATION_REVIEW and lead.status is not LeadStatus.OPERATOR_OWNED:
            rows.append(((t("btn_take_ownership"), encode(Action.TAKE_OWNERSHIP, lead.lead_id, lead.version)),))
        elif action is A.REVIEW_QUALIFICATION and not refs.conflict_ids:
            view = self._ops.get_lead_pipeline(credential, plan.lead_id)
            if view.qualification_version is not None:
                missing = [g.field for g in view.gaps if g.reason == "MISSING_REQUIRED"]
                lines.append(t("still_missing") + ", ".join(missing) if missing else t("all_known"))
                rows.append(((t("btn_approve_qualification"), encode(Action.APPROVE_QUALIFICATION, plan.lead_id, view.qualification_version)),))
        elif action is A.CREATE_OPPORTUNITY:
            rows.append(((t("btn_create_opportunity"), encode(Action.CREATE_OPPORTUNITY, plan.lead_id, lead.version)),))
        elif refs.revision_id and action in (A.REVIEW_PROPOSAL, A.PRESENT_PROPOSAL, A.CONFIRM_ACCEPTANCE, A.DECIDE_LOSS):
            version = self._version("proposal_revisions", refs.revision_id)
            button = {A.REVIEW_PROPOSAL: ("btn_approve_proposal", Action.APPROVE_PROPOSAL),
                      A.PRESENT_PROPOSAL: ("btn_mark_presented", Action.MARK_PRESENTED),
                      A.CONFIRM_ACCEPTANCE: ("btn_confirm_acceptance", Action.CONFIRM_ACCEPTANCE),
                      A.DECIDE_LOSS: ("btn_proposal_declined", Action.MARK_DECLINED)}[action]
            rows.append(((t(button[0]), encode(button[1], refs.revision_id, version)),))
        elif action is A.REVIEW_TERM_REQUEST and refs.request_ids:
            version = self._version("term_requests", refs.request_ids[0])
            rows.append(((t("btn_approve_term"), encode(Action.APPROVE_TERM, refs.request_ids[0], version)),
                         (t("btn_reject_term"), encode(Action.REJECT_TERM, refs.request_ids[0], version))))
        elif action is A.HANDLE_OBJECTION and refs.objection_ids:
            version = self._version("objections", refs.objection_ids[0])
            rows.append(((t("btn_acknowledge_objection"), encode(Action.ACKNOWLEDGE_OBJECTION, refs.objection_ids[0], version)),))
        if action in (A.CONFIRM_ACCEPTANCE, A.DECIDE_LOSS) and refs.signal_ids:
            version = self._version("commercial_signals", refs.signal_ids[0])
            rows.append(((t("btn_dismiss_signal"), encode(Action.DISMISS_SIGNAL, refs.signal_ids[0], version)),))
        terminal: list[tuple[str, str]] = []
        if action is A.MARK_WON:
            terminal.append((t("btn_won"), encode(Action.WON, lead.lead_id, lead.version)))
        if plan.owner is ExecutionOwner.OPERATOR:
            terminal.append((t("btn_lost"), encode(Action.LOST, lead.lead_id, lead.version)))
        terminal.append((t("btn_dnc"), encode(Action.DNC, lead.lead_id, lead.version)))
        rows.append(tuple(terminal))
        return fit("\n".join(lines)), tuple(rows)

    # ---- Translations (Stage 22c: display only) ------------------------------------------------------------

    def _source_text(self, kind: str, source_id: str) -> str | None:
        """The exact stored text a translation is of (a customer message's or a draft's body)."""
        with self._db.transaction() as uow:
            if kind == EMAIL_MESSAGE:
                message = uow.messages.get(source_id)
                return message.body_text if message is not None else None
            outbound = uow.outbound.get(source_id)
            return outbound.body_final if outbound is not None else None

    def _translation(self, kind: str, source_id: str, text: str, language: str | None) -> TranslationView:
        assert self._translations is not None
        return self._translations.request(kind, source_id, text, language)

    def _status_lines(self, view: TranslationView) -> list[str]:
        if view.state is TranslationState.PENDING:
            return [self._t("tr_pending")]
        return [self._t("tr_failed", reason=self._t.translation_failure(view.code or "FAILED"))]

    def _customer_section(self, message_id: str, language: str | None) -> tuple[list[str], bool, tuple[bool, bool]]:
        """The customer's message on a translated card: the verified translation first, then the
        original (or, without a verified translation, a clear status and the original). Returns the
        lines, whether a verified translation (or none needed) is shown, and which texts were cut."""
        text = self._source_text(EMAIL_MESSAGE, message_id) or ""
        view = self._translation(EMAIL_MESSAGE, message_id, text, language)
        if view.state is TranslationState.NOT_NEEDED:
            shown = _cut(text, CUSTOMER_TRANSLATION_BUDGET + CUSTOMER_ORIGINAL_BUDGET)
            return ["", self._t("tr_customer_same_language"), shown], True, (shown != clean(text).strip(), False)
        original = _cut(text, CUSTOMER_ORIGINAL_BUDGET if view.state is TranslationState.READY else
                        CUSTOMER_TRANSLATION_BUDGET + CUSTOMER_ORIGINAL_BUDGET)
        cut_original = original != clean(text).strip()
        if view.state is TranslationState.READY and view.text is not None:
            translated = _cut(view.text, CUSTOMER_TRANSLATION_BUDGET)
            return (["", self._t("tr_customer_heading"), translated, "", self._t("tr_customer_original"), original], True,
                    (cut_original, translated != clean(view.text).strip()))
        return ["", *self._status_lines(view), self._t("tr_customer_original"), original], False, (cut_original, False)

    def _draft_section(self, outbound_id: str, body: str, language: str | None) -> tuple[list[str], bool, tuple[bool, bool]]:
        """The draft on a translated card: an exactly matching approved follow-up template in the
        operator's language, else the verified machine translation, else a clear status; then always
        the original, which is exactly what is sent."""
        original = _cut(body, DRAFT_ORIGINAL_BUDGET)
        cut_original = original != clean(body).strip()
        template = self._template(body)
        if template is not None:
            return [self._t("tr_draft_template"), template, "", self._t("tr_draft_original"), original], True, (cut_original, False)
        text = self._source_text(OUTBOUND_MESSAGE, outbound_id) or body
        view = self._translation(OUTBOUND_MESSAGE, outbound_id, text, language)
        if view.state is TranslationState.NOT_NEEDED:
            shown = _cut(body, DRAFT_TRANSLATION_BUDGET + DRAFT_ORIGINAL_BUDGET)
            return [shown], True, (shown != clean(body).strip(), False)
        if view.state is TranslationState.READY and view.text is not None:
            translated = _cut(view.text, DRAFT_TRANSLATION_BUDGET)
            return ([self._t("tr_draft_translation"), translated, "", self._t("tr_draft_original"), original], True,
                    (cut_original, translated != clean(view.text).strip()))
        return [*self._status_lines(view), self._t("tr_draft_original"), original], False, (cut_original, False)

    def _template(self, body: str) -> str | None:
        """The approved follow-up template in the operator's language, when ``body`` exactly is one."""
        return self._translations.approved_template(body) if self._translations is not None else None

    def _unverified(self, draft: DraftDetail) -> str | None:
        """Why approving ``draft`` must wait (Ukrainian mode), or None: the customer's message and the draft
        must each need no translation, match an approved template, or have a verified translation."""
        if self._translations is None:
            return None
        language = draft.generated_classification.language if draft.generated_classification else None
        views = []
        if draft.customer is not None:
            text = self._source_text(EMAIL_MESSAGE, draft.customer.message_id) or ""
            views.append(self._translation(EMAIL_MESSAGE, draft.customer.message_id, text, language))
        if self._template(draft.generated_draft.body) is None:
            text = self._source_text(OUTBOUND_MESSAGE, draft.outbound_id) or draft.generated_draft.body
            views.append(self._translation(OUTBOUND_MESSAGE, draft.outbound_id, text, language))
        if any(v.state is TranslationState.FAILED for v in views):
            return "TRANSLATION_FAILED"
        if not all(v.verified for v in views):
            return "TRANSLATION_PENDING"
        return None

    def _full_buttons(self, cut: tuple[bool, bool], target: str, part: int, original_key: str,
                      translation_key: str) -> list[tuple[str, str]]:
        """Buttons for the complete original and the complete translation, when the card cut them (group
        mode only: full texts are written only into the configured operator group)."""
        if self._group is None:
            return []
        buttons = []
        if cut[0]:
            buttons.append((self._t(original_key), encode(Action.SHOW_FULL, target, part, FORM_ORIGINAL)))
        if cut[1]:
            buttons.append((self._t(translation_key), encode(Action.SHOW_FULL, target, part, FORM_TRANSLATION)))
        return buttons

    def _show_full(self, update: Update, cb: Callback, credential: OperatorCredential) -> str:
        """Read-only: send the complete original (or verified translation) of a card's text, in
        parts. Any operator who may read (view-only included); nothing is decided or written."""
        assert update.chat_id is not None and update.callback_id is not None
        if self._group is None:  # only into the configured, authorized operator group (never a private chat)
            self._ack(update.callback_id, self._t("not_permitted_here"))
            return "FULL_TEXT_NOT_PERMITTED"
        try:
            found = self._full_text(cb, credential)
        except (OperatorNotFoundError, OperatorUnauthorizedError):
            self._ack(update.callback_id, self._t("not_found_ack"))
            return "NOT_FOUND"
        if found is None:
            self._ack(update.callback_id, self._t("full_unavailable_ack"))
            return "FULL_TEXT_UNAVAILABLE"
        what, lead_id, text = found
        self._ack(update.callback_id, self._t("full_sent_ack"))
        parts = [text[i:i + FULL_PART] for i in range(0, len(text), FULL_PART)] or [""]
        for number, part in enumerate(parts, start=1):
            self._send(update.chat_id, self._t("full_header", what=what, lead=short(lead_id), part=number, parts=len(parts))
                       + "\n" + part)
        return "FULL_TEXT"

    def _full_text(self, cb: Callback, credential: OperatorCredential) -> tuple[str, str, str] | None:
        part, form = cb.version, cb.argument
        if part == PART_CUSTOMER_OF_ESCALATION:
            escalation = self._ops.get_escalation(credential, cb.target)
            customer, lead_id = escalation.customer, escalation.lead_id
            language = escalation.generated_classification.language if escalation.generated_classification else None
        elif part in (PART_CUSTOMER_OF_DRAFT, PART_DRAFT):
            draft = self._ops.get_draft(credential, cb.target)
            customer, lead_id = draft.customer, draft.lead.lead_id if draft.lead else ""
            language = draft.generated_classification.language if draft.generated_classification else None
            if part == PART_DRAFT:
                text = self._source_text(OUTBOUND_MESSAGE, draft.outbound_id) or draft.generated_draft.body
                if form == FORM_ORIGINAL:
                    return self._t("full_draft_original"), lead_id, clean(text)
                view = self._translation(OUTBOUND_MESSAGE, draft.outbound_id, text, language) if self._translations else None
                return (self._t("full_draft_translation"), lead_id, clean(view.text)) if view and view.text else None
        else:
            raise OperatorNotFoundError("part")
        if customer is None:
            raise OperatorNotFoundError("customer message")
        text = self._source_text(EMAIL_MESSAGE, customer.message_id) or customer.body_text
        if form == FORM_ORIGINAL:
            return self._t("full_customer_original"), lead_id, clean(text)
        view = self._translation(EMAIL_MESSAGE, customer.message_id, text, language) if self._translations else None
        return (self._t("full_customer_translation"), lead_id, clean(view.text)) if view and view.text else None

    # ---- Card refresh (Stage 22c) -------------------------------------------------------------------------

    def refresh(self, limit: int) -> int:
        """Re-render at most ``limit`` delivered, open cards whose text changed since they were
        written (a translation became ready or failed) and edit them in place. Telegram calls only:
        never a model call. A card is refreshed only while its item is unchanged (the same plan
        fingerprint) and no decision closed it; a refresh that raced a decision writes the decided
        text back, so a decided card is never left reopened. Returns the number of cards edited."""
        if self._translations is None:
            return 0
        with self._db.transaction() as uow:
            cards = uow.operator_channel.list_open_cards(PROVIDER, self._bot_id, limit)
        edited = 0
        for card in cards:
            if card.provider_message_id is None:
                continue
            try:
                plan = self._orchestrator.plan(card.subject_id)
            except OrchestrationNotFoundError:
                continue
            if plan.action.value != card.action or plan.fingerprint != card.plan_fingerprint:
                continue  # the item changed: its buttons are stale anyway, and a fresh card follows
            try:
                text, buttons = self.card(plan, self._card_reader(card.chat_id))
            except (OperatorNotFoundError, OperatorUnauthorizedError):
                continue
            rendered = _rendered_hash(text, buttons)
            if rendered == card.rendered_hash or not self._still_open(card):
                continue
            try:
                self._api.edit_message_text(card.chat_id, card.provider_message_id, text, buttons=buttons)
            except TelegramError:
                continue  # UI only: nothing recorded, so the next pass tries again
            edited += 1
            # Recorded only after the edit: an interrupted or failed edit is simply repeated next time.
            self._mark_rendered(card, rendered)
            self._repair_if_closed(card.notification_id)
        return edited

    def _still_open(self, card: OperatorNotification) -> bool:
        with self._db.transaction() as uow:
            current = uow.operator_channel.get_notification(card.notification_id)
        return (current is not None and current.version == card.version and current.closed_at is None
                and not current.showing_picker)

    def _mark_rendered(self, card: OperatorNotification, rendered: str) -> bool:
        now = self._clock.now()
        try:
            with self._db.transaction() as uow:
                current = uow.operator_channel.get_notification(card.notification_id)
                if current is None or current.version != card.version or current.closed_at is not None:
                    return False  # closed or changed meanwhile: the closed card is repaired right after
                uow.operator_channel.update_notification(OperatorNotification.model_validate(current.model_dump() | {
                    "rendered_hash": rendered, "updated_at": max(now, current.updated_at), "version": current.version + 1}),
                    current.version)
        except ConcurrencyError:
            return False
        return True

    def _repair_if_closed(self, notification_id: str) -> None:
        """After a refresh edit: if a decision closed the card meanwhile, write its decided text back."""
        with self._db.transaction() as uow:
            current = uow.operator_channel.get_notification(notification_id)
        if current is not None and current.closed_at is not None and current.provider_message_id is not None:
            try:
                self._api.edit_message_text(current.chat_id, current.provider_message_id, fit(current.closed_text or ""))
            except TelegramError:
                pass

    def _mark_card(self, chat_id: int, message_id: int, *, picker: bool, rendered: str | None = None) -> None:
        """Group mode: record that a picker replaced the card, or that the card is shown again."""
        now = self._clock.now()
        try:
            with self._db.transaction() as uow:
                current = uow.operator_channel.find_card(PROVIDER, chat_id, message_id)
                if current is None or current.status is not NotificationStatus.SENT or current.closed_at is not None:
                    return
                changes: dict[str, object] = {"showing_picker": picker}
                if rendered is not None:
                    changes["rendered_hash"] = rendered
                uow.operator_channel.update_notification(OperatorNotification.model_validate(current.model_dump() | changes | {
                    "updated_at": max(now, current.updated_at), "version": current.version + 1}), current.version)
        except ConcurrencyError:
            pass

    def _mark_closed(self, chat_id: int, message_id: int, text: str) -> None:
        """Durably record that a decision (or refusal) closed this delivered card: it is never
        refreshed again. Best effort: the decision itself is already committed."""
        now = self._clock.now()
        try:
            with self._db.transaction() as uow:
                current = uow.operator_channel.find_card(PROVIDER, chat_id, message_id)
                if current is None or current.status is not NotificationStatus.SENT or current.closed_at is not None:
                    return
                uow.operator_channel.update_notification(OperatorNotification.model_validate(current.model_dump() | {
                    "closed_at": now, "closed_text": fit(text), "updated_at": max(now, current.updated_at),
                    "version": current.version + 1}), current.version)
        except ConcurrencyError:
            pass

    def _queue_text(self) -> str:
        t = self._t
        everything = self._orchestrator.queue(ExecutionQueue.OPERATOR)
        page = everything[: self._page]
        if not page:
            return t("queue_empty")
        lines = [t("queue_head", total=len(everything), page=len(page))]
        lines += [t("queue_item", label=t.action(p.action.value) if t.translating else EN_ACTIONS.get(p.action.value, p.action.value),
                    lead=short(p.lead_id)) for p in page]
        if len(everything) > len(page):
            lines.append(t("queue_more", more=len(everything) - len(page)))
        return fit("\n".join(lines))

    # ---- Telegram UI (best effort) ---------------------------------------------------------------------------

    def _send(self, chat_id: int, text: str, buttons: Buttons = ()) -> None:
        try:
            self._api.send_message(chat_id, fit(text), buttons=buttons)
        except TelegramError:
            pass  # UI only: the business outcome (if any) is already committed

    def _ack(self, callback_id: str, text: str) -> None:
        try:
            self._api.answer_callback_query(callback_id, text)
        except TelegramError:
            pass

    def _close(self, chat_id: int, message_id: int, note: str) -> None:
        closed = self._t("closed", note=note)
        self._mark_closed(chat_id, message_id, closed)
        try:
            self._api.edit_message_text(chat_id, message_id, closed)
        except TelegramError:
            pass

    def _edit(self, chat_id: int, message_id: int, text: str, buttons: Buttons = ()) -> None:
        """Replace a card in place (group mode). No buttons: the card has none left."""
        try:
            self._api.edit_message_text(chat_id, message_id, fit(text), buttons=buttons)
        except TelegramError:
            pass  # UI only: the business outcome (if any) is already committed


_DECISIONS = {"OPERATOR_APPROVE_DRAFT": "decision_approved", "OPERATOR_REJECT_DRAFT": "decision_rejected"}


def _command_word(text: str | None) -> str:
    """The command of a message ("/queue@some_bot args" -> "/queue"), lower case."""
    return (text or "").strip().split(" ", 1)[0].split("@", 1)[0].lower()


def _visitor_lines(customer: EmailText, t: Texts) -> list[str]:
    """What a website visitor typed about themselves: shown as a claim, never as a fact."""
    return [t("visitor_says", claim=excerpt(customer.visitor_claim, 200))] if customer.visitor_claim else []


def _cut(text: str, limit: int) -> str:
    """At most ``limit`` characters of ``text`` (cleaned), marked when cut."""
    return excerpt(text, limit)


def _rendered_hash(text: str, buttons: Buttons) -> str:
    """What a card shows: its text and its buttons (labels and callback data)."""
    return hashlib.sha256(repr((fit(text), buttons)).encode("utf-8")).hexdigest()


class _Once:
    """The operator service, where a Stage 7 replay (``replayed=True``: this command id
    already ran, e.g. a concurrent pass handled the same update) counts as "already
    handled" rather than as a new action."""

    def __init__(self, service: OperatorService) -> None:
        self._service = service

    def __getattr__(self, name: str) -> Callable[..., object]:
        method = getattr(self._service, name)

        def call(*args: object, **kwargs: object) -> object:
            result = method(*args, **kwargs)
            if getattr(result, "replayed", False) is True:
                raise CommandCollisionError("replayed")
            return result

        return call


def _pick[T](options: tuple[T, ...], index: int | None) -> T:
    if index is None or not 0 <= index < len(options):
        raise OperatorNotFoundError("option")
    return options[index]
