"""Idempotent opportunity notification delivery with a safe Telegram adapter."""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from collections.abc import Callable, Collection, Mapping
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ai_job_hunter.candidates import CandidateConfig
from ai_job_hunter.candidates.exclusions import exclusion_reason
from ai_job_hunter.candidates.experience import ExperienceOutcome
from ai_job_hunter.candidates.prefilter import VISA_OFFERED_REASON, _location_matches
from ai_job_hunter.candidates.profile import RemotePreference, SalaryGuideEntry
from ai_job_hunter.decision_engine import FinalDecision, PlaceEligibility
from ai_job_hunter.deduplication.normalization import (
    STABLE_JOB_QUERY_KEYS,
    normalize_company_name,
    normalize_job_title,
)
from ai_job_hunter.models import (
    Company,
    HumanReviewStatus,
    Job,
    JobEvaluation,
    OpportunityNotification,
    OpportunityNotificationStatus,
)
from ai_job_hunter.sectors.engine import DATA_ENGINEERING_SECTOR, get_template
from ai_job_hunter.services.direct_postings import DirectPosting, paywalled_portal, search_link
from ai_job_hunter.services.liveness import LivenessCheck
from ai_job_hunter.services.opportunities import Opportunity, list_opportunities
from ai_job_hunter.services.salary_guide import expectation_hint


DIGEST_CHANNEL = "TELEGRAM_DIGEST"
TELEGRAM_CHANNEL = "TELEGRAM"
# (job_id, company, title) -> the employer's own posting for a paywalled-portal job.
DirectPostingLookup = Callable[[UUID, str, str], DirectPosting | None]
_REASON_LABELS = {
    "EXPERIENCE_BORDERLINE": "experiencia algo justa",
    "EXPERIENCE_UNKNOWN": "experiencia requerida no verificada",
    "ROLE_FAMILY_UNCERTAIN": "encaje de rol/backend por confirmar",
    "STACK_UNCERTAIN": "encaje de stack por confirmar",
    "COMPENSATION_UNKNOWN": "salario no publicado",
    "SENIORITY_UNCERTAIN": "seniority no clara",
    "INSUFFICIENT_DESCRIPTION": "descripción escasa",
    "LOCATION_UNCERTAIN": "elegibilidad geográfica por confirmar",
    "OTHER": "revisar la información disponible",
}
_WHITESPACE = re.compile(r"\s+")
_LINK_LIKE = re.compile(r"\S*(?:://|www\.|@)\S*|\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/\S*", re.IGNORECASE)


class NotificationProvider(Protocol):
    """Minimal provider contract so notification delivery can be faked offline."""

    def send_message(
        self, message: str, *, reply_markup: dict[str, Any] | None = None
    ) -> "TelegramSendResult":
        """Send one message or raise a safe provider exception."""


COVER_LETTER_CALLBACK_PREFIX = "cl:"
COVER_LETTER_SPANISH_CALLBACK_PREFIX = "cles:"
APPLICATION_PACK_CALLBACK_PREFIX = "pc:"
INTERVIEW_PREP_CALLBACK_PREFIX = "ip:"


def cover_letter_keyboard(job_id: UUID, *, application_pack: bool = True) -> dict[str, Any]:
    """Inline buttons that ask the bot for a cover-letter draft (callbacks <= 64 bytes).

    The application pack needs the owner's private files, so other people's alerts leave that button out.
    """

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": "✍️ Cover letter",
                    "callback_data": f"{COVER_LETTER_CALLBACK_PREFIX}{job_id}",
                },
                {
                    "text": "🇪🇸 En español",
                    "callback_data": f"{COVER_LETTER_SPANISH_CALLBACK_PREFIX}{job_id}",
                },
            ],
            [
                {"text": "👍 Me interesa", "callback_data": f"{FEEDBACK_SAVE_PREFIX}{job_id}"},
                {"text": "👎 No me interesa", "callback_data": f"{FEEDBACK_DISMISS_PREFIX}{job_id}"},
            ],
            [
                {
                    "text": "📝 Preparar candidatura",
                    "callback_data": f"{APPLICATION_PACK_CALLBACK_PREFIX}{job_id}",
                },
            ],
        ]
    }
    if not application_pack:
        keyboard["inline_keyboard"].pop()
    return keyboard


FEEDBACK_SAVE_PREFIX = "up:"
FEEDBACK_DISMISS_PREFIX = "dn:"
# Short codes keep callback_data under Telegram's 64-byte limit ("dr:sen:" + UUID).
SAVE_REASON_CODES = {
    "com": ("company", "Empresa"),
    "stk": ("stack", "Stack"),
    "sal": ("salary", "Salario"),
    "lrn": ("learning", "Aprendizaje"),
    "prd": ("product", "Producto"),
    "rem": ("remote", "Remoto"),
    "car": ("career", "Carrera"),
    "otr": ("other", "Otro"),
}
DISMISS_REASON_CODES = {
    "sal": ("salary", "Salario"),
    "loc": ("location", "Ubicación"),
    "rol": ("role", "Rol"),
    "sen": ("seniority", "Seniority"),
    "exp": ("experience", "Experiencia"),
    "stk": ("stack", "Stack"),
    "com": ("company", "Empresa"),
    "no": ("not_interesting", "No me interesa"),
    "otr": ("other", "Otro"),
}


def feedback_reason_keyboard(job_id: UUID, *, saved: bool) -> dict[str, Any]:
    """Reason buttons shown after 👍/👎, three per row."""

    codes, prefix = (SAVE_REASON_CODES, "ur:") if saved else (DISMISS_REASON_CODES, "dr:")
    buttons = [{"text": label, "callback_data": f"{prefix}{code}:{job_id}"} for code, (_r, label) in codes.items()]
    rows = [buttons[index:index + 3] for index in range(0, len(buttons), 3)]
    if saved:
        rows.append([{"text": "🎯 Preparar entrevista", "callback_data": f"{INTERVIEW_PREP_CALLBACK_PREFIX}{job_id}"}])
    return {"inline_keyboard": rows}


class TelegramRejectedError(RuntimeError):
    """Telegram returned a definitive 4xx rejection; a later retry may succeed."""

    def __init__(self, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__("Telegram rejected the message.")


class TelegramAmbiguousError(RuntimeError):
    """Delivery may have happened, so retrying could create a duplicate."""

    def __init__(self) -> None:
        super().__init__("Telegram delivery outcome is unknown.")


@dataclass(frozen=True, slots=True)
class TelegramSendResult:
    """Safe subset of Telegram's success response."""

    message_id: str | None = None


class TelegramProvider:
    """Small Telegram Bot API client that never surfaces its credential-bearing URL."""

    def __init__(
        self,
        bot_token: SecretStr | str,
        chat_id: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
    ) -> None:
        token = bot_token.get_secret_value() if isinstance(bot_token, SecretStr) else bot_token
        if not isinstance(token, str) or not token.strip() or not isinstance(chat_id, str) or not chat_id.strip():
            raise ValueError("Telegram notification configuration is incomplete.")
        self._bot_token = token.strip()
        self._chat_id = chat_id.strip()
        self._client = client
        self._timeout = timeout

    def send_message(
        self, message: str, *, reply_markup: dict[str, Any] | None = None
    ) -> TelegramSendResult:
        client = self._client or httpx.Client()
        should_close = self._client is None
        endpoint = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        data = {
            "chat_id": self._chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if reply_markup is not None:
            data["reply_markup"] = json.dumps(reply_markup, separators=(",", ":"))
        try:
            response = client.post(endpoint, data=data, timeout=self._timeout)
        except httpx.HTTPError:
            # Never chain/format the httpx exception: it may contain the token URL.
            raise TelegramAmbiguousError() from None
        finally:
            if should_close:
                client.close()

        if 400 <= response.status_code < 500:
            raise TelegramRejectedError(response.status_code)
        if response.status_code >= 500 or response.status_code < 200:
            raise TelegramAmbiguousError()
        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError):
            raise TelegramAmbiguousError() from None
        if isinstance(body, dict) and body.get("ok") is True:
            result = body.get("result")
            message_id = result.get("message_id") if isinstance(result, dict) else None
            return TelegramSendResult(
                message_id=str(message_id)
                if isinstance(message_id, (str, int))
                else None
            )
        if isinstance(body, dict) and body.get("ok") is False:
            error_code = body.get("error_code")
            if isinstance(error_code, int) and 400 <= error_code < 500:
                raise TelegramRejectedError(error_code)
        raise TelegramAmbiguousError()


@dataclass(frozen=True, slots=True)
class NotificationPreview:
    """A selected, safe message preview; it contains no candidate facts."""

    job_id: UUID
    evaluation_fingerprint: str
    decision: str
    company: str
    title: str
    location: str | None
    priority: int | None
    message: str


@dataclass(frozen=True, slots=True)
class NotificationItemResult:
    job_id: UUID
    company: str
    title: str
    status: str
    failure_reason: str | None = None


@dataclass(slots=True)
class NotificationBatchResult:
    created: int = 0
    sent: int = 0
    failed: int = 0
    suppressed: int = 0
    reused: int = 0
    items: list[NotificationItemResult] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _CurrentOpportunity:
    item: Opportunity
    notification_fingerprint: str
    preview: NotificationPreview
    eligible: bool
    suppression_reason: str | None


def preview_notifications(
    session: Session,
    candidate: CandidateConfig,
    *,
    review_threshold: int = 70,
    limit: int | None = None,
    max_age_days: int | None = None,
    direct_postings: DirectPostingLookup | None = None,
) -> list[NotificationPreview]:
    """Return qualifying APPLY/high-priority REVIEW messages without writes."""

    _validate_threshold(review_threshold)
    current = _current_opportunities(
        session, candidate, review_threshold, max_age_days=max_age_days, direct_postings=direct_postings
    )
    return _preview_current(session, current, limit=limit)


def _preview_current(
    session: Session,
    current: list[_CurrentOpportunity],
    *,
    limit: int | None,
) -> list[NotificationPreview]:
    eligible = [row for row in current if row.eligible]
    existing_rows = _notification_rows_for(session, eligible)
    sendable = [
        row.preview
        for row in eligible
        if _would_send(row, existing_rows.get((row.preview.job_id, row.notification_fingerprint)))
    ]
    if limit is not None:
        if limit < 1:
            raise ValueError("notification limit must be positive")
        sendable = sendable[:limit]
    return sendable


def send_notifications(
    session: Session,
    candidate: CandidateConfig,
    provider: NotificationProvider,
    *,
    review_threshold: int = 70,
    limit: int | None = None,
    max_age_days: int | None = None,
    direct_postings: DirectPostingLookup | None = None,
    liveness: LivenessCheck | None = None,
    only_job_ids: Collection[UUID] | None = None,
    owner_features: bool = True,
    dispatch: bool = True,
) -> NotificationBatchResult:
    """Record selected evaluations and send pending notifications once.

    ``only_job_ids`` limits the work to jobs that can newly alert (a scheduled run passes the jobs it created,
    changed or evaluated, plus those with a pending notification); the full feed is rebuilt only without it.
    """

    _validate_threshold(review_threshold)
    current = _current_opportunities(
        session, candidate, review_threshold, max_age_days=max_age_days, direct_postings=direct_postings,
        liveness=liveness, job_ids=only_job_ids,
    )
    if limit is not None and limit < 1:
        raise ValueError("notification limit must be positive")
    # Everything that qualifies is recorded; what does not fit now stays pending and goes out in a later run
    # (or is suppressed once it is too old), best first.
    sendable = _preview_current(session, current, limit=None)
    selected_keys = {(item.job_id, item.evaluation_fingerprint) for item in sendable}
    result = _materialize(session, current, selected_keys=selected_keys)
    session.commit()
    _suppress_outdated_pending(
        session,
        {(row.item.job_id, row.notification_fingerprint) for row in current},
    )
    session.commit()
    _recover_interrupted_dispatches(session)
    session.commit()
    pending_ids = {
        row.id
        for row in session.scalars(
            select(OpportunityNotification).where(
                OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value
            )
        ).all()
        if (row.job_id, row.evaluation_fingerprint) in selected_keys
    }
    allowed = _alerts_left_today(session, candidate)
    if allowed is not None:
        limit = allowed if limit is None else min(limit, allowed)
    if dispatch and limit != 0:  # dispatch is False during the person's quiet hours: the alerts stay pending and go out when they end
        _dispatch_pending(session, provider, result, limit=limit, only_ids=pending_ids, owner_features=owner_features)
    return result


def _alerts_left_today(session: Session, candidate: CandidateConfig) -> int | None:
    most = candidate.tuning.max_alerts_per_day
    if most is None:
        return None
    sent = session.scalar(
        select(func.count()).select_from(OpportunityNotification).where(
            OpportunityNotification.channel == TELEGRAM_CHANNEL,
            OpportunityNotification.status == OpportunityNotificationStatus.SENT.value,
            OpportunityNotification.sent_at >= datetime.now(UTC) - timedelta(days=1),
        )
    ) or 0
    return max(0, most - sent)


def pending_notification_job_ids(session: Session) -> set[UUID]:
    """Jobs with a notification still waiting to be sent (they must stay in a restricted run)."""

    return set(
        session.scalars(
            select(OpportunityNotification.job_id).where(
                OpportunityNotification.channel == TELEGRAM_CHANNEL,
                OpportunityNotification.status.in_(
                    (
                        OpportunityNotificationStatus.PENDING.value,
                        OpportunityNotificationStatus.FAILED.value,
                    )
                ),
            )
        ).all()
    )


def list_pending_notifications(
    session: Session, *, limit: int = 50
) -> list[OpportunityNotification]:
    """List messages that have not begun a delivery attempt."""

    if limit < 1:
        raise ValueError("notification limit must be positive")
    return list(
        session.scalars(
            select(OpportunityNotification)
            .options(joinedload(OpportunityNotification.job))
            .where(
                OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value,
                OpportunityNotification.dispatch_started.is_(False),
                (OpportunityNotification.attempt_count == 0)
                | (OpportunityNotification.retryable.is_(True)),
            )
            .order_by(OpportunityNotification.created_at, OpportunityNotification.id)
            .limit(limit)
        ).all()
    )


def list_notification_history(
    session: Session, *, limit: int = 50
) -> list[OpportunityNotification]:
    """List recent notification ledger rows without exposing credentials."""

    if limit < 1:
        raise ValueError("notification limit must be positive")
    return list(
        session.scalars(
            select(OpportunityNotification)
            .options(joinedload(OpportunityNotification.job))
            .order_by(OpportunityNotification.created_at.desc(), OpportunityNotification.id.desc())
            .limit(limit)
        ).all()
    )


def retry_failed_notifications(
    session: Session,
    candidate: CandidateConfig,
    provider: NotificationProvider,
    *,
    review_threshold: int = 70,
    limit: int | None = None,
) -> NotificationBatchResult:
    """Retry safe provider rejections and interrupted retries that meet policy."""

    _validate_threshold(review_threshold)
    if limit is not None and limit < 1:
        raise ValueError("notification limit must be positive")
    current = _current_opportunities(session, candidate, review_threshold)
    by_fingerprint = {
        (row.item.job_id, row.notification_fingerprint): row for row in current
    }
    result = NotificationBatchResult()
    rows = list(
        session.scalars(
            select(OpportunityNotification)
            .where(
                OpportunityNotification.status.in_(
                    (
                        OpportunityNotificationStatus.FAILED.value,
                        OpportunityNotificationStatus.PENDING.value,
                    )
                ),
                OpportunityNotification.retryable.is_(True),
                OpportunityNotification.dispatch_started.is_(False),
            )
            .order_by(OpportunityNotification.created_at, OpportunityNotification.id)
        ).all()
    )
    retry_rows: list[OpportunityNotification] = []
    for row in rows:
        current_item = by_fingerprint.get((row.job_id, row.evaluation_fingerprint))
        if current_item is None or not current_item.eligible:
            continue
        row.status = OpportunityNotificationStatus.PENDING.value
        row.message = current_item.preview.message
        row.decision = current_item.preview.decision
        row.priority = current_item.preview.priority
        row.failure_reason = None
        retry_rows.append(row)
        if limit is not None and len(retry_rows) >= limit:
            break
    session.commit()
    _recover_interrupted_dispatches(session)
    session.commit()
    _dispatch_pending(session, provider, result, limit=limit, only_ids={row.id for row in retry_rows})
    return result


class NotificationService:
    """Object facade for CLI and orchestration use."""

    def __init__(
        self,
        session: Session,
        provider: NotificationProvider | None,
        candidate: CandidateConfig,
        *,
        review_threshold: int = 70,
    ) -> None:
        _validate_threshold(review_threshold)
        self.session = session
        self.provider = provider
        self.candidate = candidate
        self.review_threshold = review_threshold

    def preview(self, *, limit: int | None = None) -> list[NotificationPreview]:
        return preview_notifications(
            self.session,
            self.candidate,
            review_threshold=self.review_threshold,
            limit=limit,
        )

    def send_pending(self, *, limit: int | None = None) -> NotificationBatchResult:
        if self.provider is None:
            raise ValueError("A notification provider is required to send messages.")
        return send_notifications(
            self.session,
            self.candidate,
            self.provider,
            review_threshold=self.review_threshold,
            limit=limit,
        )

    def retry_failed(self, *, limit: int | None = None) -> NotificationBatchResult:
        if self.provider is None:
            raise ValueError("A notification provider is required to send messages.")
        return retry_failed_notifications(
            self.session,
            self.candidate,
            self.provider,
            review_threshold=self.review_threshold,
            limit=limit,
        )


def _current_opportunities(
    session: Session,
    candidate: CandidateConfig,
    threshold: int,
    *,
    max_age_days: int | None = None,
    direct_postings: DirectPostingLookup | None = None,
    liveness: LivenessCheck | None = None,
    job_ids: Collection[UUID] | None = None,
) -> list[_CurrentOpportunity]:
    opportunities = list_opportunities(
        session,
        candidate,
        limit=100_000,
        include_applied=True,
        include_skip=True,
        include_dismissed=True,
        job_ids=job_ids,
    )
    current_rows = [
        item
        for item in opportunities
        if item.decision is not None
        and item.evaluation_fingerprint is not None
        and not item.evaluation_is_stale
    ]
    if not current_rows:
        return []
    evaluations: list[JobEvaluation] = []
    for offset in range(0, len(current_rows), 400):
        batch = current_rows[offset : offset + 400]
        evaluations.extend(
            session.scalars(
                select(JobEvaluation).where(
                    JobEvaluation.job_id.in_({item.job_id for item in batch}),
                    JobEvaluation.evaluation_fingerprint.in_(
                        {
                            item.evaluation_fingerprint
                            for item in batch
                            if item.evaluation_fingerprint
                        }
                    ),
                    JobEvaluation.status == "EVALUATED",
                )
            ).all()
        )
    evaluations_by_key = {
        (row.job_id, row.evaluation_fingerprint): row for row in evaluations
    }
    sent_decisions = _sent_decisions_by_job(session, {item.job_id for item in current_rows})
    sent_identities = _sent_job_identities(session)
    in_digest = _jobs_listed_in_digest(session, {item.job_id for item in current_rows})
    batch_identities: set[tuple[str, frozenset[str], frozenset[str]]] = set()
    batch_per_company: dict[str, int] = {}
    cooldown = candidate.tuning.company_cooldown_days
    waiting_companies = _companies_alerted_since(session, cooldown) if cooldown else {}
    per_company = 1 if cooldown else MAX_ALERTS_PER_COMPANY_PER_RUN
    # Postings we also have from a free source (e.g. the employer's board): the
    # paywalled-portal copy never alerts, the free one does.
    free_identities = {_job_identity(item) for item in current_rows if not paywalled_portal(item.url)}
    result: list[_CurrentOpportunity] = []
    # Rows arrive in feed order (best first), so caps keep the strongest jobs.
    for item in current_rows:
        evaluation = evaluations_by_key.get((item.job_id, item.evaluation_fingerprint))
        if evaluation is None:
            continue
        fingerprint = _notification_fingerprint(evaluation)
        decision = item.decision.value
        apply_bar = candidate.tuning.notify_apply_min_priority
        eligible = (
            decision == FinalDecision.APPLY.value and (apply_bar is None or (item.priority or 0) >= apply_bar)
        ) or (
            decision == FinalDecision.REVIEW.value
            and item.priority is not None
            and item.priority >= threshold
        )
        reason = None if eligible else "review_priority_below_threshold"
        if eligible:
            reason = (
                _excluded_suppression(item, candidate)
                or _foreign_language_suppression(item)
                or _already_in_digest_suppression(item, fingerprint, in_digest)
                or _paywalled_copy_suppression(item, free_identities)
                or _snippet_only_suppression(item, candidate)
                or _onsite_suppression(item, decision, candidate)
                or _uncertain_location_suppression(item, decision, candidate)
                or _human_state_suppression(item)
                or _repeat_suppression(decision, sent_decisions.get(item.job_id, {}), fingerprint)
            )
            eligible = reason is None
        if eligible and max_age_days is not None and _older_than(item, max_age_days):
            # Only freshly published postings alert; older ones stay in the feed.
            reason = "older_than_max_age"
            eligible = False
        if eligible and fingerprint not in sent_decisions.get(item.job_id, {}):
            # The same posting can reach us from a portal and the company ATS as
            # two jobs (dedup never merges without a shared URL): alert once.
            identity = _job_identity(item)
            company = identity[0]
            if identity in sent_identities and item.job_id not in sent_identities[identity]:
                reason = "already_notified_elsewhere"
            elif identity in batch_identities:
                reason = "duplicate_in_batch"
            # APPLY (🔥) jobs are never held back by the per-company cap.
            elif (
                decision != FinalDecision.APPLY.value
                and batch_per_company.get(company, 0) >= per_company
            ):
                reason = "company_cap"
            elif decision != FinalDecision.APPLY.value and waiting_companies.get(company, set()) - {item.job_id}:
                reason = "company_cooldown"
            else:
                batch_identities.add(identity)
                batch_per_company[company] = batch_per_company.get(company, 0) + 1
            eligible = reason is None
        if eligible and (closed := _closed_posting_suppression(item, liveness)):
            reason = closed
            eligible = False
        direct_url = None
        if eligible and direct_postings is not None and paywalled_portal(item.url):
            found = direct_postings(item.job_id, item.company, item.title)
            direct_url = found.url if found else None
        preview = NotificationPreview(
            job_id=item.job_id,
            evaluation_fingerprint=fingerprint,
            decision=decision,
            company=_clean_label(item.company, 160),
            title=_clean_label(item.title, 200),
            location=_clean_label(item.location, 120) if item.location else None,
            priority=item.priority,
            message=format_notification_message(
                item,
                direct_url=direct_url,
                salary_guide=candidate.tuning.salary_guide,
                candidate=candidate,
                sector=candidate.preferences.sector,
            ),
        )
        result.append(_CurrentOpportunity(item, fingerprint, preview, eligible, reason))
    result.sort(
        key=lambda row: (
            0 if row.eligible else 1,
            -(row.preview.priority if row.preview.priority is not None else -1),
            row.preview.company.casefold(),
            row.preview.title.casefold(),
        )
    )
    return result


ONSITE_MIN_PRIORITY = 75


def _excluded_suppression(item: Opportunity, candidate: CandidateConfig) -> str | None:
    """A title term or company the person asked never to receive (also for offers evaluated before they asked)."""

    return "excluded_by_candidate" if exclusion_reason(item.title, item.company, candidate.preferences) else None


def alerts_held(candidate: CandidateConfig, *, now: datetime, timezone: str = "Europe/Madrid") -> str | None:
    """Why no alert may be sent now: a pause until a date, or the person's quiet hours (their local time)."""

    preferences = candidate.preferences
    local = now.astimezone(ZoneInfo(timezone))
    if preferences.paused_until is not None and local.date() <= preferences.paused_until:
        return "paused_until"
    start, end = preferences.quiet_hours_start, preferences.quiet_hours_end
    if start is not None and end is not None and start != end:
        hour = local.hour
        inside = start <= hour < end if start < end else (hour >= start or hour < end)
        if inside:
            return "quiet_hours"
    return None


def _paywalled_copy_suppression(
    item: Opportunity, free_identities: set[tuple[str, frozenset[str], frozenset[str]]]
) -> str | None:
    if paywalled_portal(item.url) and _job_identity(item) in free_identities:
        return "paywalled_copy_of_free_posting"
    return None


def _jobs_listed_in_digest(session: Session, job_ids: set[UUID]) -> set[tuple[UUID, str, str | None]]:
    found: set[tuple[UUID, str, str | None]] = set()
    ids = list(job_ids)
    for offset in range(0, len(ids), 400):
        found.update(
            (row.job_id, row.evaluation_fingerprint, row.decision)
            for row in session.scalars(
                select(OpportunityNotification).where(
                    OpportunityNotification.job_id.in_(ids[offset : offset + 400]),
                    OpportunityNotification.channel == DIGEST_CHANNEL,
                    OpportunityNotification.status == OpportunityNotificationStatus.SENT.value,
                )
            ).all()
        )
    return found


def _already_in_digest_suppression(
    item: Opportunity, fingerprint: str, in_digest: set[tuple[UUID, str, str | None]]
) -> str | None:
    """A posting already shown in a digest does not alert again unless its evaluation or decision changed."""

    decision = item.decision.value if item.decision is not None else None
    return "already_in_digest" if (item.job_id, fingerprint, decision) in in_digest else None


def _foreign_language_suppression(item: Opportunity) -> str | None:
    """Postings written in a language the candidate cannot work in never alert or reach the digest."""

    return "foreign_language" if item.foreign_language else None


def _closed_posting_suppression(item: Opportunity, liveness: LivenessCheck | None) -> str | None:
    if liveness is not None and item.url and liveness(item.url) is False:
        return "posting_no_longer_available"
    return None


def _onsite_suppression(
    item: Opportunity, decision: str, candidate: CandidateConfig | None = None
) -> str | None:
    """Fully on-site roles alert only when they are exceptional (APPLY or very high priority),
    unless the candidate explicitly prefers on-site work."""

    if item.remote_policy != "ONSITE" or decision == FinalDecision.APPLY.value:
        return None
    if candidate is not None and candidate.preferences.remote_preference in {
        RemotePreference.ONSITE_OR_HYBRID,
        RemotePreference.ONSITE_ONLY,
    }:
        return None
    if item.priority is not None and item.priority >= ONSITE_MIN_PRIORITY:
        return None
    return "onsite_not_exceptional"


# Portals whose API returns only a fixed-length snippet of each posting (Adzuna: 500
# characters); seniority and stack often come after the cut, so these never alert.
SNIPPET_PORTAL_HOSTS = ("adzuna.es", "adzuna.com", "adzuna.nl", "adzuna.ch")


def _is_snippet_portal(url: str | None) -> bool:
    host = (urlsplit(url).hostname or "").lower() if url else ""
    return any(host == suffix or host.endswith("." + suffix) for suffix in SNIPPET_PORTAL_HOSTS)


def _snippet_only_suppression(item: Opportunity, candidate: CandidateConfig | None = None) -> str | None:
    if not _is_snippet_portal(item.url):
        return None
    if candidate is not None and get_template(candidate.preferences.sector).template.focus is not None:
        # This sector only lets a snippet through when its title is one of the roles looked for; the alert says so.
        return None
    return "incomplete_description"


def _uncertain_location_suppression(
    item: Opportunity, decision: str, candidate: CandidateConfig | None = None
) -> str | None:
    """A REVIEW with unknown geography or an unconfirmed city outside your locations goes to the daily digest."""

    place = _assessment(item).get("place_eligibility")
    if place == PlaceEligibility.NO.value:
        return "uncertain_location"
    if decision == FinalDecision.APPLY.value or place == PlaceEligibility.YES.value or _visa_offered(item):
        return None  # the message says when the place is only the evaluator's reading, or that a visa is needed
    if _geography_unknown(item):
        return "uncertain_location"
    if _location_warning(item, candidate) is None:
        return None
    return "uncertain_location"


def _geography_unknown(item: Opportunity) -> bool:
    return _geography(item).get("status") == "UNKNOWN"


def _visa_offered(item: Opportunity) -> bool:
    return _geography(item).get("reason") == VISA_OFFERED_REASON


def _geography(item: Opportunity) -> dict[str, Any]:
    signals = item.deterministic_result.get("signals") if isinstance(item.deterministic_result, dict) else None
    geography = signals.get("geography") if isinstance(signals, dict) else None
    return geography if isinstance(geography, dict) else {}


def _assessment(item: Opportunity) -> dict[str, Any]:
    """What the evaluator read in the posting (``JobAssessment``); empty when the engine does not give one."""

    raw = item.jev_reasons.get("assessment") if isinstance(item.jev_reasons, dict) else None
    return raw if isinstance(raw, dict) else {}


def _human_state_suppression(item: Opportunity) -> str | None:
    """The user already acted on this job; an alert would only be noise."""

    if item.application_status is not None:
        return "already_applied"
    if item.review_state is HumanReviewStatus.DISMISSED:
        return "dismissed"
    return None


def _repeat_suppression(
    decision: str,
    sent: dict[str, str],
    fingerprint: str,
) -> str | None:
    """Alert once per job; only a REVIEW -> APPLY upgrade justifies a new alert.

    ``sent`` maps notification fingerprints already delivered for this job to
    their decision. Re-evaluations (new description, new prefilter version)
    produce new fingerprints but are not news by themselves.
    """

    previous = {value for key, value in sent.items() if key != fingerprint}
    if not previous:
        return None
    if decision == FinalDecision.APPLY.value and FinalDecision.APPLY.value not in previous:
        return None
    return "already_notified"


MAX_ALERTS_PER_COMPANY_PER_RUN = 2


def _older_than(item: Opportunity, days: int) -> bool:
    """Whether the posting is not new.

    Board postings count from the moment the hunter first saw them (a board edit can bump a publication date),
    and the first import of a board is never new. Portal postings use the publication date when given.
    """

    if item.is_baseline:
        return True
    limit = datetime.now(UTC) - timedelta(days=days)

    def before_limit(moment: datetime | None) -> bool:
        if moment is None:
            return False
        return (moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)) < limit

    if item.from_board:
        # Seen for the first time long ago, or published long ago (a careers site read a few pages per run
        # keeps importing its old postings for days): not new either way.
        return before_limit(item.first_seen_at) or before_limit(item.published_at)
    return before_limit(item.published_at or item.first_seen_at)


def _job_identity(item: Opportunity) -> tuple[str, frozenset[str], frozenset[str]]:
    """Company + normalized title + seniority: the same posting across sources."""

    title = normalize_job_title(item.title)
    return (normalize_company_name(item.company) or item.company.casefold(), title.tokens, title.seniority)


def _companies_alerted_since(session: Session, days: int) -> dict[str, set[UUID]]:
    """Company (as in ``_job_identity``) -> jobs of it alerted in the last ``days`` days."""

    rows = session.execute(
        select(OpportunityNotification.job_id, Company.name)
        .join(Job, Job.id == OpportunityNotification.job_id)
        .join(Company, Company.id == Job.company_id)
        .where(
            OpportunityNotification.channel == TELEGRAM_CHANNEL,
            OpportunityNotification.status == OpportunityNotificationStatus.SENT.value,
            OpportunityNotification.sent_at >= datetime.now(UTC) - timedelta(days=days),
        )
    ).all()
    companies: dict[str, set[UUID]] = {}
    for job_id, name in rows:
        companies.setdefault(normalize_company_name(name) or name.casefold(), set()).add(job_id)
    return companies


def _sent_job_identities(session: Session) -> dict[tuple[str, frozenset[str], frozenset[str]], set[UUID]]:
    rows = session.execute(
        select(OpportunityNotification.job_id, Job.title, Company.name)
        .join(Job, Job.id == OpportunityNotification.job_id)
        .outerjoin(Company, Company.id == Job.company_id)
        .where(
            OpportunityNotification.channel == TELEGRAM_CHANNEL,
            OpportunityNotification.status == OpportunityNotificationStatus.SENT.value,
        )
    ).all()
    identities: dict[tuple[str, frozenset[str], frozenset[str]], set[UUID]] = {}
    for job_id, title, company in rows:
        normalized = normalize_job_title(title or "")
        key = (normalize_company_name(company) or (company or "").casefold(), normalized.tokens, normalized.seniority)
        identities.setdefault(key, set()).add(job_id)
    return identities


def _sent_decisions_by_job(session: Session, job_ids: set[UUID]) -> dict[UUID, dict[str, str]]:
    result: dict[UUID, dict[str, str]] = {}
    ids = list(job_ids)
    for offset in range(0, len(ids), 400):
        for row in session.scalars(
            select(OpportunityNotification).where(
                OpportunityNotification.job_id.in_(ids[offset : offset + 400]),
                OpportunityNotification.channel == TELEGRAM_CHANNEL,
                OpportunityNotification.status == OpportunityNotificationStatus.SENT.value,
            )
        ).all():
            result.setdefault(row.job_id, {})[row.evaluation_fingerprint] = row.decision
    return result


def _materialize(
    session: Session,
    current: list[_CurrentOpportunity],
    *,
    selected_keys: set[tuple[UUID, str]],
) -> NotificationBatchResult:
    result = NotificationBatchResult()
    for item in current:
        selected = (item.preview.job_id, item.notification_fingerprint) in selected_keys
        if not item.eligible and item.preview.decision not in {
            FinalDecision.REVIEW.value,
            FinalDecision.SKIP.value,
        }:
            continue
        existing = session.scalar(
            select(OpportunityNotification).where(
                OpportunityNotification.job_id == item.preview.job_id,
                OpportunityNotification.evaluation_fingerprint == item.notification_fingerprint,
                OpportunityNotification.channel == TELEGRAM_CHANNEL,
            )
        )
        if item.eligible and not selected:
            if existing is not None:
                result.reused += 1
            continue
        if existing is None:
            if not item.eligible and item.preview.decision == FinalDecision.SKIP.value:
                continue
            status = (
                OpportunityNotificationStatus.PENDING.value
                if item.eligible
                else OpportunityNotificationStatus.SUPPRESSED.value
            )
            row = OpportunityNotification(
                job_id=item.preview.job_id,
                evaluation_fingerprint=item.notification_fingerprint,
                channel=TELEGRAM_CHANNEL,
                decision=item.preview.decision,
                priority=item.preview.priority,
                status=status,
                message=item.preview.message,
                suppression_reason=item.suppression_reason,
            )
            try:
                with session.begin_nested():
                    session.add(row)
                    session.flush()
                if item.eligible:
                    result.created += 1
                else:
                    result.suppressed += 1
            except IntegrityError:
                result.reused += 1
            continue

        result.reused += 1
        if existing.status == OpportunityNotificationStatus.SUPPRESSED.value:
            if item.eligible and (existing.attempt_count == 0 or existing.retryable):
                existing.status = OpportunityNotificationStatus.PENDING.value
                existing.suppression_reason = None
                existing.message = item.preview.message
                existing.decision = item.preview.decision
                existing.priority = item.preview.priority
                result.created += 1
            elif not item.eligible:
                existing.suppression_reason = (
                    item.suppression_reason or "decision_not_notifiable"
                )
        elif existing.status == OpportunityNotificationStatus.PENDING.value:
            if item.eligible:
                existing.message = item.preview.message
                existing.decision = item.preview.decision
                existing.priority = item.preview.priority
            elif not existing.dispatch_started:
                existing.status = OpportunityNotificationStatus.SUPPRESSED.value
                existing.suppression_reason = (
                    item.suppression_reason or "decision_not_notifiable"
                )
                result.suppressed += 1
        elif existing.status in {
            OpportunityNotificationStatus.SENT.value,
            OpportunityNotificationStatus.FAILED.value,
        }:
            continue
    return result


def _notification_rows_for(
    session: Session,
    opportunities: list[_CurrentOpportunity],
) -> dict[tuple[UUID, str], OpportunityNotification]:
    if not opportunities:
        return {}
    rows: list[OpportunityNotification] = []
    for offset in range(0, len(opportunities), 400):
        batch = opportunities[offset : offset + 400]
        rows.extend(
            session.scalars(
                select(OpportunityNotification).where(
                    OpportunityNotification.job_id.in_(
                        {item.preview.job_id for item in batch}
                    ),
                    OpportunityNotification.evaluation_fingerprint.in_(
                        {item.notification_fingerprint for item in batch}
                    ),
                    OpportunityNotification.channel == TELEGRAM_CHANNEL,
                )
            ).all()
        )
    return {(row.job_id, row.evaluation_fingerprint): row for row in rows}


def _would_send(
    current: _CurrentOpportunity,
    existing: OpportunityNotification | None,
) -> bool:
    if not current.eligible:
        return False
    if existing is None:
        return True
    if existing.status == OpportunityNotificationStatus.PENDING.value:
        return not existing.dispatch_started and (
            existing.attempt_count == 0 or existing.retryable
        )
    if existing.status == OpportunityNotificationStatus.SUPPRESSED.value:
        return existing.attempt_count == 0 or existing.retryable
    # SENT and every FAILED record require no further automatic delivery.
    return False


def _suppress_outdated_pending(
    session: Session,
    current_fingerprints: set[tuple[UUID, str]],
) -> None:
    pending = session.scalars(
        select(OpportunityNotification).where(
            OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value,
            OpportunityNotification.dispatch_started.is_(False),
        )
    ).all()
    for row in pending:
        if (row.job_id, row.evaluation_fingerprint) not in current_fingerprints:
            row.status = OpportunityNotificationStatus.SUPPRESSED.value
            row.suppression_reason = "evaluation_no_longer_current"


def _dispatch_pending(
    session: Session,
    provider: NotificationProvider,
    result: NotificationBatchResult,
    *,
    limit: int | None,
    only_ids: set[UUID] | None = None,
    owner_features: bool = True,
) -> None:
    statement = select(OpportunityNotification).where(
        OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value,
        OpportunityNotification.dispatch_started.is_(False),
        (OpportunityNotification.attempt_count == 0)
        | (OpportunityNotification.retryable.is_(True)),
    )
    if only_ids is not None:
        if not only_ids:
            return
        statement = statement.where(OpportunityNotification.id.in_(only_ids))
    statement = statement.order_by(
        OpportunityNotification.priority.desc().nullslast(),
        OpportunityNotification.created_at,
        OpportunityNotification.id,
    )
    if limit is not None:
        statement = statement.limit(limit)
    ids = list(session.scalars(statement.with_only_columns(OpportunityNotification.id)).all())
    for notification_id in ids:
        row = session.get(OpportunityNotification, notification_id)
        if row is None or row.status != OpportunityNotificationStatus.PENDING.value:
            continue
        claim = session.execute(
            update(OpportunityNotification)
            .where(
                OpportunityNotification.id == notification_id,
                OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value,
                OpportunityNotification.dispatch_started.is_(False),
                (OpportunityNotification.attempt_count == 0) | (OpportunityNotification.retryable.is_(True)),
            )
            .values(
                attempt_count=OpportunityNotification.attempt_count + 1,
                dispatch_started=True,
                dispatch_started_at=datetime.now(UTC),
                retryable=False,
            )
        )
        session.commit()
        if claim.rowcount != 1:
            continue
        row = session.get(OpportunityNotification, notification_id)
        if row is None:
            continue
        try:
            delivery = provider.send_message(
                row.message, reply_markup=cover_letter_keyboard(row.job_id, application_pack=owner_features)
            )
            row.provider_message_id = (
                delivery.message_id
                if isinstance(delivery, TelegramSendResult)
                else None
            )
        except TelegramRejectedError as error:
            status_code = error.status_code
            row.status = OpportunityNotificationStatus.FAILED.value
            row.failure_reason = f"telegram_rejected_{status_code}" if status_code is not None else "telegram_rejected"
            row.retryable = True
            row.dispatch_started = False
            row.dispatch_started_at = None
            result.failed += 1
        except Exception:
            # Do not expose provider exception text; transports can include secrets.
            row.status = OpportunityNotificationStatus.FAILED.value
            row.failure_reason = "delivery_outcome_unknown"
            row.retryable = False
            row.dispatch_started = False
            row.dispatch_started_at = None
            result.failed += 1
        else:
            row.status = OpportunityNotificationStatus.SENT.value
            row.failure_reason = None
            row.retryable = False
            row.dispatch_started = False
            row.dispatch_started_at = None
            row.sent_at = datetime.now(UTC)
            result.sent += 1
        result.items.append(_item_result(session, row))
        session.commit()


def format_notification_message(
    item: Opportunity,
    *,
    direct_url: str | None = None,
    salary_guide: Mapping[str, SalaryGuideEntry] | None = None,
    candidate: CandidateConfig | None = None,
    sector: str | None = None,
) -> str:
    """Build a Telegram HTML message from public job fields and fixed labels.

    Every dynamic value is length-bounded and HTML-escaped; raw Jev text and
    candidate facts (years, personal gaps) are never included. The only free text is the evaluator's sentence on why
    the offer fits and its red flags, without links (a posting could try to plant one). ``direct_url`` is
    the employer's own posting for a job found on a portal that charges candidates.
    """

    decision = item.decision.value if item.decision is not None else "REVIEW"
    icon = "🔥" if decision == FinalDecision.APPLY.value else "👀"
    header = f"{icon} <b>{decision}</b>"
    if item.priority is not None:
        header += f" · prioridad {item.priority}/100"
    lines = [
        header,
        f"<b>{_html(item.title, 200)}</b>",
        f"🏢 {_html(item.company, 160)}",
        "",
    ]
    assessment = _assessment(item)
    if fit := _model_text(assessment.get("fit_reason"), 240):
        lines += [f"💡 {fit}", ""]
    lines += [
        f"📍 {_html(item.location, 120) if item.location else 'Ubicación no indicada'}"
        f" · {_work_mode_label(item)}",
        f"💰 {_format_salary(item) or _text_salary_label(item) or 'Salario no publicado'}",
    ]
    if _format_salary(item) is None and not item.text_salary and (hint := expectation_hint(item.location, salary_guide or {})):
        lines.append(f"🎯 Si te piden expectativa: {hint}")
    lines.append(f"🎓 {_format_experience(item)}")
    technologies = list(dict.fromkeys((*item.required_technologies, *item.technologies)))
    if technologies:
        lines.append("🧰 " + ", ".join(_html(technology, 45) for technology in technologies[:6]))
    raw_flags = assessment.get("red_flags")
    flags = [text for flag in (raw_flags if isinstance(raw_flags, list) else [])[:3] if (text := _model_text(flag, 100))]
    if flags:
        lines.append("🚩 " + "; ".join(flags))
    warning = _location_warning(item, candidate)
    if _visa_offered(item):
        warning = (
            "🛂 Necesitas visado para trabajar ahí. El anuncio dice que la empresa lo patrocina: "
            "confirma que vale para este puesto antes de aplicar."
        )
    elif warning is None and _geography_unknown(item):
        if assessment.get("place_eligibility") == PlaceEligibility.YES.value:
            # The evaluator's reading of the text: a hint, so it never says the place is confirmed.
            warning = (
                "📌 La ficha no aclara desde dónde se puede trabajar. Según el texto del anuncio, parece admitir "
                "España o Europa: confírmalo al leerlo."
            )
        else:
            warning = "⚠️ El anuncio no confirma si puedes trabajar desde España: compruébalo antes de aplicar."
    if warning:
        lines.extend(["", warning])
    if _is_snippet_portal(item.url):
        lines.extend(["", "📄 El portal solo da un resumen: lee el anuncio completo antes de decidir."])
    if item.portal_worldwide:
        lines.extend([
            "",
            "🌍 El portal dice «remoto en todo el mundo», pero la empresa suele contratar solo en algunos países. "
            "Mira en su web en cuáles antes de aplicar y responde con sinceridad la pregunta sobre visado.",
        ])
    core_label = _core_signal_label(candidate, sector)
    strengths = _strengths(item.jev_signals, core_label=core_label)
    concerns = _safe_reasons(
        item.jev_reasons, decision, experience_unstated=_experience_unstated(item), core_label=core_label
    )
    bonuses = [_clean_label(label, 80) for label in item.priority_adjustments if "(+" in label]
    concerns = [_clean_label(label, 80) for label in item.priority_adjustments if "(+" not in label] + concerns
    strengths = strengths + bonuses
    if strengths or concerns:
        lines.append("")
    if strengths:
        lines.append("✅ <b>Encaja en:</b> " + ", ".join(strengths))
    if concerns and decision != FinalDecision.APPLY.value:
        lines.append("❓ <b>A revisar:</b> " + "; ".join(concerns[:3]))
    url = _safe_public_url(item.url)
    portal = paywalled_portal(url)
    direct = _safe_public_url(direct_url) if portal else None
    if direct:
        # Found on a portal that charges candidates; the employer's own posting is free.
        lines.extend(
            [
                "",
                f'<a href="{html.escape(direct, quote=True)}">Ver oferta en la web de la empresa →</a>',
                f"ℹ️ Vista en {portal}, que cobra por aplicar.",
            ]
        )
    elif portal and url:
        search = search_link(item.company, item.title)
        lines.extend(
            [
                "",
                f'<a href="{html.escape(url, quote=True)}">Ver oferta →</a>',
                f"🔒 {portal} cobra por aplicar. Búscala en la web de la empresa: "
                f'<a href="{html.escape(search, quote=True)}">buscar →</a>',
            ]
        )
    elif url:
        lines.extend(["", f'<a href="{html.escape(url, quote=True)}">Ver oferta →</a>'])
    if url:
        credit = portal_credit(url)
        if credit:
            # Portal terms ask for a visible credit and link back.
            lines.append(f'📡 Fuente: <a href="{credit[1]}">{credit[0]}</a>')
    lines.append("<i>La prioridad ordena la revisión; no es una probabilidad.</i>")
    return "\n".join(lines)



# Portal credits with links back: host suffix -> (name, link).
_PORTAL_CREDITS = (
    ("himalayas.app", "Himalayas", "https://himalayas.app"),
    ("getmanfred.com", "Manfred", "https://www.getmanfred.com"),
    ("adzuna.es", "Jobs by Adzuna", "https://www.adzuna.es"),
    ("adzuna.com", "Jobs by Adzuna", "https://www.adzuna.com"),
    ("adzuna.nl", "Jobs by Adzuna", "https://www.adzuna.nl"),
    ("adzuna.ch", "Jobs by Adzuna", "https://www.adzuna.ch"),
    ("remoteok.com", "Remote OK", "https://remoteok.com"),
    ("remotive.com", "Remotive", "https://remotive.com"),
    ("jobicy.com", "Jobicy", "https://jobicy.com"),
    ("4dayweek.io", "4dayweek.io", "https://4dayweek.io"),
    ("arbeitnow.com", "Arbeitnow", "https://www.arbeitnow.com"),
    ("arbeitnow.co.uk", "Arbeitnow", "https://www.arbeitnow.com"),
    ("arbeitnow.fr", "Arbeitnow", "https://www.arbeitnow.com"),
    ("arbeitnow.ch", "Arbeitnow", "https://www.arbeitnow.com"),
    ("weworkremotely.com", "We Work Remotely", "https://weworkremotely.com"),
    ("python.org", "Python.org Jobs", "https://www.python.org/jobs/"),
    ("arbetsformedlingen.se", "Arbetsförmedlingen (Platsbanken)", "https://arbetsformedlingen.se/platsbanken/"),
    ("jobr.pro", "Jobs via Jobr", "https://jobr.pro/"),
    ("remotebackendjobs.com", "Remote Backend Jobs", "https://www.remotebackendjobs.com/"),
)


def portal_credit(url: str | None) -> tuple[str, str] | None:
    """The (name, link) credit for the portal that hosts ``url``, if any."""

    host = (urlsplit(url).hostname or "").lower() if url else ""
    for suffix, name, link in _PORTAL_CREDITS:
        if host == suffix or host.endswith("." + suffix):
            return name, link
    return None

_WORK_MODE_LABELS = {"REMOTE": "🏠 remoto", "HYBRID": "🏙️ híbrido", "ONSITE": "🏢 presencial"}


def _work_mode_label(item: Opportunity) -> str:
    """The stated work mode; failing that, the one the posting text states, marked as read from the text."""

    if item.remote_policy in _WORK_MODE_LABELS:
        return _WORK_MODE_LABELS[item.remote_policy]
    if item.text_work_mode in _WORK_MODE_LABELS:
        return f"{_WORK_MODE_LABELS[item.text_work_mode]} (según el texto)"
    return "modalidad no indicada"


def _text_salary_label(item: Opportunity) -> str | None:
    return f"{html.escape(item.text_salary, quote=False)} (según el texto)" if item.text_salary else None
_CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}
_PERIOD_LABELS = {"YEAR": "/año", "MONTH": "/mes", "WEEK": "/semana", "DAY": "/día", "HOUR": "/hora"}
_SIGNAL_LABELS = {
    "role_relevance": "rol",
    "backend_relevance": "backend",
    "stack_transferability": "stack",
    "experience_accessibility": "experiencia accesible",
    "requirements_flexibility": "requisitos flexibles",
    "career_value": "valor de carrera",
    "observable_role_quality": "calidad de la oferta",
}
_REMOTE_TEXT = re.compile(r"\b(?:remote|remoto|remota|anywhere|worldwide|teletrabajo)\b", re.IGNORECASE)


def _html(value: str | None, limit: int) -> str:
    return html.escape(_clean_label(value, limit), quote=False)


def _model_text(value: Any, limit: int) -> str:
    """Free text written by the evaluator, safe for a message: one bounded line without links or addresses."""

    if not isinstance(value, str) or not value.strip():
        return ""
    return _html(_LINK_LIKE.sub("", value), limit)


def _format_salary(item: Opportunity) -> str | None:
    if item.salary_min is None and item.salary_max is None:
        return None
    currency = (item.currency or "").upper()
    symbol = _CURRENCY_SYMBOLS.get(currency, _clean_label(currency, 8))
    low = _format_amount(item.salary_min)
    high = _format_amount(item.salary_max)
    if low and high:
        amount = low if low == high else f"{low}–{high}"
    elif low:
        amount = f"desde {low}"
    else:
        amount = f"hasta {high}"
    period = _PERIOD_LABELS.get((item.salary_period or "").upper(), "")
    return html.escape(" ".join(part for part in (amount, symbol) if part) + period, quote=False)[:100]


def _format_amount(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return _clean_label(str(value), 20)
    if number != number.to_integral_value():
        return _clean_label(str(value), 20)
    return f"{int(number):,}".replace(",", ".")


def _format_experience(item: Opportunity) -> str:
    experience = item.experience
    if experience is None or not experience.mandatory:
        return "Experiencia: no especificada"
    labels = {
        ExperienceOutcome.MEETS: "encaja",
        ExperienceOutcome.STRETCH: "⚠️ stretch (piden más experiencia)",
        ExperienceOutcome.INCOMPATIBLE: "fuera de rango",
        ExperienceOutcome.UNKNOWN: "encaje no claro",
    }
    requirement = "; ".join(item.display() for item in experience.mandatory)
    for english, spanish in _EXPERIENCE_WORDS:
        requirement = requirement.replace(english, spanish)
    return f"Experiencia: piden {_html(requirement, 200)} — {labels[experience.outcome]}"


_EXPERIENCE_WORDS = (
    ("minimum ", ""),
    ("less than ", "menos de "),
    ("up to ", "hasta "),
    ("years", "años"),
    ("year", "año"),
    (" to ", " a "),
)


def _location_warning(item: Opportunity, candidate: CandidateConfig | None = None) -> str | None:
    """Flag a named city with no stated work mode outside the configured locations."""

    if item.remote_policy is not None or not item.location or _REMOTE_TEXT.search(item.location):
        return None
    signals = item.deterministic_result.get("signals") if isinstance(item.deterministic_result, dict) else None
    preferred = signals.get("preferred_location") if isinstance(signals, dict) else None
    if isinstance(preferred, dict) and preferred.get("status") == "COMPATIBLE":
        return None
    if (
        candidate is not None
        and candidate.preferences.remote_preference != RemotePreference.REMOTE_ONLY
        and candidate.preferences.acceptable_locations
        and _location_matches(item.location, candidate.preferences.acceptable_locations)
    ):
        return None
    return (
        f"⚠️ {_html(item.location, 80)}: la oferta no indica modalidad; "
        "puede ser presencial o híbrida fuera de tus ubicaciones."
    )


def _core_signal_label(candidate: CandidateConfig | None, sector: str | None = None) -> str:
    effective_sector = sector or (candidate.preferences.sector if candidate is not None else None)
    if not effective_sector:
        return "backend"
    label = get_template(effective_sector).template.core_signal_label
    return label or "función del puesto"


def _strengths(signals: Any, *, core_label: str = "backend") -> list[str]:
    if not isinstance(signals, dict):
        return []
    labels = {**_SIGNAL_LABELS, "backend_relevance": core_label}
    strong: list[tuple[float, str]] = []
    for key, label in labels.items():
        signal = signals.get(key)
        value = signal.get("value") if isinstance(signal, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0.75:
            strong.append((value, label))
    return [label for _, label in sorted(strong, key=lambda pair: -pair[0])[:4]]


def _experience_unstated(item: Opportunity) -> bool:
    """The posting names no years of experience at all (nothing mandatory, preferred or ambiguous)."""

    experience = item.experience
    return experience is None or not (
        experience.mandatory or experience.preferred or getattr(experience, "ambiguous", ())
    )


def _safe_reasons(
    raw: Any, decision: str, *, experience_unstated: bool = False, core_label: str = "backend"
) -> list[str]:
    if decision == FinalDecision.APPLY.value:
        return [f"encaje fuerte de rol, {core_label} y experiencia"]
    reason_labels = {
        **_REASON_LABELS,
        "ROLE_FAMILY_UNCERTAIN": f"encaje de rol/{core_label} por confirmar",
    }
    records = raw.get("review_reasons", []) if isinstance(raw, dict) else []
    labels: list[str] = []
    if isinstance(records, list):
        for record in records:
            if not isinstance(record, dict):
                continue
            code = record.get("code")
            if isinstance(code, dict):
                code = code.get("value")
            label = reason_labels.get(str(code).upper()) if code is not None else None
            if label and label not in labels:
                labels.append(label)
            if len(labels) == 3:
                break
    if not labels and experience_unstated:
        # An offer that is strong everywhere but states no years is never APPLY: say so instead of a vague fallback.
        return ["no indica los años de experiencia que pide"]
    return labels or ["revisar la información disponible"]


def _notification_fingerprint(evaluation: JobEvaluation) -> str:
    payload = {
        "job_id": str(evaluation.job_id),
        "evaluation_fingerprint": evaluation.evaluation_fingerprint,
        "config_fingerprint": evaluation.config_fingerprint,
        "rubric_version": evaluation.rubric_version,
        "policy_version": evaluation.policy_version,
        "engine_name": evaluation.engine_name,
        "engine_configuration": evaluation.engine_configuration,
        "model_version": evaluation.model_version,
        "decision": evaluation.decision,
        "deterministic_result": evaluation.deterministic_result,
        "jev_signals": evaluation.jev_signals,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _safe_public_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        # Everything is dropped (tracking ids, e-mail addresses) except the parameters that identify the posting:
        # on a company domain "?gh_jid=123" is the only thing that opens the job instead of the careers page.
        keep = urlencode(
            [(key, val) for key, val in parse_qsl(parsed.query) if key.casefold() in STABLE_JOB_QUERY_KEYS and val.strip()]
        )
        return urlunsplit((parsed.scheme, host, parsed.path, keep, ""))[:1500]
    except ValueError:
        return None


def _clean_label(value: str | None, limit: int) -> str:
    cleaned = _WHITESPACE.sub(" ", value or "").strip()
    # Telegram formatting and control characters are unnecessary in labels.
    cleaned = "".join(char for char in cleaned if char.isprintable())
    return cleaned[:limit] or "Unknown"


def _item_result(session: Session, row: OpportunityNotification) -> NotificationItemResult:
    job = session.get(Job, row.job_id)
    company = job.company.name if job is not None and job.company is not None else "Unknown company"
    return NotificationItemResult(
        job_id=row.job_id,
        company=_clean_label(company, 160),
        title=_clean_label(job.title if job is not None else "Unknown title", 200),
        status=row.status,
        failure_reason=row.failure_reason,
    )


def _recover_interrupted_dispatches(session: Session) -> None:
    """Mark old in-flight claims ambiguous without risking an automatic resend."""

    cutoff = datetime.now(UTC) - timedelta(minutes=2)
    rows = session.scalars(
        select(OpportunityNotification).where(
            OpportunityNotification.status == OpportunityNotificationStatus.PENDING.value,
            OpportunityNotification.dispatch_started.is_(True),
            OpportunityNotification.dispatch_started_at < cutoff,
        )
    ).all()
    for row in rows:
        row.status = OpportunityNotificationStatus.FAILED.value
        row.failure_reason = "delivery_outcome_unknown_after_interruption"
        row.retryable = False
        row.dispatch_started = False
        row.dispatch_started_at = None


def effective_review_threshold(candidate: CandidateConfig, default: int) -> int:
    """The bar for alerting a REVIEW offer: the person's own, else the sector's, else the global setting."""

    if candidate.tuning.notify_review_min_priority is not None:
        return candidate.tuning.notify_review_min_priority
    sector_bar = get_template(candidate.preferences.sector).template.alert_min_priority
    return sector_bar if sector_bar is not None else default


def _validate_threshold(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValueError("notification review threshold must be between 0 and 100")
