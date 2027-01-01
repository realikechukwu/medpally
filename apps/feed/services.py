"""The feed query, keyset pagination, and per-user state lookup.

Everything here is written to the query-count budget in the plan: the feed
page itself is one query, the week-count aggregate behind the group headings
is a second, seen-state is one lookup plus (at most) one insert, and that's
the whole page regardless of how many cards — or how many weeks — are on it.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from django.conf import settings
from django.db.models import Count, DateField, Exists, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import TruncWeek
from django.utils import timezone

from apps.accounts.models import User, UserJournalSubscription
from apps.papers.models import Paper, PaperSpecialty
from engine.featured import week_start_for

from .filters import FeedFilters
from .models import FeaturedPaper, UserPaperState


def feed_queryset(user: User) -> QuerySet[Paper]:
    """Every paper this user's subscriptions and specialty entitle them to see.

    Exists() rather than a join across the specialty M2M: an OR'd join fans out
    one row per matching specialty link, which would need .distinct() to
    collapse — and .distinct() defeats the index-ordered scan this query is
    built to use (paper_feed_idx) and breaks keyset pagination outright.
    """
    profile = user.profile
    subscribed_journal_ids = UserJournalSubscription.objects.filter(
        user=user, is_active=True
    ).values("journal_id")

    qs = Paper.objects.filter(
        is_visible=True,
        summary_status=Paper.SummaryStatus.OK,
        # Shared-in papers belong to the Saved lists of whoever added them.
        is_external=False,
        journal_id__in=Subquery(subscribed_journal_ids),
    ).select_related("journal", "summary")

    if profile.specialty_id:
        topical = PaperSpecialty.objects.filter(
            paper=OuterRef("pk"), specialty_id=profile.specialty_id
        )
        qs = qs.filter(Q(journal__is_general=False) | Exists(topical))

    dismissed = UserPaperState.objects.filter(
        user=user, paper=OuterRef("pk"), dismissed_at__isnull=False
    )
    qs = qs.exclude(Exists(dismissed))

    if profile.specialty_id:
        featured = FeaturedPaper.objects.filter(
            paper=OuterRef("pk"), specialty_id=profile.specialty_id
        )
        qs = qs.annotate(is_featured=Exists(featured))
    return qs


def featured_this_week(user: User, *, limit: int = 3) -> list[Paper]:
    """This week's picks for the reader's specialty, strongest first. One query.

    Only the current week counts, because the heading says "this week": until
    Monday's selection has run there is nothing to show. Going through
    feed_queryset keeps out journals the reader doesn't follow and papers they
    have dismissed, as the Featured tab does.
    """
    specialty_id = user.profile.specialty_id
    if not specialty_id:
        return []
    picks = (
        FeaturedPaper.objects.filter(
            specialty_id=specialty_id,
            week_start=week_start_for(timezone.localdate()),
            paper__in=feed_queryset(user).values("pk"),
        )
        .select_related("paper__journal")
        .order_by("rank")[:limit]
    )
    return [pick.paper for pick in picks]


def exclude_seen(qs: QuerySet[Paper], user: User) -> QuerySet[Paper]:
    """Hide papers the reader has opened."""
    seen = UserPaperState.objects.filter(user=user, paper=OuterRef("pk"), opened_at__isnull=False)
    return qs.exclude(Exists(seen))


def filtered_queryset(user: User, filters: FeedFilters) -> QuerySet[Paper]:
    """The feed narrowed to one tab, design and week — before any ordering.

    Cards and week counts have to agree about what is in the feed, or a header
    promises twenty papers and the week opens on twelve. Sharing this one
    definition is what keeps them honest; it is not merely deduplication.

    A featured tab with no specialty yields none() rather than an early return,
    so callers get a queryset either way — and none() costs no query.
    """
    qs = feed_queryset(user)
    if filters.tab == "unseen":
        qs = exclude_seen(qs, user)
    if filters.designs:
        qs = qs.filter(summary__study_type__in=filters.study_types())
    if filters.tab == "featured":
        if not user.profile.specialty_id:
            return qs.none()
        qs = qs.filter(is_featured=True)
    return qs


# ---------------------------------------------------------------- keyset cursor


@dataclass(frozen=True, slots=True)
class SortSpec:
    key: str
    order_by: tuple[str, ...]
    fields: tuple[str, ...]
    parsers: tuple[Callable[[Any], Any], ...]


FEED_SORT = SortSpec(
    "feed",
    ("-feed_date", "-is_priority_study", "-id"),
    ("feed_date", "is_priority_study", "id"),
    (date.fromisoformat, bool, int),
)
PUB_SORT = SortSpec(
    "pub", ("-pub_sort_date", "-id"), ("pub_sort_date", "id"), (date.fromisoformat, int)
)


def get_sort_spec(key: str) -> SortSpec:
    return PUB_SORT if key == "pub" else FEED_SORT


def encode_cursor(paper: Paper, sort: SortSpec = FEED_SORT) -> str:
    values = []
    for name in sort.fields:
        value = getattr(paper, name)
        values.append(value.isoformat() if isinstance(value, date) else value)
    payload = [sort.key, *values]
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def decode_cursor(raw: str, sort: SortSpec = FEED_SORT) -> tuple[Any, ...] | None:
    """Decode a cursor, or None if it isn't one.

    Cursors arrive in a query string, so they arrive tampered with, truncated
    by a mail client, or pasted half-way. None of that is a server error — the
    caller falls back to the first page.
    """
    try:
        payload = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
        if (
            not isinstance(payload, list)
            or len(payload) != len(sort.fields) + 1
            or payload[0] != sort.key
        ):
            return None
        return tuple(parser(value) for parser, value in zip(sort.parsers, payload[1:], strict=True))
    except (ValueError, TypeError, binascii.Error):
        return None


def after(values: tuple[Any, ...], sort: SortSpec) -> Q:
    """Everything that sorts below these values.

    Expanded into the three-clause form so paper_feed_idx still applies.
    """
    clause = Q()
    for i, name in enumerate(sort.fields):
        equal = {sort.fields[j]: values[j] for j in range(i)}
        clause |= Q(**equal, **{f"{name}__lt": values[i]})
    return clause


def apply_cursor(
    qs: QuerySet[Paper], cursor: str | None, sort: SortSpec = FEED_SORT
) -> QuerySet[Paper]:
    """Skip to the papers after the cursor.

    Plain OFFSET pagination duplicates and skips cards at page boundaries once
    nightly ingestion is inserting rows between requests; keyset pagination
    doesn't have that problem because "the next page" is defined relative to
    the last row seen, not a row count.
    """
    values = decode_cursor(cursor, sort) if cursor else None
    return qs if values is None else qs.filter(after(values, sort))


# ---------------------------------------------------------------- the feed, a week at a time
#
# Months of daily papers make one long river with no landmarks. Weeks are the
# unit this product already runs on — featured selection is weekly and
# week_start_for() is the same Monday — so the feed is a list of every week with
# its total. The newest arrives open; the rest fetch their papers when opened,
# a few at a time, so a busy week never buries the ones before it.
#
# The weeks are derived from the papers rather than from the calendar. Ingestion
# is nightly, so early Monday the current week is empty; a narrow design filter
# empties most weeks; and every Featured paper is stamped a week behind its
# selection run (apps/feed/featured.py gathers the *preceding* Mon-Sun).


@dataclass(slots=True)
class WeekGroup:
    week_start: date
    total: int
    papers: list[Paper] = field(default_factory=list)
    # How many of the week's papers the reader has once these are on screen.
    shown: int = 0
    next_cursor: str | None = None


@dataclass(slots=True)
class FeedPage:
    weeks: list[WeekGroup]

    @property
    def papers(self) -> list[Paper]:
        return [paper for week in self.weeks for paper in week.papers]


def get_feed_page(
    user: User, *, filters: FeedFilters | None = None, page_size: int | None = None
) -> FeedPage:
    """Every week with its total, and the newest one's first papers.

    Weeks after the newest arrive open too, as long as they fit whole in the
    same page: otherwise a quiet Monday, or a Featured tab with three picks a
    week, would open on almost nothing.
    """
    page_size = page_size or settings.FEED_WEEK_PAGE_SIZE
    filters = filters or FeedFilters()
    sort = get_sort_spec(filters.sort)
    date_field = sort.fields[0]
    qs = filtered_queryset(user, filters)

    papers = list(qs.order_by(*sort.order_by)[:page_size])
    if not papers:
        return FeedPage(weeks=[])

    by_week: dict[date, list[Paper]] = {}
    for paper in papers:
        by_week.setdefault(week_start_for(getattr(paper, date_field)), []).append(paper)

    weeks = [WeekGroup(start, total) for start, total in week_counts(qs, date_field=date_field)]
    for week in weeks:
        arrived = by_week.get(week.week_start, [])
        if week is not weeks[0] and len(arrived) < week.total:
            break
        week.papers = arrived
        week.shown = len(arrived)
        if len(arrived) < week.total:
            week.next_cursor = encode_cursor(arrived[-1], sort)
    return FeedPage(weeks=weeks)


def get_week(
    user: User,
    week_start: date,
    *,
    filters: FeedFilters | None = None,
    page_size: int | None = None,
) -> WeekGroup:
    """The next few papers of one week, from filters.cursor onwards."""
    page_size = page_size or settings.FEED_WEEK_PAGE_SIZE
    filters = filters or FeedFilters()
    sort = get_sort_spec(filters.sort)
    date_field = sort.fields[0]
    qs = filtered_queryset(user, filters).filter(
        **{
            f"{date_field}__gte": week_start,
            f"{date_field}__lt": week_start + timedelta(days=7),
        }
    )
    papers = list(apply_cursor(qs.order_by(*sort.order_by), filters.cursor, sort)[:page_size])
    if not papers:
        return WeekGroup(week_start, total=0)

    last = tuple(getattr(papers[-1], name) for name in sort.fields)
    counts = qs.aggregate(total=Count("id"), left=Count("id", filter=after(last, sort)))
    return WeekGroup(
        week_start,
        total=counts["total"],
        papers=papers,
        shown=counts["total"] - counts["left"],
        next_cursor=encode_cursor(papers[-1], sort) if counts["left"] else None,
    )


def week_counts(qs: QuerySet[Paper], *, date_field: str) -> list[tuple[date, int]]:
    """Every week that has papers, newest first, with its total. One query.

    Pass the queryset *before* the feed's ordering is applied. The compiler
    folds every non-alias ORDER BY expression into the GROUP BY, so an aggregate
    carrying ("-feed_date", "-is_priority_study", "-id") groups by the paper
    itself — GROUP BY 1, id — and reports a total of 1 for every week, silently
    and with no error to notice. Ordering on the `week` alias here displaces
    that if a caller ever does hand over an ordered queryset; both together are
    what make this safe, and the test names the hazard.
    """
    rows = (
        qs.annotate(week=TruncWeek(date_field, output_field=DateField()))
        .values("week")
        .annotate(n=Count("id"))
        .order_by("-week")
    )
    return [(row["week"], row["n"]) for row in rows]


# ---------------------------------------------------------------- saved / liked collections
#
# These collections sort by the moment the reader acted, not by feed_date, so
# they need their own cursors. Same keyset reasoning as the feed: saves and
# likes arrive while you're reading.


@dataclass(slots=True)
class CollectionPage:
    states: list[UserPaperState]
    next_cursor: str | None


def _encode_collection_cursor(state: UserPaperState, timestamp_field: str) -> str:
    payload = [getattr(state, timestamp_field).isoformat(), state.paper_id]
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()


def _decode_collection_cursor(raw: str) -> tuple[datetime, int] | None:
    try:
        saved_at_str, paper_id = json.loads(base64.urlsafe_b64decode(raw.encode()).decode())
        return datetime.fromisoformat(saved_at_str), int(paper_id)
    except (ValueError, TypeError, binascii.Error):
        return None


def _get_collection_page(
    user: User,
    *,
    timestamp_field: str,
    cursor: str | None = None,
    page_size: int | None = None,
    external_only: bool = False,
) -> CollectionPage:
    if timestamp_field not in {"saved_at", "liked_at"}:
        raise ValueError(f"Unsupported paper collection: {timestamp_field}")

    page_size = page_size or settings.FEED_PAGE_SIZE
    qs = UserPaperState.objects.filter(user=user, **{f"{timestamp_field}__isnull": False})
    if external_only:
        qs = qs.filter(external_at__isnull=False)
    qs = qs.select_related("paper", "paper__journal", "paper__summary").order_by(
        f"-{timestamp_field}", "-paper_id"
    )

    decoded = _decode_collection_cursor(cursor) if cursor else None
    if decoded is not None:
        acted_at, paper_id = decoded
        qs = qs.filter(
            Q(**{f"{timestamp_field}__lt": acted_at})
            | Q(**{timestamp_field: acted_at, "paper_id__lt": paper_id})
        )

    states = list(qs[: page_size + 1])
    has_next = len(states) > page_size
    states = states[:page_size]
    next_cursor = (
        _encode_collection_cursor(states[-1], timestamp_field) if has_next and states else None
    )
    return CollectionPage(states=states, next_cursor=next_cursor)


def get_saved_page(
    user: User, *, cursor: str | None = None, page_size: int | None = None
) -> CollectionPage:
    return _get_collection_page(
        user, timestamp_field="saved_at", cursor=cursor, page_size=page_size
    )


def get_liked_page(
    user: User, *, cursor: str | None = None, page_size: int | None = None
) -> CollectionPage:
    return _get_collection_page(
        user, timestamp_field="liked_at", cursor=cursor, page_size=page_size
    )


def get_external_page(
    user: User, *, cursor: str | None = None, page_size: int | None = None
) -> CollectionPage:
    """Saved papers the reader brought in from outside their feed."""
    return _get_collection_page(
        user, timestamp_field="saved_at", cursor=cursor, page_size=page_size, external_only=True
    )


def get_recent_searches(user: User, *, limit: int = 6) -> list[UserPaperState]:
    """Papers the reader most recently selected from search results."""
    return list(
        UserPaperState.objects.filter(
            user=user,
            searched_at__isnull=False,
            paper__is_visible=True,
            paper__summary_status=Paper.SummaryStatus.OK,
        )
        .select_related("paper", "paper__journal")
        .order_by("-searched_at", "-paper_id")[:limit]
    )


# ---------------------------------------------------------------- seen state


def attach_state(user: User, papers: list[Paper]) -> dict[int, UserPaperState]:
    """Return existing state for the cards, without treating rendering as reading."""
    if not papers:
        return {}

    paper_ids = [p.id for p in papers]
    existing = {
        s.paper_id: s for s in UserPaperState.objects.filter(user=user, paper_id__in=paper_ids)
    }

    return existing
